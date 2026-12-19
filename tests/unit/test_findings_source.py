"""Источник находок: полный `full`, карточка, impact, история и восстановление."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from finance_analysis.application import keys
from finance_analysis.application.analyses import (
    Analyses,
    Target,
    restore_findings_source,
)
from finance_analysis.application.analyses.findings import (
    findings_complete,
    restoration_from_operation,
)
from finance_analysis.application.analyses.publication import index_counts, report_index
from finance_analysis.domain.book import Actor, Head
from finance_analysis.domain.findings import AuditInput
from finance_analysis.domain.kernel import AlreadyExists, NoAudit, NotFound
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
    async def write(
        self, dataset: str, rows: list, *, build_key: str
    ) -> tuple[bytes, int]:
        return b"p", len(rows)

    async def read(self, payload: bytes) -> list:
        return []

    async def schema_tag(self, dataset: str) -> str:
        return "schema"


class _Service:
    def __init__(self, store: _Store) -> None:
        self.store = store
        self.parquet = _Parquet()

    async def read_head(self, job_id: str):
        return None, None


def _target() -> Target:
    head = Head(build_key=BUILD, state_seq=STATE, derive_key=DERIVE, versions={})
    return Target(head=head, build=BUILD, manifest={}, fresh=False)


def _analyses(store: _Store) -> Analyses:
    service = _Service(store)
    return Analyses(service, service)


def _finding(print_: str, cell: str = "S!A1", *, code: str = "not_in_registry") -> dict:
    return {
        "fingerprint": print_,
        "code": code,
        "severity": "high",
        "finding_kind": "error",
        "locations": [
            {"cell_id": cell, "row_key": None, "axis_id": None, "period_id": None}
        ],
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
        await store.put(
            keys.result_key(JOB, BUILD, analysis_id, "result.json"), result_bytes
        )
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
    await store.put(
        keys.result_key(JOB, BUILD, analysis_id, "result.json"), _dumps(marker)
    )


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


def _operation(
    body: object,
    analysis_id: str,
    *,
    status: str = "succeeded",
    job: str = JOB,
    build: str = BUILD,
    state: int = STATE,
) -> dict:
    stage: dict = {
        "analysis_id": analysis_id,
        "job_id": job,
        "build_key": build,
        "state_seq": state,
    }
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
    await _seed(
        store, PARTIAL, "full", findings=[_finding(OTHER)], findings_complete=False
    )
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
    await _seed(
        later_audit, FULL, "full", findings=[_finding(OTHER)], findings_complete=True
    )
    await _seed(later_audit, PARTIAL, "audit", findings=[_finding(PRINT)])
    chosen = await _analyses(later_audit)._last_findings_report(JOB, _target())
    assert chosen["analysis_id"] == PARTIAL


async def test_finding_card_uses_the_same_report():
    store = _Store()
    await _seed(store, AUDIT, "audit", findings=[_finding(PRINT)])
    analyses = _analyses(store)
    analyses.target = _accept_target
    analyses.input = _empty_input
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
    analyses.input = _cell_input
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
    assert (
        restoration_from_operation(
            _operation({"type": "full", "rules": []}, FULL), marker
        )
        is None
    )
    scoped = {"type": "full", "scope": {"sheets": ["PF Model"]}}
    assert restoration_from_operation(_operation(scoped, FULL), marker) is None
    assert restoration_from_operation(_operation(None, FULL), marker) is None
    assert (
        restoration_from_operation(
            _operation({"type": "full", "render": "json"}, AUDIT), marker
        )
        is None
    )
    failed = _operation({"type": "full", "render": "json"}, FULL, status="failed")
    assert restoration_from_operation(failed, marker) is None
    assert (
        restoration_from_operation(
            _operation({"type": "full", "render": "json"}, FULL),
            _marker(FULL, status="failed"),
        )
        is None
    )
    assert restoration_from_operation(_operation("full", FULL), marker) is None


def test_publication_and_restoration_build_the_same_index():
    marker = _marker(FULL)
    body = {"type": "full", "render": "json"}
    patch = restoration_from_operation(_operation(body, FULL), marker)
    assert patch == {
        "findings_complete": True,
        "findings_request": {"rules": None, "scope": {}},
    }
    actor = Actor("alex", "desk")
    published = {**marker, **patch}
    count, rules = index_counts(published)
    built = report_index(published, actor, finding_count=count, rules=rules)
    restored = {**marker, **patch}
    again_count, again_rules = index_counts(restored)
    again = report_index(restored, actor, finding_count=again_count, rules=again_rules)
    assert again == built
    assert built["finding_count"] == 0
    assert built["findings_complete"] is True


def _stored_index() -> dict:
    return {
        "analysis_id": FULL,
        "analysis_type": "full",
        "status": "succeeded",
        "build_key": BUILD,
        "state_seq": STATE,
        "derive_key": DERIVE,
        "issued_at": "2020-01-01T00:00:00Z",
        "created_at_utc": "2020-01-01T00:00:00Z",
        "finding_count": 0,
        "rules": ["kept"],
        "actor": {"user_id": "alex", "client_id": "desk"},
        "revoked": True,
    }


async def test_restore_keeps_index_metadata_and_only_adds_the_flag():
    store = _Store()
    marker = {**_marker(FULL), "note": "keep"}
    body = {"type": "full", "render": "json"}
    await store.put(keys.result_key(JOB, BUILD, FULL, "result.json"), _dumps(marker))
    await store.put(keys.report_index_key(JOB, FULL), _dumps(_stored_index()))
    operation = _operation(body, FULL)
    index = await restore_findings_source(store, JOB, FULL, operation)
    assert index["findings_complete"] is True
    assert index["actor"] == {"user_id": "alex", "client_id": "desk"}
    assert index["revoked"] is True
    assert index["issued_at"] == "2020-01-01T00:00:00Z"
    assert index["created_at_utc"] == "2020-01-01T00:00:00Z"
    assert index["finding_count"] == 0
    assert index["rules"] == ["kept"]
    saved = json.loads(
        await store.get(keys.result_key(JOB, BUILD, FULL, "result.json"))
    )
    assert saved["note"] == "keep"
    assert saved["created_at_utc"] == marker["created_at_utc"]
    assert saved["findings_complete"] is True
    assert saved["findings_request"] == {"rules": None, "scope": {}}
    assert json.loads(await store.get(keys.report_index_key(JOB, FULL))) == index
    marker_bytes = await store.get(keys.result_key(JOB, BUILD, FULL, "result.json"))
    index_bytes = await store.get(keys.report_index_key(JOB, FULL))
    again = await restore_findings_source(store, JOB, FULL, operation)
    assert again == index
    assert (
        await store.get(keys.result_key(JOB, BUILD, FULL, "result.json"))
        == marker_bytes
    )
    assert await store.get(keys.report_index_key(JOB, FULL)) == index_bytes


def test_restoration_refuses_a_different_build_or_state():
    marker = _marker(FULL)
    body = {"type": "full", "render": "json"}
    assert (
        restoration_from_operation(_operation(body, FULL, build="c" * 16), marker)
        is None
    )
    assert (
        restoration_from_operation(_operation(body, FULL, state=STATE + 1), marker)
        is None
    )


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

    empty_scope = await _save(
        PARTIAL, "full", {"type": "full", "scope": {"sheets": []}}
    )
    assert empty_scope["findings_complete"] is True
    assert empty_scope["findings_request"]["scope"] == {}

    cut = await _save(
        OLDER, "full", {"type": "full", "scope": {"sheets": ["PF Model"]}}
    )
    assert cut["findings_complete"] is False
    assert cut["findings_request"] == {"rules": None, "scope": {"sheets": ["PF Model"]}}

    ratios = await _save(RATIOS, "ratios", {"type": "ratios", "metrics": ["dscr"]})
    assert "findings_complete" not in ratios


async def test_history_count_follows_the_page():
    counted = _Store()
    await _seed(
        counted,
        FULL,
        "full",
        findings=[_finding(PRINT), _finding(OTHER)],
        finding_count=0,
    )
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


async def test_findings_lists_the_selected_full():
    store = _Store()
    first = "11" * 20
    second = "22" * 20
    await _seed(
        store,
        FULL,
        "full",
        findings=[
            _finding(first, code="hardcoded_formula"),
            _finding(second, code="hardcoded_formula"),
            _finding(OTHER, code="literal_in_formula"),
        ],
        findings_complete=True,
    )
    analyses = _analyses(store)
    analyses.target = _accept_target
    page = await analyses.findings(
        JOB, Actor(), {"rule": "hardcoded_formula", "page_size": 1}, wait_sec=0
    )
    assert page["analysis_id"] == FULL
    assert page["build_key"] == BUILD
    assert page["state_seq"] == STATE
    assert [item["fingerprint"] for item in page["items"]] == [first]
    assert page["next_page_token"] == first


async def test_restore_refuses_another_book_and_a_missing_index():
    body = {"type": "full", "render": "json"}
    marker = {**_marker(FULL), "note": "keep"}
    present = _Store()
    await present.put(keys.result_key(JOB, BUILD, FULL, "result.json"), _dumps(marker))
    await present.put(keys.report_index_key(JOB, FULL), _dumps(_stored_index()))
    before = await present.get(keys.report_index_key(JOB, FULL))
    other = _operation(body, FULL, job=job_id("packt"))
    assert await restore_findings_source(present, JOB, FULL, other) is None
    assert await present.get(keys.report_index_key(JOB, FULL)) == before

    missing = _Store()
    await missing.put(keys.result_key(JOB, BUILD, FULL, "result.json"), _dumps(marker))
    assert (
        await restore_findings_source(missing, JOB, FULL, _operation(body, FULL))
        is None
    )
    assert keys.report_index_key(JOB, FULL) not in missing.objects
    left = json.loads(
        await missing.get(keys.result_key(JOB, BUILD, FULL, "result.json"))
    )
    assert "findings_complete" not in left


async def test_full_impact_uses_findings_from_the_same_execution():
    import anyio

    store = _Store()
    service = _Service(store)
    service._cpu = anyio.CapacityLimiter(1)
    service.model_types = SimpleNamespace(
        version="none", metric_expressions={}, interest_order={}, row_fallbacks={}
    )
    analyses = Analyses(service, service)
    row = {"row_key": "S|1", "binding_key": "bind-1"}
    facts = [
        {
            "cell_id": "S!A1",
            "row_key": "S|1",
            "axis_id": "ax",
            "period_id": "Y1",
            "value_status": "cached",
            "value_raw": "1",
        },
        {
            "cell_id": "S!B1",
            "row_key": "S|1",
            "axis_id": "ax",
            "period_id": "Y2",
            "value_status": "cached",
            "value_raw": "2",
        },
    ]
    links = [
        {"cell": "S!B1", "formula": "=A1", "formula_class": "input", "row_key": "S|1"}
    ]
    data = AuditInput(rows=[row], facts=facts, links=links)

    async def _input(*_args, **_kwargs):
        return data

    async def _trace(*_args, **_kwargs):
        return {
            "items": [{"cell_id": "S!A1"}],
            "direction": "precedents",
            "depth": 1,
            "source": "builder",
            "truncated": False,
        }

    async def _metrics(*_args, **_kwargs):
        return {
            "evidences": [],
            "applicability": {},
            "needs_input": [],
            "warnings": [],
            "plans": {},
            "bindings": [],
            "branch_traces": [],
            "rows": [],
            "facts": [],
            "periods": [],
            "absent": [],
            "model_type": None,
            "book_rows": [],
        }

    async def _quiet(*_args, **_kwargs):
        return None

    analyses.input = _input
    analyses._trace = _trace
    analyses.compute_metrics = _metrics
    analyses._annotate = _quiet
    body = {
        "type": "full",
        "rules": ["hardcoded_formula"],
        "target": {"cell_id": "S!A1"},
    }
    await analyses.execute_full(
        JOB, _target(), FULL, ["dscr"], {"cell_id": "S!A1"}, body, Actor(), ""
    )
    saved = json.loads(
        await store.get(keys.result_key(JOB, BUILD, FULL, "result.json"))
    )
    found = saved["result"]["result_data"]["findings"]
    assert found
    assert found[0]["code"] == "hardcoded_formula"
    assert (
        found[0]["fingerprint"] in saved["result"]["result_data"]["impact"]["findings"]
    )


def test_restore_findings_command_is_explicit(monkeypatch):
    from finance_analysis.cli import main

    opened: dict = {}

    monkeypatch.setattr("finance_analysis.cli.Settings", lambda: object())
    monkeypatch.setattr(
        "finance_analysis.cli.build_storage",
        lambda _settings: opened.setdefault("store", object()),
    )

    async def _read(store, op_id):
        opened["op"] = op_id
        return {"status": "succeeded"}

    async def _restore(store, job_id, analysis_id, operation):
        opened["call"] = (job_id, analysis_id, operation)
        return {"findings_complete": True}

    monkeypatch.setattr("finance_analysis.application.operations.read_op", _read)
    monkeypatch.setattr(
        "finance_analysis.application.analyses.restore_findings_source", _restore
    )
    main(["ops", "restore-findings", JOB, FULL, "00000000000000000000000010"])
    assert opened["op"] == "00000000000000000000000010"
    assert opened["call"][0] == JOB
    assert opened["call"][1] == FULL
