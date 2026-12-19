"""Находки и восстановление источника."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from finance_analysis.application import keys
from finance_analysis.application.acceptance import Accepted
from finance_analysis.application.analyses.citations import finding_citations
from finance_analysis.application.analyses.evidence import trace_depth
from finance_analysis.application.analyses.target import (
    SCOPE_LISTS,
    SCOPE_TEXT,
    Target,
    codes,
    dumps,
    page_size,
    prepare_analysis_body,
    same_build_state,
    saved_derive_key,
    scope,
)
from finance_analysis.application.analyses.target import (
    page as _page,
)
from finance_analysis.application.explain import template_text
from finance_analysis.domain.book import Actor
from finance_analysis.domain.findings import Location
from finance_analysis.domain.kernel import InvalidArgument, NoAudit, NotFound
from finance_analysis.domain.kernel import fingerprint as check_fingerprint

if TYPE_CHECKING:
    from finance_analysis.application.analyses._contracts import FindingsContract


def findings_complete(body: dict) -> bool:
    """Полный `full`: после нормализации нет `rules` и scope ничего не режет.

    `target` и набор `metrics` полноту находок не снимают. `rules: []` остаётся
    списком и полным прогоном не считается.
    """

    prepared = prepare_analysis_body(body)
    return prepared.get("rules") is None and scope(prepared) == {}


def findings_request(body: dict) -> dict:
    """Снимок запроса: `rules: null` — ключа не было, scope ещё списки, не множества."""

    prepared = prepare_analysis_body(body)
    return {"rules": prepared.get("rules"), "scope": _requested_scope(prepared)}


def _requested_scope(body: dict) -> dict:
    """Scope после нормализации, но списки остаются списками.

    Пустой список и пустая строка находки не режут, поэтому в снимке их нет.
    Нет ключа и пустой объект — оба `{}`.
    """

    raw = body.get("scope") or {}
    if not isinstance(raw, dict):
        return {}
    scope: dict = {}
    for key in SCOPE_LISTS:
        value = raw.get(key)
        if isinstance(value, list) and value:
            scope[key] = list(value)
    for key in SCOPE_TEXT:
        value = raw.get(key)
        if isinstance(value, str) and value:
            scope[key] = value
    return scope


def restoration_from_operation(operation: dict, marker: dict) -> dict | None:
    """Поля полного `full`, если операция подтверждает тело без режущих правил и scope.

    Нет тела, чужой анализ или частичный запрос — `None`, не объект с `false`:
    его нельзя отличить от прогона, который ещё не оценивали.
    """

    if operation.get("status") != "succeeded" or marker.get("status") != "succeeded":
        return None
    if marker.get("analysis_type") != "full":
        return None
    payload = operation.get("payload")
    stage = payload.get("stage_args") if isinstance(payload, dict) else None
    if not isinstance(stage, dict) or "body" not in stage:
        return None
    body = stage.get("body")
    if not isinstance(body, dict) or stage.get("analysis_id") != marker.get(
        "analysis_id"
    ):
        return None
    if stage.get("build_key") != marker.get("build_key") or stage.get(
        "state_seq"
    ) != marker.get("state_seq"):
        return None
    if not isinstance(stage.get("job_id"), str) or not stage["job_id"]:
        return None
    if not findings_complete(body):
        return None
    return {"findings_complete": True, "findings_request": findings_request(body)}


async def restore_findings_source(
    store, job_id: str, analysis_id: str, operation: dict
) -> dict | None:
    """Дописывает признак в уже лежащие маркер и индекс. Сам из запроса не вызывается.

    Читает оба объекта. Чужой `job_id`, сборка или `state_seq` ничего не меняют.
    В индексе меняется только `findings_complete`: actor, даты, `revoked` и счёт
    остаются. Повтор пишет те же байты.
    """

    index_key = keys.report_index_key(job_id, analysis_id)
    try:
        index = json.loads(await store.get(index_key))
    except NotFound:
        return None
    if not isinstance(index, dict) or index.get("analysis_id") != analysis_id:
        return None
    build = index.get("build_key")
    if not isinstance(build, str):
        return None
    payload = operation.get("payload") if isinstance(operation, dict) else None
    stage = payload.get("stage_args") if isinstance(payload, dict) else None
    if not isinstance(stage, dict) or stage.get("job_id") != job_id:
        return None
    marker_key = keys.result_key(job_id, build, analysis_id, "result.json")
    try:
        marker = json.loads(await store.get(marker_key))
    except NotFound:
        return None
    if not isinstance(marker, dict) or marker.get("analysis_id") != analysis_id:
        return None
    if marker.get("build_key") != build or marker.get("state_seq") != index.get(
        "state_seq"
    ):
        return None
    patch = restoration_from_operation(operation, marker)
    if patch is None:
        return None
    updated_marker = {**marker, **patch}
    updated_index = {**index, "findings_complete": patch["findings_complete"]}
    await store.put(marker_key, dumps(updated_marker))
    await store.put(index_key, dumps(updated_index))
    return updated_index


def _is_findings_source(report: dict) -> bool:
    """Succeeded audit, либо succeeded full с `findings_complete`. Индекс уже новее сверху."""

    if report.get("status") != "succeeded":
        return False
    if report.get("analysis_type") == "audit":
        return True
    return (
        report.get("analysis_type") == "full"
        and report.get("findings_complete") is True
    )


if TYPE_CHECKING:
    _FindingsBase = FindingsContract
else:
    _FindingsBase = object


class FindingsMixin(_FindingsBase):
    async def _last_findings_report(self, job_id: str, target: Target) -> dict:
        for report in await self._reports(job_id):
            if not _is_findings_source(report) or not same_build_state(
                report, target.build, target.head.state_seq
            ):
                continue
            indexed = saved_derive_key(report)
            if indexed is not None and indexed != target.derive_key:
                continue
            marker = await self._marker(job_id, report)
            derive = saved_derive_key(marker) or indexed
            if derive == target.derive_key:
                return {**marker, "derive_key": derive}
        raise NoAudit(
            "на этой сборке и состоянии аудита ещё не было",
            extra={
                "build_key": target.build,
                "state_seq": target.head.state_seq,
                "hint": {
                    "method": "POST",
                    "path": f"/v1/books/{job_id}/analyses",
                    "body": {"type": "audit"},
                },
            },
        )

    async def findings(
        self, job_id: str, actor: Actor, query: dict, *, wait_sec: float
    ):
        target = await self.target(
            job_id, actor, query.get("build_key"), wait_sec=wait_sec
        )
        if isinstance(target, Accepted):
            return target
        marker = await self._last_findings_report(job_id, target)
        items = list(marker["result"]["result_data"]["findings"])
        rules = codes(query.get("rule"))
        severities = codes(query.get("severity"))
        kinds = codes(query.get("finding_kind") or query.get("kind"))
        if rules is not None:
            items = [item for item in items if item["code"] in rules]
        if severities is not None:
            items = [item for item in items if item["severity"] in severities]
        if kinds is not None:
            items = [item for item in items if item.get("finding_kind") in kinds]
        if query.get("concept"):
            bound = await self._bound_keys(
                job_id, target, marker.get("derive_key"), {str(query["concept"])}
            )
            items = [item for item in items if item.get("binding_key") in bound]
        page, token = _page(
            items,
            key="fingerprint",
            page_size=page_size(query.get("page_size")),
            page_token=query.get("page_token"),
        )
        return {
            "items": page,
            "next_page_token": token,
            "analysis_id": marker["analysis_id"],
            "build_key": target.build,
            "state_seq": target.head.state_seq,
            "is_latest": target.is_latest,
            "warnings": [{"code": "freshness_unknown", "params": {}}]
            if target.fresh
            else [],
        }

    async def finding(
        self, job_id: str, print_: str, actor: Actor, query: dict, *, wait_sec: float
    ):
        check_fingerprint(print_)
        target = await self.target(
            job_id, actor, query.get("build_key"), wait_sec=wait_sec
        )
        if isinstance(target, Accepted):
            return target
        marker = await self._last_findings_report(job_id, target)
        found = next(
            (
                item
                for item in marker["result"]["result_data"]["findings"]
                if item["fingerprint"] == print_
            ),
            None,
        )
        if found is None:
            raise NotFound("находка не найдена в последнем отчёте с находками")
        data = await self.input(job_id, target, frozenset({"links"}))
        rule = self.rules.get(found["code"])
        locations = [Location(**item) for item in found["locations"]]
        direction = query.get("direction") or "precedents"
        if direction not in {"precedents", "dependents"}:
            raise InvalidArgument("direction: precedents или dependents")
        depth = trace_depth(query.get("depth"), found)
        trace = await self._trace(
            job_id, target, data, locations, direction=direction, depth=depth
        )
        return {
            "finding": found,
            "analysis_id": marker["analysis_id"],
            "build_key": target.build,
            "state_seq": target.head.state_seq,
            "is_latest": target.is_latest,
            "rule": rule.describe() if rule else None,
            "explanation": {
                "title": rule.title if rule else found["code"],
                "basis": found.get("basis") or [],
                "params": found.get("params") or {},
                "text": found.get("explanation")
                if isinstance(found.get("explanation"), str)
                else template_text(
                    found["code"], found.get("params"), rule.title if rule else None
                ),
            },
            "citations": finding_citations(data, locations, found.get("params") or {}),
            "trace": trace,
        }

    def _recorded_findings(self, body: dict) -> tuple[bool, dict]:
        return findings_complete(body), findings_request(body)
