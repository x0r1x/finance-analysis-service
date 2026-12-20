from __future__ import annotations

from finance_analysis.application.acceptance import (
    Accepted,
)
from finance_analysis.application.service.context import log_stage_skipped
from finance_analysis.domain.book import (
    Actor,
)


async def begin_analysis_full(
    self,
    job_id: str,
    analysis_id: str,
    metrics: list[str],
    body: dict,
    *,
    actor: Actor,
    queue: str,
    build_key: str,
    state_seq: int,
    derive_key: str | None,
    analysis_semantic_model: str | None,
) -> Accepted:
    """Ставит полный анализ книги в очередь Taskiq и возвращает операцию.

    `job_id` — книга. `analysis_id` — заранее выданный идентификатор
    результата. `metrics` — список метрик для блока ratios. `body` —
    тело запроса `type=full` после нормализации. `build_key`,
    `state_seq`, `derive_key` и `analysis_semantic_model` — снимок
    Target на момент постановки; воркер считает по нему, а не по
    текущей голове. `actor` — пользователь и клиент. `queue` — имя
    очереди Taskiq (обычно `fas:interactive`). Метод не считает отчёт
    сам: шаг `analysis.full` исполняет воркер и обновляет метку
    живости `fas:op:{id}:hb`. Возвращает `Accepted`: тело операции
    `analysis`. HTTP-слой отвечает 202. Если очередь не настроена,
    метод поднимает `dependency_unavailable`.
    """

    return await self._submit(
        "analysis",
        queue,
        actor,
        {
            "stage": "analysis.full",
            "stage_args": {
                "job_id": job_id,
                "analysis_id": analysis_id,
                "metrics": list(metrics),
                "body": body,
                "build_key": build_key,
                "state_seq": int(state_seq),
                "derive_key": derive_key,
                "analysis_semantic_model": analysis_semantic_model,
            },
            "job_id": job_id,
            "analysis_id": analysis_id,
            "type": "full",
        },
    )


async def perform_analysis_full(
    self,
    job_id: str,
    analysis_id: str,
    metrics: list,
    body: dict,
    *,
    build_key: str,
    state_seq: int,
    derive_key: str | None,
    analysis_semantic_model: str | None = None,
    op_id: str | None = None,
) -> dict:
    """Считает полный отчёт. Этот метод вызывает воркер, не HTTP-запрос.

    `job_id`, `analysis_id`, `metrics`, `body` и снимок
    (`build_key` / `state_seq` / `derive_key` /
    `analysis_semantic_model`) — те же значения, что принял
    `begin_analysis_full`. Воркер собирает Target из этого снимка и
    не перепривязывает анализ к живой голове книги. Если снимок
    нечитаем, метод поднимает `not_found` / dependency ошибку.
    `op_id` — операция `analysis`. Если операция уже закрыта или
    стоит флаг отмены, метод не пишет результат и возвращает
    `{"skipped": True}`. Успех операции записывает воркер. При
    краше worker mid-flight операция завершается failed/cancelled;
    клиент ставит новый `type=full` (analysis не в `_IDEMPOTENT`).
    """

    if op_id and not await self._glossary_writable(op_id):
        await self._close_cancelled_glossary(op_id)
        log_stage_skipped(job_id, "analysis", op_id)
        return {"skipped": True}
    actor = Actor()
    if op_id:
        info = (await self.ops.get_op(op_id)).get("actor") or {}
        actor = Actor(
            user_id=str(info.get("user_id") or "system"),
            client_id=str(info.get("client_id") or "worker"),
        )
    target = await self.analyses.target_pinned(
        job_id,
        build_key=build_key,
        state_seq=int(state_seq),
        derive_key=derive_key,
        analysis_semantic_model=analysis_semantic_model,
    )
    from finance_analysis.application.analyses import impact_target

    spec = impact_target(body.get("target")) if body.get("target") else None
    return await self.analyses.execute_full(
        job_id,
        target,
        analysis_id,
        list(metrics),
        spec,
        body,
        actor,
        op_id or "",
    )


async def begin_analysis_stage(
    self,
    kind: str,
    job_id: str,
    analysis_id: str,
    body: dict,
    *,
    actor: Actor,
    queue: str,
    build_key: str,
    state_seq: int,
    derive_key: str | None,
    analysis_semantic_model: str | None,
    metrics: list[str] | None = None,
) -> Accepted:
    """Ставит audit, ratios или impact в Taskiq и возвращает операцию.

    Снимок тот же, что у полного отчёта: `job_id`, `analysis_id`,
    `build_key`, `state_seq`, `derive_key`, семантическая модель и
    нормализованное тело. Проверенного актора в снимке нет. Операция
    рождается `running`. Метод не считает отчёт: это делает воркер
    после `kick`. Повтор той же операции держит `analysis_id` и не
    пишет второй результат. `analysis.full` этот метод не ставит.
    """

    stage_args = {
        "job_id": job_id,
        "analysis_id": analysis_id,
        "body": body,
        "build_key": build_key,
        "state_seq": int(state_seq),
        "derive_key": derive_key,
        "analysis_semantic_model": analysis_semantic_model,
    }
    if metrics is not None:
        stage_args["metrics"] = list(metrics)
    return await self._submit(
        "analysis",
        queue,
        actor,
        {
            "stage": f"analysis.{kind}",
            "stage_args": stage_args,
            "job_id": job_id,
            "analysis_id": analysis_id,
            "type": kind,
        },
    )


async def perform_analysis_audit(
    self,
    job_id: str,
    analysis_id: str,
    body: dict,
    *,
    build_key: str,
    state_seq: int,
    derive_key: str | None,
    analysis_semantic_model: str | None = None,
    op_id: str | None = None,
) -> dict:
    return await self._perform_analysis_once(
        "audit",
        job_id,
        analysis_id,
        body,
        build_key=build_key,
        state_seq=state_seq,
        derive_key=derive_key,
        analysis_semantic_model=analysis_semantic_model,
        op_id=op_id,
    )


async def perform_analysis_ratios(
    self,
    job_id: str,
    analysis_id: str,
    body: dict,
    *,
    metrics: list,
    build_key: str,
    state_seq: int,
    derive_key: str | None,
    analysis_semantic_model: str | None = None,
    op_id: str | None = None,
) -> dict:
    return await self._perform_analysis_once(
        "ratios",
        job_id,
        analysis_id,
        body,
        metrics=list(metrics),
        build_key=build_key,
        state_seq=state_seq,
        derive_key=derive_key,
        analysis_semantic_model=analysis_semantic_model,
        op_id=op_id,
    )


async def perform_analysis_impact(
    self,
    job_id: str,
    analysis_id: str,
    body: dict,
    *,
    build_key: str,
    state_seq: int,
    derive_key: str | None,
    analysis_semantic_model: str | None = None,
    op_id: str | None = None,
) -> dict:
    return await self._perform_analysis_once(
        "impact",
        job_id,
        analysis_id,
        body,
        build_key=build_key,
        state_seq=state_seq,
        derive_key=derive_key,
        analysis_semantic_model=analysis_semantic_model,
        op_id=op_id,
    )


async def _perform_analysis_once(
    self,
    kind: str,
    job_id: str,
    analysis_id: str,
    body: dict,
    *,
    build_key: str,
    state_seq: int,
    derive_key: str | None,
    analysis_semantic_model: str | None,
    op_id: str | None,
    metrics: list[str] | None = None,
) -> dict:
    """Считает снимок. Закрытую или отменённую операцию не переписывает.

    Если `result.json` уже есть, дописывает только индекс отчёта.
    Второй объект результата не создаёт.
    """

    if op_id and not await self._glossary_writable(op_id):
        await self._close_cancelled_glossary(op_id)
        log_stage_skipped(job_id, "analysis_snapshot", op_id)
        return {"skipped": True}
    actor = Actor()
    if op_id:
        info = (await self.ops.get_op(op_id)).get("actor") or {}
        actor = Actor(
            user_id=str(info.get("user_id") or "system"),
            client_id=str(info.get("client_id") or "worker"),
        )
    repaired = await self.analyses.repair_published(
        job_id, build_key, analysis_id, actor
    )
    if repaired is not None:
        return repaired
    target = await self.analyses.target_pinned(
        job_id,
        build_key=build_key,
        state_seq=int(state_seq),
        derive_key=derive_key,
        analysis_semantic_model=analysis_semantic_model,
    )
    if kind == "audit":
        from finance_analysis.application.analyses import scope
        from finance_analysis.application.rule_engine import select_rules

        value = await self.analyses.execute(
            job_id,
            target,
            analysis_id,
            select_rules(self.analyses.rules, body.get("rules")),
            scope(body),
            [],
            actor,
            op_id=op_id,
        )
    elif kind == "ratios":
        value = await self.analyses.execute_ratios(
            job_id,
            target,
            analysis_id,
            list(metrics or []),
            body,
            actor,
            op_id=op_id,
        )
    else:
        from finance_analysis.application.analyses import impact_target

        value = await self.analyses.execute_impact(
            job_id,
            target,
            analysis_id,
            impact_target(body.get("target")),
            body,
            actor,
            op_id=op_id,
        )
    if isinstance(value, dict) and value.get("skipped"):
        return {"skipped": True}
    return {
        "analysis_id": analysis_id,
        "resource": f"/v1/books/{job_id}/analyses/{analysis_id}",
    }


perform_analysis_once = _perform_analysis_once
