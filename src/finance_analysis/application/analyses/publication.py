"""Запись таблиц, маркер и индекс отчёта."""

from __future__ import annotations

import contextlib
import json
from datetime import datetime
from typing import TYPE_CHECKING

from ulid import ULID

from finance_analysis.application import keys
from finance_analysis.application.analyses.target import (
    Target,
    clock,
    dumps,
    now,
    stamp,
)
from finance_analysis.domain.book import FAS_VERSION, Actor, sha256_bytes
from finance_analysis.domain.kernel import AlreadyExists, NotFound

if TYPE_CHECKING:
    from finance_analysis.application.analyses._contracts import PublicationContract


def index_counts(marker: dict) -> tuple[int, list]:
    if marker.get("analysis_type") == "audit":
        result = marker.get("result") or {}
        findings = (result.get("result_data") or {}).get("findings") or []
        rules = ((result.get("versions") or {}).get("rules")) or []
        return len(findings), sorted(rules)
    return 0, []


def report_index(
    marker: dict, actor: Actor, *, finding_count: int, rules: list
) -> dict:
    index = {
        "analysis_id": marker["analysis_id"],
        "analysis_type": marker["analysis_type"],
        "status": marker["status"],
        "build_key": marker["build_key"],
        "state_seq": marker["state_seq"],
        "derive_key": marker["derive_key"],
        "issued_at": marker["finished_at_utc"],
        "created_at_utc": marker["created_at_utc"],
        "finding_count": finding_count,
        "rules": rules,
        "actor": {"user_id": actor.user_id, "client_id": actor.client_id},
        "revoked": False,
    }
    if "findings_complete" in marker:
        index["findings_complete"] = marker["findings_complete"]
    return index


if TYPE_CHECKING:
    _PublicationBase = PublicationContract
else:
    _PublicationBase = object


class PublicationMixin(_PublicationBase):
    async def _save_tables(
        self,
        job_id,
        target: Target,
        analysis_id,
        kind,
        tables,
        envelope,
        actor,
        started,
        op_id: str | None = None,
        body: dict | None = None,
    ) -> bool:
        if not await self._claim_publish(op_id):
            return False
        head = target.head
        finished = now()
        run_row = {
            "analysis_id": analysis_id,
            "model_id": job_id,
            "build_key": target.build,
            "state_seq": head.state_seq,
            "analysis_type": kind,
            "status": envelope["status"],
            "glossary_version": head.versions.get("glossary"),
            "taxonomy_version": head.versions.get("taxonomy"),
            "calibrator_version": head.versions.get("calibrator"),
            "rules_version": "{}",
            "metrics_version": kind,
            "profile_id": head.versions.get("profile"),
            "profile_version": head.versions.get("profile"),
            "derive_key": target.derive_key,
            "semantic_model_version": target.semantic_model
            or envelope.get("versions", {}).get("semantic_model"),
            "fas_version": FAS_VERSION,
            "created_at_utc": started,
            "finished_at_utc": finished,
        }
        tables = {**tables, "run": [run_row]}
        marker = {
            "analysis_id": analysis_id,
            "analysis_type": kind,
            "status": envelope["status"],
            "build_key": target.build,
            "state_seq": head.state_seq,
            "derive_key": target.derive_key,
            "result": envelope,
        }
        if (
            kind == "full"
            and envelope.get("status") == "succeeded"
            and body is not None
        ):
            complete, request = self._recorded_findings(body)
            marker["findings_complete"] = complete
            marker["findings_request"] = request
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
            finding_count=0,
            rules=[],
        )
        return True

    async def _seal_before_publish(self, op_id: str | None) -> bool:
        """Расчёт уже есть. Отмена до первой записи следа ничего не публикует."""

        if op_id and await self._cancelled(op_id):
            return False
        return await self._claim_publish(op_id)

    async def _claim_publish(self, op_id: str | None) -> bool:
        """Забирает право публиковать. Проигравшая отмене запись ничего не кладёт."""

        if not op_id:
            return True
        from finance_analysis.application.operations import claim_outcome

        if await claim_outcome(self.host.store, op_id, "commit") == "commit":
            return True
        await self.ops.finish_op(op_id, "cancelled")
        return False

    async def _commit_one_set(
        self,
        job_id: str,
        build: str,
        analysis_id: str,
        tables: dict,
        marker: dict,
        actor: Actor,
        started: datetime,
        finished: datetime,
        op_id: str | None,
        *,
        finding_count: int,
        rules: list,
    ) -> None:
        """Один прогон пишет весь набор. Повтор публикует уже зафиксированную попытку.

        Черновик лежит под операцией и в выдачу не входит. Имя попытки занимает
        `stage.json` один раз: после этого публичные файлы копируются только из неё.
        """

        attempt = str(ULID()) if op_id else None
        files: dict = {}
        created_at = stamp(started)
        finished_at = stamp(finished)
        for dataset, rows in tables.items():
            payload, _count = await self.host.parquet.write(
                dataset, rows, build_key=build
            )
            name = f"{dataset}.parquet"
            if attempt:
                await self.store.put_if_absent(
                    keys.operation_stage_key(op_id or "", attempt, name), payload
                )
                stored = payload
            else:
                stored = await self._keep_first(
                    keys.result_key(job_id, build, analysis_id, name), payload
                )
            read_back = await self.host.parquet.read(stored)
            files[keys.result_rel(analysis_id, name)] = {
                "sha256": sha256_bytes(stored),
                "rows": len(read_back),
                "bytes": len(stored),
                "schema": await self.host.parquet.schema_tag(dataset),
            }
            if dataset == "run" and read_back:
                created_at = clock(read_back[0].get("created_at_utc"), started)
                finished_at = clock(read_back[0].get("finished_at_utc"), finished)
        marker = {
            **marker,
            "created_at_utc": created_at,
            "finished_at_utc": finished_at,
            "files": files,
        }
        if not attempt:
            await self._commit_result(
                job_id,
                analysis_id,
                marker,
                actor,
                finding_count=finding_count,
                rules=rules,
            )
            return
        assert op_id is not None
        await self.store.put_if_absent(
            keys.operation_stage_key(op_id, attempt, "result.json"), dumps(marker)
        )
        with contextlib.suppress(AlreadyExists):
            await self.store.put_if_absent(
                keys.operation_stage_ready_key(op_id), dumps({"attempt": attempt})
            )
        await self._publish_ready(op_id, job_id, analysis_id, actor)

    async def _publish_ready(
        self, op_id: str | None, job_id: str, analysis_id: str, actor: Actor
    ) -> dict | None:
        """Копирует уже зафиксированный набор. Новый расчёт его не подменяет."""

        store = getattr(self.host, "store", None)
        if (
            store is None
            or not op_id
            or await store.stat(keys.operation_stage_ready_key(op_id)) is None
        ):
            return None
        ready = json.loads(await store.get(keys.operation_stage_ready_key(op_id)))
        winner = str(ready["attempt"])
        marker = json.loads(
            await self.store.get(keys.operation_stage_key(op_id, winner, "result.json"))
        )
        build = marker["build_key"]
        for rel in marker["files"]:
            name = rel.rsplit("/", 1)[-1]
            staged = await self.store.get(keys.operation_stage_key(op_id, winner, name))
            await self._keep_first(
                keys.result_key(job_id, build, analysis_id, name), staged
            )
        finding_count, rules = index_counts(marker)
        await self._commit_result(
            job_id, analysis_id, marker, actor, finding_count=finding_count, rules=rules
        )
        return marker

    async def _keep_first(self, key: str, payload: bytes) -> bytes:
        try:
            await self.store.put_if_absent(key, payload)
        except AlreadyExists:
            return await self.store.get(key)
        return payload

    async def _commit_result(
        self,
        job_id: str,
        analysis_id: str,
        marker: dict,
        actor: Actor,
        *,
        finding_count: int,
        rules: list,
    ) -> None:
        """Пишет объект результата, затем индекс. Повтор не создаёт второй объект."""

        key = keys.result_key(job_id, marker["build_key"], analysis_id, "result.json")
        try:
            await self.store.put_if_absent(key, dumps(marker))
        except AlreadyExists:
            marker = json.loads(await self.store.get(key))
            finding_count, rules = index_counts(marker)
        await self._put_report_index(
            job_id, analysis_id, marker, actor, finding_count=finding_count, rules=rules
        )

    async def _put_report_index(
        self,
        job_id: str,
        analysis_id: str,
        marker: dict,
        actor: Actor,
        *,
        finding_count: int,
        rules: list,
    ) -> None:
        index = report_index(marker, actor, finding_count=finding_count, rules=rules)
        with contextlib.suppress(AlreadyExists):
            await self.store.put_if_absent(
                keys.report_index_key(job_id, analysis_id), dumps(index)
            )

    async def repair_published(
        self, job_id: str, build: str, analysis_id: str, actor: Actor
    ) -> dict | None:
        """Если объект результата уже есть, дописывает индекс и новый объект не пишет."""

        try:
            marker = json.loads(
                await self.store.get(
                    keys.result_key(job_id, build, analysis_id, "result.json")
                )
            )
        except NotFound:
            return None
        finding_count, rules = index_counts(marker)
        await self._put_report_index(
            job_id, analysis_id, marker, actor, finding_count=finding_count, rules=rules
        )
        return {
            "analysis_id": analysis_id,
            "resource": f"/v1/books/{job_id}/analyses/{analysis_id}",
        }

    async def _marker(self, job_id: str, report: dict) -> dict:
        key = keys.result_key(
            job_id, report["build_key"], report["analysis_id"], "result.json"
        )
        return json.loads(await self.store.get(key))

    async def _publish_ruled(
        self,
        analysis_id: str,
        ruled,
        *,
        actor: Actor | None,
        state_seq: int | None,
        bindings,
    ) -> list:
        """След правила пишется, только если правило само посчитало. План уликой не становится.

        Доказательства одного источника пишутся одним вызовом, чтобы индекс в
        `execution_id` рос внутри правила, а не обнулялся на каждом доказательстве.
        """

        grouped: dict[str, list] = {}
        order: list[str] = []
        for evidence, source in zip(
            ruled.calculation_evidence, ruled.sources, strict=True
        ):
            if source not in grouped:
                order.append(source)
                grouped[source] = []
            grouped[source].append(evidence)
        records: list = []
        for source in order:
            records.extend(
                await self._publish_traces(
                    analysis_id,
                    grouped[source],
                    execution_source=source,
                    actor=actor,
                    state_seq=state_seq,
                    bindings=bindings,
                )
            )
        return records
