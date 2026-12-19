"""Сохранение, история, удаление и чтение результата."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from finance_analysis.application import keys
from finance_analysis.application.analyses.citations import finding_row
from finance_analysis.application.analyses.target import (
    Target,
    now,
    same_build_state,
    saved_derive_key,
)
from finance_analysis.application.analyses.target import (
    page as _page,
)
from finance_analysis.domain.book import FAS_VERSION, Head
from finance_analysis.domain.kernel import NotFound
from finance_analysis.domain.kernel import ulid as check_ulid

if TYPE_CHECKING:
    from finance_analysis.application.analyses._contracts import HistoryContract

    _HistoryBase = HistoryContract
else:
    _HistoryBase = object


class HistoryMixin(_HistoryBase):
    async def _save(
        self,
        job_id,
        target: Target,
        analysis_id,
        rules,
        findings,
        envelope,
        actor,
        started,
        op_id: str | None = None,
    ) -> bool:
        if not await self._claim_publish(op_id):
            return False
        head = target.head
        finished = now()
        tables = {
            "findings": [
                finding_row(job_id, target.build, head.state_seq, analysis_id, item)
                for item in findings
            ],
            "run": [
                {
                    "analysis_id": analysis_id,
                    "model_id": job_id,
                    "build_key": target.build,
                    "state_seq": head.state_seq,
                    "analysis_type": "audit",
                    "status": envelope["status"],
                    "glossary_version": head.versions.get("glossary"),
                    "taxonomy_version": head.versions.get("taxonomy"),
                    "calibrator_version": head.versions.get("calibrator"),
                    "rules_version": json.dumps(
                        envelope["versions"]["rules"], sort_keys=True
                    ),
                    "metrics_version": None,
                    "profile_id": head.versions.get("profile"),
                    "profile_version": head.versions.get("profile"),
                    "derive_key": target.derive_key,
                    "semantic_model_version": target.semantic_model
                    or envelope["versions"].get("semantic_model"),
                    "fas_version": FAS_VERSION,
                    "created_at_utc": started,
                    "finished_at_utc": finished,
                }
            ],
        }
        marker = {
            "analysis_id": analysis_id,
            "analysis_type": "audit",
            "status": envelope["status"],
            "build_key": target.build,
            "state_seq": head.state_seq,
            "derive_key": target.derive_key,
            "result": envelope,
        }
        await self._commit_one_set(
            job_id,
            target.build,
            analysis_id,
            tables,
            marker,
            actor,
            started,
            finished,
            op_id,
            finding_count=len(findings),
            rules=sorted(rule.code for rule in rules),
        )
        return True

    async def _reports(self, job_id: str) -> list[dict]:
        found = []
        async for item in self.store.list(keys.report_index_prefix(job_id)):
            if item.key.endswith(".json"):
                found.append(json.loads(await self.store.get(item.key)))
        found.sort(key=lambda item: item.get("analysis_id") or "", reverse=True)
        return found

    async def history(
        self,
        job_id: str,
        *,
        kind: str | None = None,
        status: str | None = None,
        page_size: int = 50,
        page_token: str | None = None,
    ) -> dict:
        head, _token = await self.books.read_head(job_id)
        items = []
        for report in await self._reports(job_id):
            if kind and report.get("analysis_type") != kind:
                continue
            if status and report.get("status") != status:
                continue
            items.append(report)
        page, token = _page(
            items, key="analysis_id", page_size=page_size, page_token=page_token
        )
        return {
            "items": [await self._history_item(job_id, item, head) for item in page],
            "next_page_token": token,
        }

    async def _history_item(self, job_id: str, report: dict, head: Head | None) -> dict:
        """Поля старого индекса восстанавливаются из result.json на текущей странице."""

        same_state = head is not None and same_build_state(
            report, head.build_key, head.state_seq
        )
        derive = saved_derive_key(report)
        needs_count = report.get("analysis_type") in {"audit", "full"} and report.get(
            "finding_count"
        ) in (None, 0)
        item = dict(report)
        if needs_count or (same_state and derive is None):
            try:
                marker = await self._marker(job_id, report)
            except NotFound:
                marker = {}
            derive = derive or saved_derive_key(marker)
            if needs_count:
                data = (marker.get("result") or {}).get("result_data")
                findings = data.get("findings") if isinstance(data, dict) else None
                if isinstance(findings, list):
                    item["finding_count"] = len(findings)
        item["current"] = bool(head and same_state and derive == head.derive_key)
        return item

    async def delete(self, job_id: str, analysis_id: str) -> dict:
        """Удаляет анализ целиком: карточку отчёта и его следы.

        Чужой `analysis_id` — тот же `NotFound`, что у чтения. Следы до проверки
        карточки не трогаются. Авторизация маршрута та же, что у GET.
        """

        check_ulid(analysis_id)
        try:
            report = json.loads(
                await self.store.get(keys.report_index_key(job_id, analysis_id))
            )
        except NotFound:
            raise NotFound("анализ не найден") from None
        pointer = getattr(self.host, "trace_pointer", None)
        removed = 0
        if pointer is not None:
            from finance_analysis.application.trace_tail import delete_analysis_traces

            before = pointer.count(analysis_id)
            await delete_analysis_traces(self.store, pointer, analysis_id)
            removed = before - pointer.count(analysis_id)
        await self.store.delete_prefix(keys.report_index_key(job_id, analysis_id))
        build = report.get("build_key")
        if isinstance(build, str) and build:
            await self.store.delete_prefix(
                f"{keys.book(job_id)}/{build}/results/{analysis_id}/"
            )
        return {"job_id": job_id, "analysis_id": analysis_id, "traces_removed": removed}

    async def result(self, job_id: str, analysis_id: str) -> dict:
        check_ulid(analysis_id)
        try:
            report = json.loads(
                await self.store.get(keys.report_index_key(job_id, analysis_id))
            )
            marker = await self._marker(job_id, report)
        except NotFound:
            raise NotFound("анализ не найден") from None
        head, _token = await self.books.read_head(job_id)
        result = dict(marker["result"])
        derive = saved_derive_key(marker) or saved_derive_key(report)
        result["is_latest"] = bool(
            head
            and same_build_state(marker, head.build_key, head.state_seq)
            and derive == head.derive_key
        )
        return result
