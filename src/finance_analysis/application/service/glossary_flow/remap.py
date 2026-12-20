from __future__ import annotations

import asyncio

from finance_analysis.application.operations import (
    append_event,
)
from finance_analysis.application.service.context import log_stage_skipped
from finance_analysis.domain.book import (
    Actor,
)
from finance_analysis.domain.periods import (
    glossary_for_job,
    package_of,
)


async def catch_glossary(self, version: str) -> bool:
    if not version or version == self.glossary_seen:
        return False
    await self.remap_glossary()
    self.glossary_seen = version
    return True


async def remap_glossary(
    self, *, limit: int | None = None, cursor: str | None = None
) -> dict:
    """Без limit проходит все книги. С limit отдаёт хвост в remaining, курсор — последняя изменённая."""

    state = await self.glossary.ensure()
    package_of(await self.glossary.document(state["active"]))
    jobs = await self.glossary.jobs()
    if cursor:
        jobs = [job for job in jobs if job > cursor]
    changed: list[object] = []
    remaining = []
    for job_id in jobs:
        if limit is not None and len(changed) >= limit:
            remaining.append(job_id)
            continue
        target = glossary_for_job(state, job_id)
        async with self.support.lock(
            f"book:{job_id}", self.settings.lock_ttl_ms
        ) as held:
            head, token = await self.books.read_head(job_id)
            if head is None or head.versions.get("glossary") == target:
                continue
            pinned = {
                **head.as_dict(),
                "versions": {**head.versions, "glossary": target},
            }
            await self._publish_head(job_id, pinned, token, held.fence)
            head, token = await self.books.read_head(job_id)
            if head is None:
                continue
            await self._fold_derived(job_id, head, token, held.fence)
        changed.append(job_id)
    self.glossary_seen = state["active"]
    return {
        "jobs": changed,
        "remaining": remaining,
        "glossary": state["active"],
        "cursor": changed[-1] if changed else cursor,
    }


async def begin_remap(self) -> dict:
    """Запускает пересчёт книг на новый глоссарий и возвращает первую пачку.

    Если пересчёт уже выполняется, метод возвращает эту операцию и новую
    не создаёт. Иначе создаёт операцию `glossary.remap`. В полезной
    нагрузке лежит шаг `glossary.remap` и очередь `fas:glossary`, чтобы
    проверка зависших операций смогла продолжить работу, а не засчитать
    пустой повтор успехом. Первая пачка не длиннее `REMAP_BATCH_BOOKS`.
    Если книги ещё остались, метод записывает курсор в нагрузку и
    продолжает в фоне. Успех пишется только когда хвоста больше нет.
    Пока идёт пачка, обновляется метка живости `fas:op:{id}:hb`.
    """

    running = await self.ops.list_ops(
        kind="glossary.remap", job_id=None, status="running"
    )
    if running:
        return {"operation": running[0], "jobs": [], "remaining": None, "busy": True}
    op = await self.ops.create_op(
        "glossary.remap",
        None,
        Actor(user_id="system"),
        {"stage": "glossary.remap", "stage_args": {}, "queue": "fas:glossary"},
    )
    stop = asyncio.Event()
    beater = asyncio.create_task(self.ops.beat(op["id"], stop))
    handed = False
    try:
        try:
            batch = await self.remap_glossary(limit=self.settings.remap_batch_books)
        except Exception as exc:
            await self.ops.finish_op(op["id"], "failed", error={"detail": str(exc)})
            raise
        if not batch["remaining"]:
            await self.ops.finish_op(
                op["id"],
                "succeeded",
                result={"jobs": batch["jobs"], "glossary": batch["glossary"]},
            )
            return {**batch, "operation": op["id"], "busy": False}
        await self._note_remap_cursor(
            op["id"], batch["cursor"], len(batch["remaining"])
        )
        self.spawn(self._remap_rest(op["id"]))
        handed = True
        return {**batch, "operation": op["id"], "busy": False}
    finally:
        stop.set()
        beater.cancel()
        await asyncio.gather(beater, return_exceptions=True)
        if not handed:
            await self.support.cache_delete(f"fas:op:{op['id']}:hb")


async def _note_remap_cursor(
    self, op_id: str, cursor: str | None, remaining: int
) -> None:
    """Записывает курсор пересчёта в результат и в полезную нагрузку.

    `op_id` — операция `glossary.remap`. `cursor` — последняя уже
    обработанная книга. `remaining` — сколько книг ещё не брали в эту
    пачку. Проверка зависших операций читает нагрузку и с этого курсора
    продолжает шаг, а не начинает пустой успех.
    """

    await append_event(
        self.store,
        op_id,
        {
            "result": {"cursor": cursor, "remaining": remaining},
            "payload": {
                "stage": "glossary.remap",
                "stage_args": {"cursor": cursor},
                "queue": "fas:glossary",
            },
        },
    )


async def _remap_rest(self, op_id: str) -> None:
    """Доделывает хвост пересчёта и закрывает операцию только в конце.

    `op_id` — операция `glossary.remap`. Метод продолжает с курсора,
    который записала первая пачка. Если операция уже закрыта, метод
    выходит и не пишет успех. Ошибка хвоста закрывает операцию со
    статусом `failed`.
    """

    try:
        result = await self.perform_glossary_remap(op_id=op_id)
        if result.get("skipped"):
            return
        await self.ops.finish_op(
            op_id,
            "succeeded",
            result={"jobs": result.get("jobs"), "glossary": result.get("glossary")},
        )
    except Exception as exc:  # noqa: BLE001 — хвост ремапа закрывает операцию
        await self.ops.finish_op(op_id, "failed", error={"detail": str(exc)})


async def perform_glossary_remap(
    self, cursor: str | None = None, *, op_id: str | None = None
) -> dict:
    """Доводит пересчёт книг до конца и возвращает итог.

    `cursor` — последняя уже обработанная книга. Если его нет, метод
    берёт курсор из полезной нагрузки операции или из последнего
    результата. `op_id` — операция `glossary.remap`. Пока в ответе пачки
    есть хвост, метод не возвращает управление и обновляет метку живости.
    Вызывающий код записывает успех только по этому возврату, когда
    хвоста уже нет. Если операция закрыта или отменена, метод возвращает
    `{"skipped": True}` и голову книг дальше не меняет. В конце проходит
    книги ещё раз без курсора: курсор не возвращается назад, и релиз
    посередине пачки иначе оставил бы ранние книги на старой цели.
    """

    if op_id and cursor is None:
        current = await self.ops.get_op(op_id)
        args = (current.get("payload") or {}).get("stage_args") or {}
        cursor = args.get("cursor") or (current.get("result") or {}).get("cursor")
    stop = asyncio.Event()
    beater = asyncio.create_task(self.ops.beat(op_id, stop)) if op_id else None
    try:
        while True:
            if op_id:
                current = await self.ops.get_op(op_id)
                if current["status"] != "running":
                    log_stage_skipped(None, "glossary_remap", op_id)
                    return {"skipped": True}
            batch = await self.remap_glossary(
                limit=self.settings.remap_batch_books, cursor=cursor
            )
            if not batch["remaining"]:
                await self.remap_glossary()
                return {
                    "jobs": batch["jobs"],
                    "glossary": batch["glossary"],
                    "remaining": [],
                }
            cursor = batch["cursor"]
            if op_id:
                await self._note_remap_cursor(op_id, cursor, len(batch["remaining"]))
            rate = self.settings.remap_books_per_min
            if rate > 0:
                await asyncio.sleep(self.settings.remap_batch_books / rate * 60)
    finally:
        stop.set()
        if beater is not None:
            beater.cancel()
            await asyncio.gather(beater, return_exceptions=True)
            if op_id:
                await self.support.cache_delete(f"fas:op:{op_id}:hb")


note_remap_cursor = _note_remap_cursor
remap_rest = _remap_rest
