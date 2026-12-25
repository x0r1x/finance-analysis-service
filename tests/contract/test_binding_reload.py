"""A duplicate path is not an identity when a builder republishes the same file."""

import json
from dataclasses import replace

import pytest

from finance_analysis.application.project import project
from finance_analysis.domain.book import Actor, NotModified
from tests.conftest import JOB


@pytest.mark.asyncio
async def test_decisions_follow_physical_rows_across_republication(
    local_service, monkeypatch
):
    service = local_service
    actor = Actor(user_id="reviewer", client_id="desk")
    original = await service.builder.context(JOB)
    summary = await service.builder.summary(JOB, None)
    a, b, c = original.rows[2:5]
    assert a.sheet == b.sheet == c.sheet and len({a.row, b.row, c.row}) == 3
    rows = tuple(
        replace(r, label="Арендные платежи", label_path=("Расходы",)) for r in (a, b, c)
    )

    async def context(job_id):
        return replace(original, rows=rows, links=())

    async def graph(job_id):
        return ()

    monkeypatch.setattr(service.builder, "context", context)
    monkeypatch.setattr(service.builder, "graph", graph)

    async def load(version, fence=None):
        publication = replace(summary, etag=f'"publication-{version}"')

        async def current(job_id, known_etag):
            return publication

        async def unchanged(job_id, etag):
            assert etag == publication.etag
            return NotModified(etag)

        monkeypatch.setattr(service.builder, "head_summary", unchanged)
        monkeypatch.setattr(service.builder, "summary", current)
        head = await service.perform_load(JOB, actor=actor, fence=fence or version * 10)
        catalog = await service.books.dataset_rows(JOB, head, "dim_row")
        assert len({r["binding_key"] for r in catalog}) == len(catalog)
        return head, {r["row_num"]: r["binding_key"] for r in catalog}

    initial = rows
    _, before = await load(1, fence=1)
    decisions = [
        {"kind": kind, "target": before[row.row], "value": value, "expected_seq": None}
        for row, kind, value in (
            (a, "sign.set", "outflow"),
            (a, "unit.set", "money"),
            (b, "sign.set", "inflow"),
        )
    ]
    await service.submit_decisions(JOB, {"decisions": decisions}, actor, wait_sec=60)
    await service.settle()
    journal = await service.guard.read_all(JOB)
    assert len(journal) == 3

    rows = (
        rows[2],
        replace(rows[0], row_key="moved", label_path=("Затраты",)),
        rows[1],
    )
    head, after = await load(2)
    assert head.state_seq == 3
    assert after == before
    semantics = {
        r["row_key"]: r
        for r in await service.books.dataset_rows(JOB, head, "row_semantics")
    }
    assert semantics["moved"]["sign"] == "outflow"
    assert json.loads(semantics["moved"]["evidence_json"])["unit"] == "money"
    assert "unit" not in json.loads(semantics[c.row_key]["evidence_json"])
    assert semantics[b.row_key]["sign"] == "inflow"
    assert await service.guard.read_all(JOB) == journal

    # A removed duplicate cannot donate its decision to a newly detected row.
    replacement = replace(rows[0], row=c.row + 100, row_key="new-row")
    rows = (replacement, rows[0], rows[2])
    removed, next_keys = await load(3)
    assert before[a.row] not in next_keys.values()
    assert next_keys[b.row] == before[b.row]
    assert next_keys[c.row] == before[c.row]

    manifest = await service.books.manifest(JOB, removed.build_key)
    assert {
        "code": "binding_review_required",
        "params": {"binding_key": before[a.row]},
    } in manifest["warnings"]

    # A subsequent publication still cannot reuse an orphaned journal key.
    rows = (replace(replacement, row=c.row + 200, row_key="another"), *rows[1:])
    _, later = await load(4)
    assert before[a.row] not in later.values()

    rows = initial
    restored, keys = await load(1, fence=50)
    assert keys == before
    assert restored.state_seq == len(journal)
    assert await service.guard.read_all(JOB) == journal


@pytest.mark.asyncio
async def test_same_row_side_tables_require_distinct_identity(builder):
    original = await builder.context(JOB)
    left = replace(original.rows[2], label="Rent")
    right = replace(left, row_key="right-panel")
    old, _ = project(replace(original, rows=(left, right)), model_id=JOB, build="first")
    a, b = (r["binding_key"] for r in old["dim_row"])
    for second in (right, replace(right, row_key="ambiguous")):
        new, warnings = project(
            replace(original, rows=(second, left)),
            model_id=JOB,
            build="next",
            previous_rows=old["dim_row"],
            decision_keys=frozenset((a, b)),
        )
        other, same = (r["binding_key"] for r in new["dim_row"])
        assert same == a
        if second == right:
            assert other == b
        else:
            assert other not in (a, b)
            assert any(w.get("params", {}).get("binding_key") == b for w in warnings)
