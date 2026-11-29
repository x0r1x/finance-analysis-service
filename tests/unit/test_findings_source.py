"""Источник находок: полный `full`, карточка, impact, история и восстановление."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from finance_analysis.application import keys
from finance_analysis.application.analyses import (
    Analyses,
    Target,
    _index_counts,
    _report_index,
    findings_complete,
    restoration_from_operation,
    restore_findings_source,
)
from finance_analysis.domain.audit import AuditInput
from finance_analysis.domain.book import Actor, Head
from finance_analysis.domain.errors import AlreadyExists, NoAudit, NotFound
from tests.books import job_id

JOB = job_id("rvi")
BUILD = "aee25d4f326363e0"
DERIVE = "b" * 16
STATE = 4
AUDIT = "0000000000000000000000000A"
FULL = "0000000000000000000000000B"
PARTIAL = "0000000000000000000000000C"
RATIOS = "0000000000000000000000000D"
OLDER = "0000000000000000000000000E"
PAGE = "0000000000000000000000000F"
PRINT = "ab" * 20
OTHER = "cd" * 20
MISSING = "ef" * 20
PHRASE = "находка не найдена в последнем отчёте с находками"


class _Listed:
    def __init__(self, key: str) -> None:
        self.key = key


class _Store:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def put(self, key: str, data: bytes) -> None:
        self.objects[key] = data

    async def put_if_absent(self, key: str, data: bytes) -> None:
        if key in self.objects:
            raise AlreadyExists(key)
        self.objects[key] = data

    async def get(self, key: str) -> bytes:
        try:
            return self.objects[key]
        except KeyError:
            raise NotFound(key) from None

    async def list(self, prefix: str):
        for key in sorted(self.objects):
            if key.startswith(prefix):
                yield _Listed(key)


class _Parquet:
    async def write(self, dataset: str, rows: list, *, build_key: str) -> tuple[bytes, int]:
        return b"p", len(rows)

    async def read(self, payload: bytes) -> list:
        return []

    async def schema_tag(self, dataset: str) -> str:
        return "schema"


class _Service:
    def __init__(self, store: _Store) -> None:
        self.store = store
        self.parquet = _Parquet()

    async def _read_head(self, job_id: str):
        return None, None


def _target() -> Target:
    head = Head(build_key=BUILD, state_seq=STATE, derive_key=DERIVE, versions={})
    return Target(head=head, build=BUILD, manifest={}, fresh=False)


def _analyses(store: _Store) -> Analyses:
    return Analyses(_Service(store))


def _finding(print_: str, cell: str = "S!A1") -> dict:
    return {
        "fingerprint": print_,
        "code": "not_in_registry",
        "severity": "high",
        "finding_kind": "error",
        "locations": [{"cell_id": cell, "row_key": None, "axis_id": None, "period_id": None}],
        "params": {},
        "explanation": "x",
    }


def _dumps(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode()


async def _seed(
    store: _Store,
    analysis_id: str,
    kind: str,
    *,
    findings: list | None = None,
    findings_complete: bool | None = None,
    finding_count: int | None = 0,
    result: bool = True,
    result_bytes: bytes | None = None,
) -> None:
    index = {
        "analysis_id": analysis_id,
        "analysis_type": kind,
        "status": "succeeded",
        "build_key": BUILD,
        "state_seq": STATE,
        "derive_key": DERIVE,
    }
    if finding_count is not None:
        index["finding_count"] = finding_count
    if findings_complete is not None:
        index["findings_complete"] = findings_complete
    await store.put(keys.report_index_key(JOB, analysis_id), _dumps(index))
    if result_bytes is not None:
        await store.put(keys.result_key(JOB, BUILD, analysis_id, "result.json"), result_bytes)
        return
    if not result:
        return
    marker = {
        "analysis_id": analysis_id,
        "analysis_type": kind,
        "status": "succeeded",
        "build_key": BUILD,
        "state_seq": STATE,
        "derive_key": DERIVE,
        "result": {"result_data": {"findings": findings or []}},
    }
    if findings_complete is not None:
        marker["findings_complete"] = findings_complete
    await store.put(keys.result_key(JOB, BUILD, analysis_id, "result.json"), _dumps(marker))


def _marker(analysis_id: str, *, status: str = "succeeded") -> dict:
    return {
        "analysis_id": analysis_id,
        "analysis_type": "full",
        "status": status,
        "build_key": BUILD,
        "state_seq": STATE,
        "derive_key": DERIVE,
        "created_at_utc": "2026-11-01T00:00:00Z",
        "finished_at_utc": "2026-11-01T00:00:01Z",
    }


def _operation(body: object, analysis_id: str, *, status: str = "succeeded") -> dict:
    stage: dict = {"analysis_id": analysis_id}
    if body is not None:
        stage["body"] = body
    return {"status": status, "payload": {"stage_args": stage}}


async def _accept_target(job_id, actor, build_key, *, wait_sec):
    return _target()


async def _empty_input(*_args, **_kwargs):
    return AuditInput()


async def _cell_input(*_args, **_kwargs):
    return AuditInput(facts=[{"cell_id": "S!A1", "row_key": "S|1"}])


async def _trace(*_args, **_kwargs):
    return {
        "items": [{"cell_id": "S!A1"}],
        "direction": "precedents",
        "depth": 1,
        "source": "builder",
        "truncated": False,
    }


async def test_complete_full_is_the_findings_source():
    store = _Store()
    await _seed(store, FULL, "full", findings=[_finding(PRINT)], findings_complete=True)
    marker = await _analyses(store)._last_findings_report(JOB, _target())
    assert marker["analysis_id"] == FULL


async def test_partial_full_does_not_displace_a_complete_audit():
    store = _Store()
    await _seed(store, AUDIT, "audit", findings=[_finding(PRINT)])
    await _seed(store, PARTIAL, "full", findings=[_finding(OTHER)], findings_complete=False)
    marker = await _analyses(store)._last_findings_report(JOB, _target())
    assert marker["analysis_id"] == AUDIT


async def test_partial_audit_stays_a_source():
    store = _Store()
    await _seed(store, AUDIT, "audit", findings=[_finding(PRINT)])
    marker = await _analyses(store)._last_findings_report(JOB, _target())
    assert marker["analysis_id"] == AUDIT
    assert "findings_complete" not in marker


async def test_ratios_are_not_a_findings_source():
    store = _Store()
    await _seed(store, RATIOS, "ratios", findings=[_finding(PRINT)])
    with pytest.raises(NoAudit):
        await _analyses(store)._last_findings_report(JOB, _target())


async def test_the_newest_succeeded_source_wins():
    store = _Store()
    await _seed(store, AUDIT, "audit", findings=[_finding(PRINT)])
    await _seed(store, FULL, "full", findings=[_finding(OTHER)], findings_complete=True)
    marker = await _analyses(store)._last_findings_report(JOB, _target())
    assert marker["analysis_id"] == FULL

    later_audit = _Store()
    await _seed(later_audit, FULL, "full", findings=[_finding(OTHER)], findings_complete=True)
    await _seed(later_audit, PARTIAL, "audit", findings=[_finding(PRINT)])
    chosen = await _analyses(later_audit)._last_findings_report(JOB, _target())
    assert chosen["analysis_id"] == PARTIAL


async def test_finding_card_uses_the_same_report():
    store = _Store()
    await _seed(store, AUDIT, "audit", findings=[_finding(PRINT)])
    analyses = _analyses(store)
    analyses._target = _accept_target
    analyses._input = _empty_input
    analyses._trace = _trace
    with pytest.raises(NotFound) as caught:
        await analyses.finding(JOB, MISSING, Actor(), {}, wait_sec=0)
    assert caught.value.detail == PHRASE
    assert caught.value.code == "not_found"
    assert caught.value.status == 404

    await _seed(store, FULL, "full", findings=[_finding(OTHER)], findings_complete=True)
    card = await analyses.finding(JOB, OTHER, Actor(), {}, wait_sec=0)
    assert card["analysis_id"] == FULL
    assert card["finding"]["fingerprint"] == OTHER


async def test_impact_uses_the_same_report():
    store = _Store()
    await _seed(store, FULL, "full", findings=[_finding(PRINT)], findings_complete=True)
    analyses = _analyses(store)
    analyses._input = _cell_input
    analyses._trace = _trace
    view, _warnings = await analyses._impact_of(JOB, _target(), {"cell_id": "S!A1"}, {})
    assert view["findings"] == [PRINT]


async def test_no_report_hint_stays_audit():
    with pytest.raises(NoAudit) as caught:
        await _analyses(_Store())._last_findings_report(JOB, _target())
    assert caught.value.extra["hint"]["body"] == {"type": "audit"}
    assert caught.value.code == "no_audit"
    assert caught.value.status == 404


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"type": "full", "render": "json"}, True),
        ({"rules": []}, False),
        ({"rules": ["hardcoded_formula"]}, False),
        ({"scope": {"sheets": ["PF Model"]}}, False),
        ({"scope": {"sheets": []}}, True),
        ({"target": {"cell_id": "S!A1"}}, True),
    ],
)
def test_findings_complete_follows_rules_and_scope(body, expected):
    assert findings_complete(body) is expected


def test_restoration_skips_a_partial_or_unconfirmed_body():
    marker = _marker(FULL)
    assert restoration_from_operation(_operation({"type": "full", "rules": []}, FULL), marker) is None
    scoped = {"type": "full", "scope": {"sheets": ["PF Model"]}}
    assert restoration_from_operation(_operation(scoped, FULL), marker) is None
    assert restoration_from_operation(_operation(None, FULL), marker) is None
    assert restoration_from_operation(_operation({"type": "full", "render": "json"}, AUDIT), marker) is None
    failed = _operation({"type": "full", "render": "json"}, FULL, status="failed")
    assert restoration_from_operation(failed, marker) is None
    assert restoration_from_operation(_operation({"type": "full", "render": "json"}, FULL), _marker(FULL, status="failed")) is None
    assert restoration_from_operation(_operation("full", FULL), marker) is None


def test_publication_and_restoration_build_the_same_index():
    marker = _marker(FULL)
    body = {"type": "full", "render": "json"}
    patch = restoration_from_operation(_operation(body, FULL), marker)
    assert patch == {"findings_complete": True, "findings_request": {"rules": None, "scope": {}}}
    actor = Actor("alex", "desk")
    published = {**marker, **patch}
    count, rules = _index_counts(published)
    built = _report_index(published, actor, finding_count=count, rules=rules)
    restored = {**marker, **patch}
    again_count, again_rules = _index_counts(restored)
    again = _report_index(restored, actor, finding_count=again_count, rules=again_rules)
    assert again == built
    assert built["finding_count"] == 0
    assert built["findings_complete"] is True


async def test_restoration_overwrites_the_existing_marker_and_index():
    store = _Store()
    marker = _marker(FULL)
    body = {"type": "full", "render": "json"}
    await store.put(keys.result_key(JOB, BUILD, FULL, "result.json"), _dumps(marker))
    await store.put(keys.report_index_key(JOB, FULL), _dumps({"analysis_id": FULL, "finding_count": 0}))
    index = await restore_findings_source(store, JOB, marker, _operation(body, FULL), Actor("alex", "desk"))
    assert index is not None
    assert index["findings_complete"] is True
    assert index["finding_count"] == 0
    saved = json.loads(await store.get(keys.result_key(JOB, BUILD, FULL, "result.json")))
    assert saved["findings_complete"] is True
    assert saved["findings_request"] == {"rules": None, "scope": {}}
    stored = json.loads(await store.get(keys.report_index_key(JOB, FULL)))
    assert stored == index


async def test_full_marker_records_completeness_before_the_first_put():
    store = _Store()
    analyses = _analyses(store)
    target = _target()
    actor = Actor("alex", "desk")
    started = datetime.now(UTC)

    async def _save(analysis_id: str, kind: str, body: dict | None) -> dict:
        envelope = {"status": "succeeded"}
        await analyses._save_tables(
            JOB,
            target,
            analysis_id,
            kind,
            {},
            envelope,
            actor,
            started,
            body=body,
        )
        raw = await store.get(keys.result_key(JOB, BUILD, analysis_id, "result.json"))
        return json.loads(raw)

    complete = await _save(FULL, "full", {"type": "full", "render": "json"})
    assert complete["findings_complete"] is True
    assert complete["findings_request"] == {"rules": None, "scope": {}}
    index = json.loads(await store.get(keys.report_index_key(JOB, FULL)))
    assert index["findings_complete"] is True
    assert index["finding_count"] == 0

    empty_rules = await _save(AUDIT, "full", {"type": "full", "rules": []})
    assert empty_rules["findings_complete"] is False
    assert empty_rules["findings_request"]["rules"] == []
    empty_index = json.loads(await store.get(keys.report_index_key(JOB, AUDIT)))
    assert empty_index["findings_complete"] is False
    assert empty_index["finding_count"] == 0

    empty_scope = await _save(PARTIAL, "full", {"type": "full", "scope": {"sheets": []}})
    assert empty_scope["findings_complete"] is True
    assert empty_scope["findings_request"]["scope"] == {}

    cut = await _save(OLDER, "full", {"type": "full", "scope": {"sheets": ["PF Model"]}})
    assert cut["findings_complete"] is False
    assert cut["findings_request"] == {"rules": None, "scope": {"sheets": ["PF Model"]}}

    ratios = await _save(RATIOS, "ratios", {"type": "ratios", "metrics": ["dscr"]})
    assert "findings_complete" not in ratios


async def test_history_count_follows_the_page():
    counted = _Store()
    await _seed(counted, FULL, "full", findings=[_finding(PRINT), _finding(OTHER)], finding_count=0)
    before = await counted.get(keys.report_index_key(JOB, FULL))
    page = await _analyses(counted).history(JOB, page_size=50)
    assert page["items"][0]["finding_count"] == 2
    assert await counted.get(keys.report_index_key(JOB, FULL)) == before

    empty = _Store()
    await _seed(empty, FULL, "full", findings=[], finding_count=0)
    assert (await _analyses(empty).history(JOB))["items"][0]["finding_count"] == 0

    missing = _Store()
    await _seed(missing, FULL, "full", finding_count=0, result=False)
    assert (await _analyses(missing).history(JOB))["items"][0]["finding_count"] == 0

    kept = _Store()
    await _seed(kept, FULL, "full", finding_count=3, result_bytes=b"not-json")
    assert (await _analyses(kept).history(JOB))["items"][0]["finding_count"] == 3

    ratios = _Store()
    await _seed(ratios, RATIOS, "ratios", findings=[_finding(PRINT)], finding_count=0)
    assert (await _analyses(ratios).history(JOB))["items"][0]["finding_count"] == 0

    paged = _Store()
    await _seed(paged, OLDER, "full", finding_count=0, result_bytes=b"not-json")
    await _seed(paged, PAGE, "full", findings=[_finding(PRINT)], finding_count=0)
    shown = await _analyses(paged).history(JOB, page_size=1)
    assert [item["analysis_id"] for item in shown["items"]] == [PAGE]
    assert shown["items"][0]["finding_count"] == 1
