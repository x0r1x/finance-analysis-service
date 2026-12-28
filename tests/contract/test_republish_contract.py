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
from finance_analysis.domain.kernel import NotFound, PreconditionFailed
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


async def _pending_unit(service, head, owner, after_done, monkeypatch):
    _, result = await service._write_decisions(
        JOB, {"kind": "unit.set", "value": "money", "target": owner}, ACTOR, None
    )
    assert result["results"][0]["status"] == "accepted"
    if after_done:

        async def stop(*args):
            raise InterruptedError

        with monkeypatch.context() as stopped:
            stopped.setattr(service, "_publish_head", stop)
            with pytest.raises(InterruptedError):
                await service._fold_derived(JOB, head, head.token, head.fence)
    assert (await service.books.read_head(JOB))[0].as_dict() == head.as_dict()
    events = await service.guard.read_all(JOB)
    assert len(events) == 1
    return events


@pytest.mark.parametrize("after_done", [False, True])
async def test_interruption_never_reissues_a_published_build(
    publish, local_service, app, monkeypatch, after_done
):
    service = local_service
    report = _report()
    head, owners = await publish("same", report)
    owner = owners[report.rows[0].row]
    events = await _pending_unit(service, head, owner, after_done, monkeypatch)
    path = service.store.root / keys.manifest_key(JOB, head.build_key)
    saved = path.read_bytes()
    path.unlink()
    files = set(path.parent.rglob("*"))
    async with _client(app) as client:
        for _ in range(2):
            response = await client.post(
                f"/v1/books/{JOB}:load", headers=HEADERS, json={}
            )
            assert response.status_code == 404, response.text
            assert (await service.books.read_head(JOB))[0].as_dict() == head.as_dict()
            assert await service.guard.read_all(JOB) == events
            assert set(path.parent.rglob("*")) == files
    path.write_bytes(saved)
    for _ in range(2):
        current, new_owners = await publish("same", report)
        assert current.build_key == head.build_key and current.state_seq == 1
        assert new_owners == owners and not await _review(service, current)
        semantics = await service.books.dataset_rows(JOB, current, "row_semantics")
        assert [
            r["binding_key"]
            for r in semantics
            if json.loads(r["evidence_json"]).get("unit") == "money"
        ] == [owner]
        assert await service.guard.read_all(JOB) == events
    assert {
        r["row_num"]: r["binding_key"]
        for r in await service.books.dataset_rows(JOB, head, "dim_row")
    } == owners


@pytest.mark.parametrize("missing", ["manifest.json", "fact_observation.parquet"])
async def test_damaged_historical_build_is_not_recreated(
    publish, local_service, missing
):
    service = local_service
    report = _report()
    old, _ = await publish(1, report)
    current, _ = await publish(2, report)
    folder = (service.store.root / keys.manifest_key(JOB, old.build_key)).parent
    [path] = folder.rglob(missing)
    path.unlink()
    with pytest.raises(NotFound):
        await publish(1, report)
    assert not path.exists()
    assert (await service.books.read_head(JOB))[0].as_dict() == current.as_dict()


@pytest.mark.parametrize("damage", ["base", "marker", "projection", "derived"])
async def test_resume_requires_matching_base_and_derived(
    publish, local_service, monkeypatch, damage
):
    service = local_service
    report = _report()
    head, owners = await publish(1, report)
    owner = owners[report.rows[0].row]
    journal = await _pending_unit(service, head, owner, True, monkeypatch)
    derive = await service._current_derive(JOB, head)
    folder = (service.store.root / keys.manifest_key(JOB, head.build_key)).parent
    marker = service.store.root / keys.derived_done(JOB, head.build_key, derive)
    if damage in {"marker", "projection"}:
        done = json.loads(marker.read_bytes())
        if damage == "marker":
            done["state_seq"] = 0
        else:
            done["projection_sha256"] = "a" * 64
        marker.write_text(json.dumps(done))
    else:
        if damage == "base":
            [path] = folder.rglob("dim_row.parquet")
        else:
            [path] = marker.parent.rglob("row_semantics.parquet")
        rows = pq.read_table(path).to_pylist()
        rows[0]["binding_key"] = "a" * 40
        pq.write_table(pa.Table.from_pylist(rows), path)
    with pytest.raises(PreconditionFailed):
        await publish(1, report)
    assert (await service.books.read_head(JOB))[0].as_dict() == head.as_dict()
    assert await service.guard.read_all(JOB) == journal


@pytest.mark.parametrize("same_cache", [True, False])
@pytest.mark.parametrize("prior_code", [None, "стр. 4129"])
async def test_code_of_competing_duplicate_blocks_reuse_and_returns_on_rollback(
    publish, local_service, same_cache, prior_code
):
    report = _report()
    first, second, stable = report.rows
    first = replace(first, line_code=prior_code)
    second = replace(second, line_code="стр. 4229")
    if same_cache:
        second = replace(second, series=first.series)
    before = replace(report, rows=(second, stable, first))
    _, owners = await publish(1, before)
    owner = owners[first.row]
    await _decide(local_service, (owner, "unit.set", "money"))
    after = replace(first, series=second.series, line_code=second.line_code)
    head, current = await publish(2, replace(report, rows=(after, stable)))
    assert current[first.row] not in owners.values()
    assert current[stable.row] == owners[stable.row]
    assert await _review(local_service, head) == [owner]
    semantics = await local_service.books.dataset_rows(JOB, head, "row_semantics")
    assert all("unit" not in json.loads(r["evidence_json"]) for r in semantics)
    restored, current = await publish(1, before)
    assert current == owners and not await _review(local_service, restored)
    semantics = await local_service.books.dataset_rows(JOB, restored, "row_semantics")
    assert [
        r["binding_key"] for r in semantics if "unit" in json.loads(r["evidence_json"])
    ] == [owner]
    assert len(await local_service.guard.read_all(JOB)) == 1


@pytest.mark.parametrize("competing", ["uncoded", "gone", None])
async def test_code_follows_duplicate_evidence_across_an_uncoded_snapshot(competing):
    report = _report()
    a, b, stable = report.rows
    a = replace(a, label="Lease payments")
    b = replace(b, label=a.label, series=a.series)
    source = replace(b, line_code="стр. 4321")
    state = {}
    old = {}
    keys = []
    for index, rows in enumerate(
        [
            (a, source, stable) if competing else (a, stable),
            (a, b, stable) if competing == "uncoded" else (a, stable),
            (replace(a, line_code=source.line_code), stable),
        ]
    ):
        data = replace(report, rows=rows)
        old, _ = project(
            data,
            model_id=JOB,
            build=str(index),
            binding_sources=state,
            previous_rows=old.get("dim_row"),
            previous_facts=old.get("fact_observation"),
            previous_evidence=binding_evidence(report),
        )
        keys.append(old["dim_row"][0]["binding_key"])
    assert keys[0] == keys[1]
    assert (keys[0] != keys[2]) == bool(competing)


def _periods(axis, *bases, kind="time"):
    template = _report().axes[AXIS]
    return replace(
        template,
        id=axis,
        axis_kind=kind,
        periods=tuple(
            replace(template.periods[0], period_key=base, index=i, col=i + 7)
            for i, base in enumerate(bases)
        ),
    )


async def _reject_phase(service, target, value="operation"):
    before = await service.guard.read_all(JOB)
    result = await service.submit_decisions(
        JOB, {"kind": "phase.set", "target": target, "value": value}, ACTOR, wait_sec=60
    )
    assert result["results"][0]["status"] == "rejected"
    assert before == await service.guard.read_all(JOB)


@pytest.mark.parametrize(
    "axis,base",
    [
        ("План+Факт!r3", "2025"),
        ("Base+High!r12", "Year+1"),
        ("CF!r5", "Office!r3+2025"),
    ],
)
async def test_phase_target_uses_the_actual_axis_and_base(
    publish, local_service, axis, base
):
    target = f"{axis}+{base}"
    data = _report()
    periods = _periods(axis, base + "@plan", base + "@fact", "2038")
    params = _periods("Inputs!r4", "value", kind="params")
    report = replace(data, axes={axis: periods, params.id: params})
    _, owners = await publish(1, report)
    owner = owners[data.rows[0].row]
    await _reject_phase(local_service, owner)
    await _reject_phase(local_service, "Inputs!r4+value")
    await _decide(
        local_service, (target, "phase.set", "operation"), (owner, "unit.set", "money")
    )
    await _reject_phase(local_service, axis + "+2038", "construction")
    for version in (1, 2, 1):
        head, _ = await publish(version, report)
        semantics = await local_service.books.dataset_rows(
            JOB, head, "period_semantics"
        )
        assert {p["period_id"] for p in semantics if p["phase"] == "operation"} == {
            base + "@plan",
            base + "@fact",
        }
        assert not await _review(local_service, head)
        assert len(await local_service.guard.read_all(JOB)) == 2


@pytest.mark.parametrize("reverse", [True, False])
async def test_ambiguous_phase_rejected_then_suspended_on_republication(
    publish, local_service, reverse
):
    left = _periods("Plan!r3", "Office!r3+2025")
    right = _periods("Plan!r3+Office!r3", "2025")
    target = "Plan!r3+Office!r3+2025"
    axes = (left, right) if reverse else (right, left)
    both = replace(_report(), axes={ax.id: ax for ax in axes})
    unique = replace(both, axes={right.id: right})
    other = replace(both, axes={left.id: left})
    await publish("collision", both)
    await _reject_phase(local_service, target)
    await publish("unique", unique)
    await _decide(local_service, (target, "phase.set", "operation"))
    journal = await local_service.guard.read_all(JOB)
    for name, data in [
        ("collision", both),
        ("another", both),
        ("wrong-axis", other),
        ("unique", unique),
    ]:
        head, _ = await publish(name, data)
        sem = await local_service.books.dataset_rows(JOB, head, "period_semantics")
        assert [p["axis_id"] for p in sem if p["phase"]] == (
            [right.id] if data is unique else []
        )
        assert await _review(local_service, head) == (
            [] if data is unique else [target]
        )
        assert await local_service.guard.read_all(JOB) == journal


async def test_reconfirm_phase_on_different_axis_with_same_text(publish, local_service):
    target = "Plan!r3+Office!r3+2025"
    left = _periods("Plan!r3", "Office!r3+2025")
    right = _periods("Plan!r3+Office!r3", "2025")
    report = _report()
    await publish(1, replace(report, axes={left.id: left}))
    await _decide(local_service, (target, "phase.set", "operation"))
    head, _ = await publish(2, replace(report, axes={right.id: right}))
    assert await _review(local_service, head) == [target]
    for _ in range(2):
        result = await local_service.submit_decisions(
            JOB,
            {
                "kind": "phase.set",
                "target": target,
                "value": "operation",
                "expected_seq": 1,
            },
            ACTOR,
            wait_sec=60,
        )
        await local_service.settle()
        assert result["results"][0]["record_seq"] == 2
    assert len(await local_service.guard.read_all(JOB)) == 2
    current = (await local_service.books.read_head(JOB))[0]
    assert not await _review(local_service, current)
    [period] = await local_service.books.dataset_rows(JOB, current, "period_semantics")
    assert (period["axis_id"], period["phase"]) == (right.id, "operation")
