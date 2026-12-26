"""Decisions follow their owner while comparison matches equivalent report rows."""

import io
import json
from dataclasses import replace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from finance_analysis.adapters.builder.acl import parse_context
from finance_analysis.application import keys
from finance_analysis.application.project import binding_evidence, project
from finance_analysis.application.service import context
from finance_analysis.application.service.loads import ingestion
from finance_analysis.domain.book import FAS_PROJECTION_VERSION, Actor, NotModified
from finance_analysis.domain.findings import fingerprint
from finance_analysis.domain.kernel import NotFound
from tests.conftest import JOB
from tests.contract.conftest import _client

pytestmark = pytest.mark.asyncio
OTHER = "c" * 64
ACTOR = Actor(user_id="reviewer", client_id="desk")
HEADERS = {"X-User-Id": ACTOR.user_id, "X-Client-Id": ACTOR.client_id}
AXIS = "CF!r5"
PHASE = f"{AXIS}+2029"


def _report():
    rows = [
        {
            "sheet": "CF",
            "row": n,
            "row_key": f"CF|{n}|{AXIS}",
            "label": label,
            "label_path": ["Отчёт"],
            "kind": "fact",
            "series": [
                {"axis_id": AXIS, "values": [value], "value_statuses": ["cached"]}
            ],
        }
        for n, label, value in (
            (12, "Арендные платежи", "125"),
            (13, "Арендные платежи", "250"),
            (18, "Revenue", "300"),
        )
    ]
    return parse_context(
        {
            "axes": [
                {
                    "id": AXIS,
                    "sheet": "CF",
                    "grain": "year",
                    "periods": [{"col": 7, "period_key": "2029", "index": 0}],
                }
            ],
            "blocks": [
                {
                    "sheet": "CF",
                    "kind": "timeline",
                    "block_id": AXIS,
                    "label_col": 2,
                    "rows": rows,
                }
            ],
        }
    )


@pytest.fixture
async def publish(local_service, monkeypatch):
    service = local_service
    info = await service.builder.summary(JOB, None)
    reports = {}

    async def summary(job_id, known_etag):
        etag = reports[job_id][0]
        return NotModified(etag) if etag == known_etag else replace(info, etag=etag)

    async def context(job_id):
        return reports[job_id][1]

    async def graph(job_id):
        return ()

    monkeypatch.setattr(service.builder, "summary", summary)
    monkeypatch.setattr(service.builder, "head_summary", summary)
    monkeypatch.setattr(service.builder, "context", context)
    monkeypatch.setattr(service.builder, "graph", graph)

    async def load(version, report, job=JOB):
        reports[job] = (f'"{version}"', report)
        async with service.support.lock(
            f"book:{job}", service.settings.lock_ttl_ms
        ) as held:
            head = await service.perform_load(job, actor=ACTOR, fence=held.fence)
        rows = await service.books.dataset_rows(job, head, "dim_row")
        return head, {r["row_num"]: r["binding_key"] for r in rows}

    return load


async def _decide(service, *decisions, job=JOB):
    result = await service.submit_decisions(
        job,
        {
            "decisions": [
                {"target": target, "kind": kind, "value": value, "expected_seq": None}
                for target, kind, value in decisions
            ]
        },
        ACTOR,
        wait_sec=60,
    )
    assert all(r["status"] == "accepted" for r in result["results"]), result
    await service.settle()


async def _review(service, head):
    manifest = await service.books.manifest(JOB, head.build_key)
    return [
        w["params"]["binding_key"]
        for w in manifest["warnings"]
        if w["code"] == "binding_review_required"
    ]


@pytest.mark.parametrize("removed", [True, False])
@pytest.mark.parametrize("changed", [True, False])
async def test_disappearing_duplicate_with_reused_row_key(removed, changed):
    report = _report()
    first, second, stable = report.rows
    old, _ = project(report, model_id=JOB, build="original")
    owner = old["dim_row"][0]["binding_key"]
    row = replace(first, series=second.series) if changed else first
    rows = (row, stable) if removed else (row, second, stable)
    new, warnings = project(
        replace(report, rows=rows),
        model_id=JOB,
        build="new",
        previous_rows=old["dim_row"],
        previous_facts=old["fact_observation"],
        previous_evidence=binding_evidence(report),
        decision_keys=frozenset({owner}),
    )
    assert (new["dim_row"][0]["binding_key"] != owner) == (removed and changed)
    assert bool(warnings) == (removed and changed)
    assert new["dim_row"][-1]["binding_key"] == old["dim_row"][-1]["binding_key"]


@pytest.mark.parametrize("same_amount", [True, False])
@pytest.mark.parametrize("path", [("Отчёт",), ("Денежный поток",)])
async def test_disappearing_duplicate_cannot_replace_a_decision_owner(
    publish, local_service, path, same_amount
):
    report = _report()
    first, second, stable = report.rows
    if same_amount:
        second = replace(second, series=first.series)
    _, initial = await publish(1, replace(report, rows=(first, second, stable)))
    owner = initial[first.row]
    await _decide(local_service, (owner, "unit.set", "money"))
    displaced = replace(second, row=first.row, row_key="other-block", label_path=path)
    head, after = await publish(2, replace(report, rows=(displaced, stable)))
    assert after[stable.row] == initial[stable.row]
    assert after[first.row] != owner
    assert await _review(local_service, head) == [owner]
    semantics = await local_service.books.dataset_rows(JOB, head, "row_semantics")
    assert all("unit" not in json.loads(row["evidence_json"]) for row in semantics)


async def test_phase_and_row_targets_are_checked_separately(
    publish, local_service, app
):
    report = _report()
    _, rows = await publish(1, report)
    owner = rows[report.rows[0].row]
    await _decide(
        local_service, (PHASE, "phase.set", "operation"), (owner, "unit.set", "money")
    )
    head, _ = await publish(2, report)
    periods = await local_service.books.dataset_rows(JOB, head, "period_semantics")
    assert [(p["period_id"], p["phase"]) for p in periods] == [("2029", "operation")]
    assert head.binding_review == ()
    assert await _review(local_service, head) == []
    axis = report.axes[AXIS]
    renamed = replace(axis, periods=(replace(axis.periods[0], period_key="2030"),))
    head, _ = await publish(3, replace(report, axes={AXIS: renamed}))
    assert head.binding_review == (PHASE,)
    assert PHASE not in head.retired_binding_keys
    assert await _review(local_service, head) == [PHASE]
    async with _client(app) as client:
        result = await client.get(f"/v1/books/{JOB}", headers=HEADERS)
    assert result.status_code == 200, result.text
    assert {
        "code": "binding_review_required",
        "params": {"binding_key": PHASE},
    } in result.json()["warnings"]
    head, _ = await publish(2, report)
    assert await _review(local_service, head) == []
    assert len(await local_service.guard.read_all(JOB)) == 2


async def test_existing_projection_13_rebuilds_without_rewriting_history(
    publish, local_service, monkeypatch
):
    report = _report()
    previous = "13:" + FAS_PROJECTION_VERSION.split(":")[1]
    with monkeypatch.context() as legacy:
        legacy.setattr(context, "FAS_PROJECTION_VERSION", previous)
        legacy.setattr(ingestion, "FAS_PROJECTION_VERSION", previous)
        _, owners = await publish(1, report)
        owner = owners[report.rows[0].row]
        await _decide(
            local_service,
            (PHASE, "phase.set", "operation"),
            (owner, "unit.set", "money"),
        )
        # Reproduce the original 13 manifest: phase keys also went into
        # the row decisions passed to project().
        project = ingestion.project

        def old_project(*args, **kwargs):
            kwargs["decision_keys"] |= {PHASE}
            return project(*args, **kwargs)

        legacy.setattr(ingestion, "project", old_project)
        old, rows = await publish(2, report)
        assert await _review(local_service, old) == [PHASE]
    key = keys.manifest_key(JOB, old.build_key)
    original = await local_service.store.get(key)
    journal = await local_service.guard.read_all(JOB)
    updated, migrated = await publish(2, report)
    assert updated.build_key != old.build_key
    assert migrated == rows == owners
    assert await _review(local_service, updated) == []
    again, _ = await publish(2, report)
    assert again.build_key == updated.build_key
    _, restored = await publish(1, report)
    assert restored == owners
    assert await local_service.store.get(key) == original
    assert await local_service.guard.read_all(JOB) == journal


@pytest.mark.parametrize("missing", ["manifest", "line_code", "row_key", "io"])
async def test_previous_projection_compatibility(
    publish, local_service, monkeypatch, missing
):
    report = _report()
    old, rows = await publish(1, report)
    owner = rows[report.rows[0].row]
    await _decide(local_service, (owner, "unit.set", "money"))
    journal = await local_service.guard.read_all(JOB)
    old_key = keys.manifest_key(JOB, old.build_key)
    get = local_service.store.get

    async def read(key):
        if key == old_key:
            if missing == "manifest":
                raise NotFound(key)
            if missing == "io":
                raise OSError("read failed")
        data = await get(key)
        if (
            old.build_key in key
            and key.endswith("dim_row.parquet")
            and missing in {"line_code", "row_key"}
        ):
            table = pq.read_table(io.BytesIO(data)).drop_columns([missing])
            result = io.BytesIO()
            pq.write_table(table, result)
            return result.getvalue()
        return data

    with monkeypatch.context() as patch:
        patch.setattr(local_service.store, "get", read)
        if missing in {"row_key", "io"}:
            with pytest.raises(OSError if missing == "io" else pa.ArrowInvalid):
                await publish(2, report)
            assert (await local_service.books.read_head(JOB))[
                0
            ].build_key == old.build_key
            return
        head, current = await publish(2, report)
        assert (owner in current.values()) == (missing == "line_code")
        assert await _review(local_service, head) == (
            [owner] if missing == "manifest" else []
        )
        _, repeated = await publish(2, report)
        assert repeated == current
    _, restored = await publish(1, report)
    assert owner in restored.values()
    assert await local_service.guard.read_all(JOB) == journal


async def _compare(app, local_service):
    async with _client(app) as client:
        response = await client.post(
            f"/v1/books/{JOB}:compare",
            headers=HEADERS,
            json={
                "other": {"job_id": OTHER},
                "metrics": [],
                "rules": ["missing_unit"],
                "async": True,
            },
        )
        assert response.status_code == 202, response.text
        await local_service.settle()
        status = await client.get(
            response.headers["operation-location"], headers=HEADERS
        )
        assert status.json()["status"] == "succeeded", status.text
    return status.json()["result"]


@pytest.mark.parametrize("both", [True, False])
async def test_compare_republished_books(publish, local_service, app, both):
    report = _report()
    initial = replace(report, rows=report.rows[:2])
    for job in (JOB, OTHER):
        if job == JOB or both:
            await publish(1, initial, job)
        _, rows = await publish(2, report, job)
        revenue = rows[report.rows[2].row]
        await _decide(local_service, (revenue, "concept.set", "revenue"), job=job)
    body = await _compare(app, local_service)
    assert body["structure"]["rows_added"] == []
    assert body["structure"]["rows_removed"] == []
    assert body["structure"]["bindings_changed"] == []
    assert body["findings"] == {"added": [], "removed": [], "unchanged": 3}


async def test_compare_returns_actual_subjects_of_real_differences(
    publish, local_service, app
):
    report = _report()
    before, _, revenue = report.rows
    after = replace(revenue, label="Rental income", row_key="new-income", row=24)
    _, left = await publish(1, replace(report, rows=(before, revenue)))
    _, right = await publish(1, replace(report, rows=(before, after)), OTHER)
    old_key, new_key = left[revenue.row], right[after.row]
    await _decide(local_service, (old_key, "concept.set", "revenue"))
    await _decide(local_service, (new_key, "concept.set", "revenue"), job=OTHER)
    result = await _compare(app, local_service)
    assert result["structure"]["rows_added"] == [new_key]
    assert result["structure"]["rows_removed"] == [old_key]
    assert {"concept": "revenue", "base": old_key, "other": new_key} in result[
        "structure"
    ]["bindings_changed"]
    for side, key in (("added", new_key), ("removed", old_key)):
        [finding] = result["findings"][side]
        assert finding["binding_key"] == key
        assert finding["fingerprint"] == fingerprint("missing_unit", key, "", "", "")
