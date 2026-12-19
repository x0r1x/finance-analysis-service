"""Постановка анализа и ожидание синхронного ответа."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from ulid import ULID

from finance_analysis.application.acceptance import Accepted
from finance_analysis.application.analyses.evidence import (
    check_metrics,
    full_metrics,
    impact_target,
)
from finance_analysis.application.analyses.target import Target, scope
from finance_analysis.application.operations import is_terminal
from finance_analysis.domain.book import Actor, sha256_bytes
from finance_analysis.domain.kernel import (
    InvalidArgument,
    NotAcceptable,
    NotFound,
)

_INTERACTIVE = "fas:interactive"

if TYPE_CHECKING:
    from finance_analysis.application.analyses._contracts import (
        AnalysesSelf as _RunsBase,
    )
else:
    _RunsBase = object


class RunsMixin(_RunsBase):
    """Запуск анализа."""

    async def run(
        self,
        job_id: str,
        body: dict,
        actor: Actor,
        *,
        wait_sec: float,
        queue: str | None = None,
    ):
        from finance_analysis.application.analyses import execution as execution_mod

        if "include" in body and body["include"] is not None:
            raise InvalidArgument("поле include не принимается")
        if "include" in body:
            body = {key: value for key, value in body.items() if key != "include"}
        body = execution_mod.prepare_analysis_body(body)
        kind = body.get("type")
        render = body.get("render")
        if render not in (None, "json", "md"):
            raise NotAcceptable(
                "render: json или md", extra={"formats": ["json", "md"]}
            )
        if kind not in execution_mod.ANALYSIS_TYPES:
            raise InvalidArgument(
                "type должен быть audit",
                extra={"supported": list(execution_mod.ANALYSIS_TYPES)},
            )
        metrics = None
        if kind == "ratios":
            metrics = check_metrics(body.get("metrics"))
        elif kind == "impact":
            impact_target(body.get("target"))
        elif kind == "full":
            if body.get("target"):
                impact_target(body.get("target"))
            metrics = full_metrics(body)
        else:
            execution_mod.select_rules(self.rules, body.get("rules"))
            scope(body)
        target = await self.target(
            job_id,
            actor,
            body.get("build_key"),
            wait_sec=wait_sec,
            require_published=True,
            min_state_seq=body.get("min_state_seq"),
        )
        if isinstance(target, Accepted):
            return target

        async def enqueue():
            analysis_id = str(ULID())
            if kind == "full":
                if not queue:
                    raise InvalidArgument("очередь для type=full не задана")
                return await self.host.begin_analysis_full(
                    job_id,
                    analysis_id,
                    list(metrics or []),
                    body,
                    actor=actor,
                    queue=queue,
                    build_key=target.build,
                    state_seq=target.head.state_seq,
                    derive_key=target.derive_key,
                    analysis_semantic_model=target.analysis_semantic_model,
                )
            wide = kind in ("ratios", "impact") and await self._wider_than_sync(
                job_id, target
            )
            return await self._enqueue_and_maybe_wait(
                job_id,
                body,
                actor,
                target,
                analysis_id,
                kind=kind,
                wait_sec=wait_sec,
                queue=queue,
                wide=wide,
                metrics=metrics,
            )

        if queue is None:
            return await enqueue()
        # A generic request-only flight can replay another analysis pinned
        # before the caller's decision. Resolve and fence first, then share.
        flight = [
            actor.user_id,
            actor.client_id,
            job_id,
            target.build,
            target.head.state_seq,
            target.derive_key,
            target.analysis_semantic_model,
            queue,
            body,
        ]
        digest = sha256_bytes(
            json.dumps(flight, sort_keys=True, separators=(",", ":")).encode()
        )
        return await self.host.support.singleflight(f"analysis:{digest}", enqueue)

    async def _wider_than_sync(self, job_id: str, target: Target) -> bool:
        try:
            periods = await self.books.dataset_rows(job_id, target.head, "dim_period")
        except (NotFound, StopIteration):
            return False
        return len(periods) > self.host.settings.sync_max_periods

    async def _enqueue_and_maybe_wait(
        self,
        job_id: str,
        body: dict,
        actor: Actor,
        target: Target,
        analysis_id: str,
        *,
        kind: str,
        wait_sec: float,
        queue: str | None,
        wide: bool,
        metrics: list[str] | None = None,
    ):
        """Ставит задачу в брокер и только потом ждёт бюджет. До kick ответа нет."""

        from finance_analysis.application.analyses import execution as execution_mod

        accepted = await self.host.begin_analysis_stage(
            kind,
            job_id,
            analysis_id,
            body,
            actor=actor,
            queue=queue or _INTERACTIVE,
            build_key=target.build,
            state_seq=target.head.state_seq,
            derive_key=target.derive_key,
            analysis_semantic_model=target.analysis_semantic_model,
            metrics=metrics,
        )
        if body.get("async") is True or wide:
            return accepted
        budget = max(
            0.1, min(wait_sec, self.host.settings.sync_deadline_ms / 1000) * 0.8
        )
        done = await self.ops.wait_op(accepted.operation["id"], int(budget * 1000))
        if done["status"] == "succeeded":
            return await self.result(job_id, analysis_id)
        if done["status"] == "failed":
            raise execution_mod.error_from_operation(done.get("error") or {})
        return accepted

    async def _cancelled(self, op_id: str) -> bool:
        current = await self.ops.get_op(op_id)
        if is_terminal(current["status"]):
            return True
        if not await self.host.support.cache_get(f"fas:op:{op_id}:cancel"):
            return False
        await self.ops.finish_op(op_id, "cancelled")
        return True
