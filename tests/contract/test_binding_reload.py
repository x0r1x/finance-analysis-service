"""A duplicate path is not an identity when a builder republishes the same file."""

import json
from dataclasses import replace

import pytest

from finance_analysis.adapters.builder.acl import parse_context
from finance_analysis.application.project import binding_evidence, project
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
            previous_facts=old["fact_observation"],
            decision_keys=frozenset((a, b)),
        )
        other, same = (r["binding_key"] for r in new["dim_row"])
        assert same == a
        if second == right:
            assert other == b
        else:
            assert other not in (a, b)
            assert any(w.get("params", {}).get("binding_key") == b for w in warnings)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "rollback",
        "side",
        "same_key_new_columns",
        "empty",
        "bridge",
        "churn",
        "wide",
        "wide_same_label",
        "wide_return",
        "wide_missing",
        "wide_previous_right",
        "wide_interrupted_right",
        "interrupted",
        "first_interrupted",
    ],
)
async def test_invisible_owner_cannot_donate_a_decision(
    local_service, monkeypatch, case
):
    service = local_service
    actor = Actor(user_id="reviewer", client_id="desk")
    book = await service.builder.context(JOB)
    summary = await service.builder.summary(JOB, None)
    first, common, added = (
        replace(row, label="Платежи", label_path=("Договоры",))
        for row in book.rows[2:5]
    )
    left = book.axes[first.series[0].axis_id]
    right = replace(
        left,
        id="other",
        periods=tuple(replace(period, col=period.col + 24) for period in left.periods),
    )
    replacement = replace(
        first,
        row_key="other" if case == "side" else first.row_key,
        block_id=right.id,
        series=(replace(first.series[0], axis_id=right.id),),
    )

    async def load(version, *rows):
        publication = replace(summary, etag=f'"{version}"')

        async def current(job, tag):
            return publication

        async def unchanged(job, tag):
            return NotModified(tag)

        async def graph(job):
            return ()

        async def context(job):
            return replace(
                book, rows=rows, axes={left.id: left, right.id: right}, links=()
            )

        monkeypatch.setattr(service.builder, "summary", current)
        monkeypatch.setattr(service.builder, "head_summary", unchanged)
        monkeypatch.setattr(service.builder, "context", context)
        monkeypatch.setattr(service.builder, "graph", graph)
        async with service.support.lock(
            f"book:{JOB}", service.settings.lock_ttl_ms
        ) as lock:
            head = await service.perform_load(JOB, actor=actor, fence=lock.fence)
        catalog = await service.books.dataset_rows(JOB, head, "dim_row")
        return head, {row["row_key"]: row["binding_key"] for row in catalog}

    if case == "empty":
        first, replacement, right = _blank_joint(first, replacement, left, right)
    if case.startswith("wide"):
        first = replace(first, label_col=2)
        replacement = replace(replacement, label_col=14 if case == "wide" else 2)
        wide = replace(first, series=first.series + replacement.series)
        original = await _publish_wide(
            service, monkeypatch, load, wide, replacement, common, case
        )

    interrupted = case in {"interrupted", "first_interrupted"}
    version, owner = "first", first
    if interrupted:
        await _interrupt_load(service, monkeypatch, load, first, common, added, case)
        version, owner = "new", added
    initial, keys = await load(version, owner, common)
    if case == "churn":
        await _check_retired(load, first, common, keys[first.row_key])
        return
    target = keys[owner.row_key]
    if case == "rollback":
        await load("partial", common)
        _, later = await load("new", added, common)
        target = later[added.row_key]
    await service.submit_decisions(
        JOB,
        {
            "decisions": [
                {
                    "kind": "unit.set",
                    "target": target,
                    "value": "money",
                    "expected_seq": None,
                }
            ]
        },
        actor,
        wait_sec=60,
    )
    await service.settle()
    if case == "bridge":
        mid = replace(
            first,
            axisless=True,
            kind="abstract",
            series=(),
            values=(),
            normalized_values=(),
            value_statuses=(),
        )
        interim, pending = await load("no-axis", mid, common)
        assert target not in pending.values()
        assert target in interim.binding_review
    if case.startswith("wide"):
        await _reactivate_wide(service, load, wide, common, case, original, target)
    if interrupted or case == "rollback":
        head, restored = await load("first", first, common)
        assert (head.build_key == initial.build_key) == (not interrupted)
        assert (restored == keys) == (not interrupted)
    else:
        head, restored = await load("replacement", replacement, common)
    assert head.state_seq == 1
    assert target not in restored.values()
    semantics = await service.books.dataset_rows(JOB, head, "row_semantics")
    assert all(
        json.loads(row["evidence_json"]).get("unit") != "money" for row in semantics
    )
    manifest = await service.books.manifest(JOB, head.build_key)
    assert {
        "code": "binding_review_required",
        "params": {"binding_key": target},
    } in manifest["warnings"]
    if interrupted or case.startswith("wide"):
        back, owners = await load(version, owner, common)
        assert back.build_key == initial.build_key and owners == keys
        assert not back.binding_review
        rows = await service.books.dataset_rows(JOB, back, "row_semantics")
        assert [
            r["row_key"]
            for r in rows
            if json.loads(r["evidence_json"]).get("unit") == "money"
        ] == [owner.row_key]


async def _publish_wide(service, monkeypatch, load, wide, right, common, case):
    from finance_analysis.application import keys

    if case in {"wide", "wide_same_label"}:
        return None
    head, _ = await load("wide", wide, common)
    path = keys.manifest_key(JOB, head.build_key)
    raw = await service.store.get(path)
    if case == "wide_previous_right":
        await load("replacement", right, common)
        await load("wide", wide, common)
    if case == "wide_interrupted_right":

        async def fail(*args, **kwargs):
            raise InterruptedError("derive")

        with monkeypatch.context() as patch:
            patch.setattr(service, "_derive", fail)
            with pytest.raises(InterruptedError):
                await load("replacement", right, common)
    return path, raw


async def _reactivate_wide(service, load, wide, common, case, original, target):
    journal = await service.guard.read_all(JOB)
    if case == "wide_missing":
        await load("absent", common)
    head, expanded = await load("wide", wide, common)
    if case in {"wide_previous_right", "wide_interrupted_right"}:
        assert expanded[wide.row_key] != target
        assert target in head.binding_review
    else:
        assert expanded[wide.row_key] == target
        assert not head.binding_review
    if original:
        path, raw = original
        assert await service.store.get(path) == raw
    assert await service.guard.read_all(JOB) == journal


def _blank_joint(first, replacement, left, right):
    # Only an empty column is common to both panels.
    def blank(row, index):
        series = row.series[0]
        values = list(series.values)
        statuses = list(series.value_statuses)
        values[index] = None
        statuses[index] = "empty"
        series = replace(series, values=tuple(values), value_statuses=tuple(statuses))
        return replace(row, series=(series,))

    first = blank(first, -1)
    replacement = blank(replacement, 0)
    right = replace(
        right,
        periods=(
            replace(right.periods[0], col=left.periods[-1].col),
            *right.periods[1:],
        ),
    )

    return first, replacement, right


async def _interrupt_load(service, monkeypatch, load, first, common, added, case):
    if case == "interrupted":
        await load("seed", replace(added, row=added.row + 200), common)

    async def fail_after_manifest(*args, **kwargs):
        raise InterruptedError("derive")

    with monkeypatch.context() as patch:
        patch.setattr(service, "_derive", fail_after_manifest)
        with pytest.raises(InterruptedError, match="derive"):
            await load("first", first, common)


async def _check_retired(load, first, common, initial):
    issued = {initial}
    for i in range(4):
        head, _ = await load(f"absent-{i}", common)
        assert len(head.retired_binding_keys) <= 1
        _, visible = await load(f"present-{i}", first, common)
        assert visible[first.row_key] not in issued
        issued.add(visible[first.row_key])


def _unit_snapshot(*, as_unit, cache="тыс. руб.", col=8, role="unit", label_col=3):
    # An input formerly read as a series value is now a local row attribute.
    block = "parameters" if as_unit else "costs"
    columns = (12, 13) if as_unit else (8, 9)
    data = {
        "sheet": "Budget",
        "block_id": block,
        "label_col": label_col,
        "kind": "params",
        "periods": [{"col": c, "period_key": f"p{c}"} for c in columns],
        "rows": [
            {
                "sheet": "Budget",
                "row_key": block,
                "row": 12,
                "label": "Расходы на аренду",
                "kind": "abstract" if as_unit else "fact",
                "cells": [{"col": col, "role": role, "cached_value": cache}]
                if as_unit
                else [],
                "series": [
                    {
                        "axis_id": block,
                        "values": [None, None] if as_unit else ["тыс. руб.", None],
                        "value_statuses": ["not_applicable"] * 2
                        if as_unit
                        else ["cached", "empty"],
                    }
                ],
            }
        ],
    }
    return parse_context({"blocks": [data], "axes": []})


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"cache": ""},
        {"cache": "USD"},
        {"col": 7},
        {"role": "note"},
        {"label_col": 6},
        {"label_col": None},
    ],
)
def test_unit_cell_must_confirm_the_same_source(change):
    source = _unit_snapshot(as_unit=False)
    old, _ = project(source, model_id=JOB, build="a")
    key = old["dim_row"][0]["binding_key"]
    current, warnings = project(
        _unit_snapshot(as_unit=True, **change),
        model_id=JOB,
        build="b",
        previous_rows=old["dim_row"],
        previous_facts=old["fact_observation"],
        previous_evidence=binding_evidence(source),
        decision_keys=frozenset({key}),
    )
    assert (current["dim_row"][0]["binding_key"] == key) == (not change)
    assert bool(warnings) == bool(change)


@pytest.mark.asyncio
async def test_reclassified_unit_survives_fresh_etags(local_service, monkeypatch):
    service = local_service
    actor = Actor(user_id="reviewer", client_id="desk")
    summary = await service.builder.summary(JOB, None)

    async def unchanged(job, tag):
        return NotModified(tag)

    async def graph(job):
        return ()

    monkeypatch.setattr(service.builder, "head_summary", unchanged)
    monkeypatch.setattr(service.builder, "graph", graph)
    owners = []
    for i, as_unit in enumerate((False, True, True, False), 1):

        async def context(job, as_unit=as_unit):
            return _unit_snapshot(as_unit=as_unit)

        monkeypatch.setattr(service.builder, "context", context)
        head = await service.perform_load(
            JOB, actor=actor, fence=i, summary=replace(summary, etag=f'"release{i}"')
        )
        rows = await service.books.dataset_rows(JOB, head, "dim_row")
        owners.append(rows[0]["binding_key"])
    assert len(set(owners)) == 1


@pytest.mark.asyncio
async def test_same_publication_upgrade_keeps_unmeasured_rows(
    local_service, monkeypatch
):
    from finance_analysis.application.service.loads import ingestion

    service = local_service
    actor = Actor(user_id="reviewer", client_id="desk")
    summary = await service.builder.summary(JOB, None)

    async def unchanged(job, tag):
        return NotModified(tag)

    async def graph(job):
        return ()

    async def context(job):
        return _unit_snapshot(as_unit=True, cache="")

    monkeypatch.setattr(service.builder, "head_summary", unchanged)
    monkeypatch.setattr(service.builder, "graph", graph)
    monkeypatch.setattr(service.builder, "context", context)
    owners = []
    for i in (1, 2):
        monkeypatch.setattr(ingestion, "FAS_PROJECTION_VERSION", f"schema-{i}")
        head = await service.perform_load(JOB, actor=actor, fence=i, summary=summary)
        rows = await service.books.dataset_rows(JOB, head, "dim_row")
        owners.append(rows[0]["binding_key"])
    assert owners[0] == owners[1]


def test_unmeasured_label_cannot_bridge_to_a_new_series():
    empty = _unit_snapshot(as_unit=True, cache="")
    old, _ = project(empty, model_id=JOB, build="a")
    key = old["dim_row"][0]["binding_key"]
    # The initial migration has no recorded column for the label.
    args = {"previous_rows": old["dim_row"], "previous_facts": old["fact_observation"]}
    unchanged, _ = project(empty, model_id=JOB, build="b", **args)
    assert unchanged["dim_row"][0]["binding_key"] == key
    unknown, warnings = project(
        empty, model_id=JOB, build="c", decision_keys=frozenset({key}), **args
    )
    assert unknown["dim_row"][0]["binding_key"] != key
    assert warnings
    row = empty.rows[0]
    args["previous_evidence"] = binding_evidence(empty)
    same, warnings = project(
        empty, model_id=JOB, build="same", decision_keys=frozenset({key}), **args
    )
    assert same["dim_row"][0]["binding_key"] == key and not warnings
    moved = replace(empty, rows=(replace(row, label_col=10),))
    changed, warnings = project(
        moved, model_id=JOB, build="moved", decision_keys=frozenset({key}), **args
    )
    assert changed["dim_row"][0]["binding_key"] != key and warnings
    data = replace(
        row.series[0], values=("0", None), value_statuses=("zero_explicit", "empty")
    )
    populated = replace(empty, rows=(replace(row, series=(data,)),))
    new, warnings = project(
        populated, model_id=JOB, build="d", decision_keys=frozenset({key}), **args
    )
    assert new["dim_row"][0]["binding_key"] != key
    assert warnings


@pytest.mark.asyncio
async def test_stale_source_update_cannot_widen_proof(local_service):
    from finance_analysis.application import keys
    from finance_analysis.application.service.loads.ingestion import _reserve_sources
    from finance_analysis.domain.kernel import BookBusy

    store = local_service.store
    key = keys.binding_sources_key(JOB)
    manifest = keys.manifest_key(JOB, "0" * 16)
    original = {"owner": ["Budget!C8", "Budget!D8"]}
    await _reserve_sources(store, key, None, original, manifest)
    token = await store.stat(key)
    narrowed = {"owner": ["Budget!C8"]}
    await _reserve_sources(store, key, token, narrowed, manifest)
    for stale in (None, token):
        with pytest.raises(BookBusy):
            await _reserve_sources(store, key, stale, original, manifest)
    assert json.loads(await store.get(key)) == narrowed


def _moved_table(delta=0, *, change=""):
    sheet = "Отчёт"
    header = 3 if change == "header" else 3 + delta
    axis = f"{sheet}!r{header}"
    rows = []
    for i, label in enumerate(("Выручка", "Rent", "Платежи")):
        if change == "single" and i:
            continue
        if change == "missing" and i == 2 and delta:
            continue
        if change == "same":
            label = "Платежи"
        n = 10 + 5 * i + delta
        if change == "partial" and i == 2 and delta:
            n += 1
        value = "100" if change == "same" else str(100 + i)
        if change == "cache" and delta and i == 2:
            value = "900"
        status = "empty" if change == "status" and delta and i == 2 else "cached"
        rows.append(
            {
                "sheet": sheet,
                "row": n,
                "row_key": f"{sheet}|{n}|{axis}",
                "kind": "fact",
                "label": label,
                "label_path": ["Операционная деятельность"],
                "series": [
                    {"axis_id": axis, "values": [value], "value_statuses": [status]}
                ],
            }
        )
    period = {
        "col": 7 if change == "column" and delta else 6,
        "period_key": "2030" if change == "period" and delta else "2029",
    }
    return parse_context(
        {
            "axes": [],
            "blocks": [
                {
                    "sheet": sheet,
                    "kind": "params",
                    "block_id": axis,
                    "label_col": 2,
                    "periods": [period],
                    "rows": rows,
                }
            ],
        }
    )


@pytest.mark.parametrize(
    "change",
    [
        "",
        "single",
        "same",
        "partial",
        "missing",
        "header",
        "cache",
        "status",
        "column",
        "period",
    ],
)
def test_complete_row_shift_requires_independent_evidence(change):
    original = _moved_table(change=change)
    old, _ = project(original, model_id=JOB, build="initial")
    target = old["dim_row"][0]["binding_key"]
    moved = _moved_table(3, change=change)
    new, warnings = project(
        moved,
        model_id=JOB,
        build="after",
        previous_rows=old["dim_row"],
        previous_facts=old["fact_observation"],
        previous_evidence=binding_evidence(original),
        decision_keys=frozenset({target}),
    )
    assert (new["dim_row"][0]["binding_key"] == target) == (not change)
    assert bool(warnings) == bool(change)


@pytest.mark.asyncio
async def test_only_one_initial_build_may_issue_the_original_keys(local_service):
    from finance_analysis.application.service.loads.ingestion import (
        _claim_initial_build,
    )

    store = local_service.store
    assert await _claim_initial_build(store, JOB, "a" * 16)
    assert not await _claim_initial_build(store, JOB, "b" * 16)
    assert await _claim_initial_build(store, JOB, "a" * 16)


@pytest.mark.parametrize("side", ["left", "right"])
def test_shifted_wide_row_preserves_source_restriction(side):
    def table(delta, values):
        book = _moved_table(delta)
        axis = next(iter(book.axes.values()))
        period = replace(axis.periods[0], col=14, index=1, period_key="2030")
        axis = replace(axis, periods=(*axis.periods, period))
        first, *rest = book.rows
        statuses = tuple("cached" if v else "empty" for v in values)
        series = replace(first.series[0], values=values, value_statuses=statuses)
        return replace(
            book, axes={axis.id: axis}, rows=(replace(first, series=(series,)), *rest)
        )

    old = table(0, ("100", "210"))
    wide = table(3, ("100", "210"))
    base, _ = project(old, model_id=JOB, build="base")
    key = base["dim_row"][0]["binding_key"]
    limits = {key: ["Отчёт!F10"]}
    evidence = binding_evidence(wide)
    moved, _ = project(
        wide,
        model_id=JOB,
        build="moved",
        previous_rows=base["dim_row"],
        previous_facts=base["fact_observation"],
        previous_evidence=binding_evidence(old),
        current_evidence=evidence,
        binding_sources=limits,
        decision_keys=frozenset({key}),
    )
    assert moved["dim_row"][0]["binding_key"] == key
    narrow = table(3, ("100", None) if side == "left" else (None, "210"))
    current, warnings = project(
        narrow,
        model_id=JOB,
        build="current",
        previous_rows=moved["dim_row"],
        previous_facts=moved["fact_observation"],
        previous_evidence=evidence,
        binding_sources=limits,
        decision_keys=frozenset({key}),
    )
    assert (current["dim_row"][0]["binding_key"] == key) == (side == "left")
    assert bool(warnings) == (side == "right")
    assert limits == {key: ["Отчёт!F10"]}


@pytest.mark.parametrize("delta", [-2, -1, 1, 2])
@pytest.mark.parametrize("identical", [False, True])
@pytest.mark.parametrize(
    "change", ["", "partial", "cache", "missing", "status", "header"]
)
def test_unproved_header_move_cannot_reassign_an_occupied_address(
    delta, identical, change
):
    def adjacent(move):
        book = _moved_table(move, change=change)
        rows = list(book.rows)
        for i in range(2):
            row = rows[i]
            n = 10 + i * abs(delta) + move
            rows[i] = replace(
                row,
                row=n,
                row_key=f"{row.sheet}|{n}|{row.block_id}",
                label="Аренда",
                label_path=(f"Договор {0 if identical else i}",),
                series=rows[0].series if identical else row.series,
            )
        return replace(book, rows=tuple(rows))

    original = adjacent(0)
    old, _ = project(original, model_id=JOB, build="initial")
    owner = 1 if delta > 0 else 0
    key = old["dim_row"][owner]["binding_key"]
    moved, warnings = project(
        adjacent(delta),
        model_id=JOB,
        build="after",
        previous_rows=old["dim_row"],
        previous_facts=old["fact_observation"],
        previous_evidence=binding_evidence(original),
        decision_keys=frozenset({key}),
    )
    targets = [r["row_num"] for r in moved["dim_row"] if r["binding_key"] == key]
    assert targets == ([] if change else [10 + owner * abs(delta) + delta])
    assert bool(warnings) == bool(change)


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("swap", [False, True])
def test_duplicate_paths_distinguish_a_swap_from_a_section_rename(legacy, swap):
    book = _moved_table()
    paths = ("Север", "Юг", "Магазин")

    def table(sections):
        return replace(
            book,
            rows=tuple(
                replace(r, label="Rent", label_path=(p,))
                for r, p in zip(book.rows, sections, strict=True)
            ),
        )

    original = table(paths)
    changed = table(("Юг", "Север", "Магазин") if swap else ("Аренда",) * 3)
    old, _ = project(original, model_id=JOB, build="before")
    keys = [r["binding_key"] for r in old["dim_row"]]
    new, warnings = project(
        changed,
        model_id=JOB,
        build="after",
        previous_rows=old["dim_row"],
        previous_facts=old["fact_observation"],
        previous_evidence=None if legacy else binding_evidence(original),
        decision_keys=frozenset(keys),
    )
    current = [r["binding_key"] for r in new["dim_row"]]
    assert current[2] == keys[2]
    assert set(current) & set(keys[:2]) == (set() if swap else set(keys[:2]))
    assert len(warnings) == (2 if swap else 0)


@pytest.mark.parametrize("insert", [False, True])
@pytest.mark.parametrize("owner", [0, 1])
def test_one_displaced_path_invalidates_an_occupied_address(insert, owner):
    book = _moved_table()
    rows = tuple(
        replace(r, label="Платежи", label_path=(section,))
        for r, section in zip(
            book.rows, ("Филиал А", "Филиал Б", "Магазин"), strict=True
        )
    )
    all_rows = replace(book, rows=rows)
    displaced = replace(
        rows[1 - owner], row=rows[owner].row, row_key=rows[owner].row_key
    )
    fewer = replace(book, rows=(displaced, rows[2]))
    source, dest = (fewer, all_rows) if insert else (all_rows, fewer)
    old, _ = project(source, model_id=JOB, build="old")
    key = old["dim_row"][0 if insert else owner]["binding_key"]
    stable = old["dim_row"][-1]["binding_key"]
    new, warnings = project(
        dest,
        model_id=JOB,
        build="new",
        previous_rows=old["dim_row"],
        previous_facts=old["fact_observation"],
        previous_evidence=binding_evidence(source),
        decision_keys=frozenset({key, stable}),
    )
    assert key not in {r["binding_key"] for r in new["dim_row"]}
    assert new["dim_row"][-1]["binding_key"] == stable
    assert warnings == [
        {"code": "binding_review_required", "params": {"binding_key": key}}
    ]


@pytest.mark.parametrize("move", [-1, 1])
@pytest.mark.parametrize("shared", [True, False])
def test_moved_duplicates_preserve_a_stationary_peer(move, shared):
    book = _moved_table()

    def table(delta):
        rows = []
        for i, row in enumerate(book.rows):
            n = 10 + i + delta if i < 2 else row.row
            path = "Расходы" if shared or i < 2 else "Филиал"
            rows.append(
                replace(
                    row,
                    row=n,
                    row_key=f"{row.sheet}|{n}|{row.block_id}",
                    label="Rent",
                    label_path=(path,),
                )
            )
        return replace(book, rows=tuple(rows))

    original = table(0)
    old, _ = project(original, model_id=JOB, build="old")
    owner = old["dim_row"][1 if move > 0 else 0]["binding_key"]
    fixed = old["dim_row"][2]["binding_key"]
    new, warnings = project(
        table(move),
        model_id=JOB,
        build="new",
        previous_rows=old["dim_row"],
        previous_facts=old["fact_observation"],
        previous_evidence=binding_evidence(original),
        decision_keys=frozenset({owner, fixed}),
    )
    assert owner not in {r["binding_key"] for r in new["dim_row"]}
    assert new["dim_row"][2]["binding_key"] == fixed
    assert warnings == [
        {"code": "binding_review_required", "params": {"binding_key": owner}}
    ]


def _coded_table(delta, code):
    book = _moved_table(delta)
    first, *others = book.rows
    return replace(book, rows=(replace(first, line_code=code), *others))


@pytest.mark.parametrize("delta", [0, 3])
@pytest.mark.parametrize(
    ("original", "current", "conflict"),
    [
        ("стр. 4129", "стр. 4229", True),
        ("стр. 4129", "КОД 4129", False),
        ("4100", "стр. 4100", False),
        ("ф.2 (070)", "ф.2 (2330)", True),
    ],
)
def test_recognized_line_code_is_checked_for_stable_and_moved_rows(
    delta, original, current, conflict
):
    first = _coded_table(0, original)
    old, _ = project(first, model_id=JOB, build="old")
    key = old["dim_row"][0]["binding_key"]
    new, warnings = project(
        _coded_table(delta, current),
        model_id=JOB,
        build="next",
        previous_rows=old["dim_row"],
        previous_facts=old["fact_observation"],
        previous_evidence=binding_evidence(first),
        decision_keys=frozenset({key}),
    )
    assert (new["dim_row"][0]["binding_key"] != key) == conflict
    assert bool(warnings) == conflict


@pytest.mark.parametrize("rollback", [True, False])
@pytest.mark.parametrize("delta", [0, 3])
def test_disappearing_code_does_not_bridge_different_lines(rollback, delta):
    code = "стр. 4129"
    first = _coded_table(0, None if rollback else code)
    old, _ = project(first, model_id=JOB, build="first")
    key = old["dim_row"][0]["binding_key"]
    sources = {}

    def advance(prev, before, after):
        evidence = binding_evidence(after)
        data, warnings = project(
            after,
            model_id=JOB,
            build="after",
            previous_rows=prev["dim_row"],
            previous_facts=prev["fact_observation"],
            previous_evidence=before,
            current_evidence=evidence,
            binding_sources=sources,
            decision_keys=frozenset({key}),
        )
        return data, evidence, warnings

    mid, proof, warnings = advance(
        old, binding_evidence(first), _coded_table(0, code if rollback else None)
    )
    assert mid["dim_row"][0]["binding_key"] == key and not warnings
    if rollback:
        mid, proof = old, binding_evidence(first)
    current, _, warnings = advance(mid, proof, _coded_table(delta, "строка 4229"))
    assert key not in {r["binding_key"] for r in current["dim_row"]} and warnings
    restored, _, warnings = advance(mid, proof, _coded_table(delta, code))
    assert restored["dim_row"][0]["binding_key"] == key and not warnings
