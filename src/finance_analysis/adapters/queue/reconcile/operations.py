"""Сверка операций без свежей метки живости (§4.14.4)."""

from __future__ import annotations

import logging

import redis.asyncio as redis_async

from finance_analysis.adapters.queue.broker.fairness import (
    claimed_op,
    fair_keys,
    held_op,
    unread_messages,
)
from finance_analysis.adapters.queue.interactive.delivery import (
    created_age,
    finish,
    kick,
    recover_interactive,
    stale,
    wait_body,
)
from finance_analysis.adapters.queue.interactive.delivery import (
    waiting as _waiting,
)
from finance_analysis.adapters.queue.names import (
    CONSUMER_GROUP,
    INTERACTIVE,
    MAINTENANCE,
    RUN_TASK,
)
from finance_analysis.adapters.queue.runtime import rt as _rt
from finance_analysis.application.operations import (
    api_book_load,
    claim_load_terminal,
    decision_orphan_evidence,
    is_terminal,
    read_op,
    read_op_with_reconcile_flag,
    recover_load_terminal,
)
from finance_analysis.application.operations import (
    operation_problem as _operation_problem,
)
from finance_analysis.domain.kernel import FasError

LOG = logging.getLogger(__name__)

# Повторно ставить можно только идемпотентные виды. glossary.validate сюда
# не входит: повтор записал бы успех, не повторив запись релиза.
# analysis.full сюда не входит: после падения клиент ставит новый type=full.
_IDEMPOTENT = {"book.load", "glossary.remap"}
# Один analysis_id и одна публикация результата. Повтор доставки считает снова,
# второй result.json не пишет. analysis.full в этот набор не входит.
_RESULT_ONCE = {"analysis.audit", "analysis.ratios", "analysis.impact"}


def _resumable(operation: dict) -> bool:
    """Операцию можно продолжить, если в нагрузке есть шаг и повтор безопасен.

    `operation` — тело операции. Повторять можно `book.load` и
    `glossary.remap`, операцию с полем `idempotent`, а также audit, ratios
    и impact: у них одна публикация результата на `analysis_id`.
    `analysis.full` сюда не входит. Без шага повтор нечего выполнять,
    поэтому метод возвращает ложь и проверку зависших операций не просит
    ставить пустую задачу.
    """

    payload = operation.get("payload") or {}
    stage = payload.get("stage")
    if not stage:
        return False
    if stage in _RESULT_ONCE:
        return True
    return operation.get("kind") in _IDEMPOTENT or bool(payload.get("idempotent"))


async def _lease_live(rt, operation: dict) -> bool:
    """Жива ли аренда процесса, которому принадлежит операция.

    `operation` — тело операции. Процесс API пишет ключ `fas:api:{owner}`
    и обновляет его, пока сам жив. Если владельца нет или ключ истёк,
    метод возвращает ложь. Тогда операцию без шага можно закрыть.
    """

    owner = operation.get("owner")
    if not owner:
        return False
    return bool(await rt.redis.exists(f"fas:api:{owner}"))


def _interactive_identity(fields: dict) -> tuple[str, str] | None:
    message = wait_body(fields.get(b"data", fields.get("data", "")))
    if not message or message.get("task_name") != RUN_TASK:
        return None
    args = message.get("args")
    if not isinstance(args, list) or not args or not isinstance(args[0], dict):
        return None
    payload = args[0]
    user, op_id = payload.get("user_id"), payload.get("op_id")
    if (
        payload.get("queue") == INTERACTIVE
        and isinstance(user, str)
        and isinstance(op_id, str)
    ):
        return user, op_id
    return None


async def _pending_runs(rt, *, fresh_only: bool):
    """Читаем только записи fas.run из PEL, без подтверждённой истории потока."""
    start = "-"
    page_size = 128
    while True:
        try:
            rows = await rt.redis.xpending_range(
                INTERACTIVE, CONSUMER_GROUP, start, "+", page_size
            )
        except redis_async.ResponseError as exc:
            if str(exc).startswith("NOGROUP"):
                return
            raise
        if not rows:
            return
        async with rt.redis.pipeline(transaction=False) as pipe:
            freshness = []
            for row in rows:
                fresh = row["time_since_delivered"] < rt.settings.taskiq_idle_timeout_ms
                if fresh or not fresh_only:
                    freshness.append(fresh)
                    msg_id = row["message_id"]
                    pipe.xrange(INTERACTIVE, msg_id, msg_id)
            messages = await pipe.execute()
        for fresh, entries in zip(freshness, messages, strict=True):
            if not entries:  # После усечения потока в PEL ещё может оставаться ID.
                continue
            _, fields = entries[0]
            if identity := _interactive_identity(fields):
                user, op_id = identity
                yield user, op_id, fresh
        if len(rows) < page_size:
            return
        last = rows[-1]["message_id"]
        start = "(" + (last.decode() if isinstance(last, bytes) else last)


async def _interactive_leases(rt) -> dict[str, set[str]]:
    leases: dict[str, set[str]] = {}
    async for user, op_id, _ in _pending_runs(rt, fresh_only=True):
        leases.setdefault(user, set()).add(op_id)
    return leases


async def _live_lease_holder(rt, holder: str, *, pending: bool = True) -> bool:
    """Держатель слота может сам ещё ждать места в Receiver."""
    if not await stale(rt, holder, require_heartbeat=True):
        return True
    try:
        owner, reconciled = await read_op_with_reconcile_flag(rt.store, holder)
    except (FasError, OSError, ValueError, TypeError):
        return False
    # Воркер передаёт слот после любого исхода, в том числе ошибки шага.
    # При отказе самой сверки брокер может продлевать PEL зависшей попытки.
    if is_terminal(owner.get("status", "")):
        return pending and not reconciled
    if owner.get("status") != "running":
        return False
    attempt = owner.get("run_attempt")
    return attempt == 0 or not await stale(
        rt, holder, require_heartbeat=True, attempt=attempt
    )


async def _in_transfer(rt, user: str, op_id: str, waiting: set[str]) -> bool:
    """LPOP и бронь атомарны. После XADD held может исчезнуть до чтения воркером."""
    claim = await claimed_op(rt.redis, INTERACTIVE, user)
    queued = op_id in waiting
    if not queued and claim != op_id:
        return False
    if (
        claim
        and claim != op_id
        and not await _live_lease_holder(rt, claim, pending=False)
    ):
        claim = None
    if claim and await held_op(rt.redis, INTERACTIVE, user) == claim:
        return True
    window = min(
        int(rt.settings.op_stale_sec * 1000), rt.settings.taskiq_idle_timeout_ms
    )
    async for fields, age_ms in unread_messages(rt.redis, INTERACTIVE):
        identity = _interactive_identity(fields)
        if not identity or identity[0] != user:
            continue
        holder = identity[1]
        if (
            queued
            and holder != op_id
            and not await stale(rt, holder, require_heartbeat=True)
        ):
            return True
        if holder == claim and age_ms < window:
            # При передаче старая операция получает новую запись в потоке.
            # При первичном submit и операция, и запись ещё молоды.
            age = await created_age(rt, claim)
            return age is not None and age * 1000 >= window
    return False


async def _awaiting_delivery(rt, operation: dict, leased: set[str]) -> bool:
    payload = operation["payload"]
    user = payload.get("user_id")
    if (
        not user
        or payload.get("queue") != INTERACTIVE
        or operation.get("run_attempt") != 0
    ):
        return False
    op_id = operation["id"]
    if op_id in leased:
        return True
    _, wait_key = fair_keys(INTERACTIVE, user)
    waiting, _ = await _waiting(rt.redis, wait_key)
    if op_id in waiting:
        for holder in leased:
            if await _live_lease_holder(rt, holder):
                return True

    # Отрицательный ответ из начала обхода устаревает при передаче слота.
    # Проверяем по порядку передачи: wait → held → непрочитанное → PEL.
    if await _in_transfer(rt, user, op_id, waiting):
        return True
    async for owner, holder, fresh in _pending_runs(
        rt, fresh_only=op_id not in waiting
    ):
        if owner != user:
            continue
        if holder == op_id:
            if fresh:
                return True
        elif op_id in waiting:
            if fresh and await _live_lease_holder(rt, holder):
                return True
            if not fresh and not await stale(rt, holder, require_heartbeat=True):
                return True
    if op_id not in waiting:
        return False
    # За время проверки могли передать как сам запрос, так и его предшественника.
    remaining, _ = await _waiting(rt.redis, wait_key)
    return not waiting.issubset(remaining)


async def _reconcile_stale_operation(
    rt, op_id, operation, interactive, leases, closed, resent
):
    from finance_analysis.domain.kernel import Interrupted

    payload = dict(operation.get("payload") or {})
    if await _lease_live(rt, operation) and not payload.get("stage"):
        return closed, resent, leases
    if _resumable(operation):
        payload.setdefault("op_id", op_id)
        payload.setdefault("kind", operation.get("kind"))
        payload.setdefault("queue", payload.get("queue") or MAINTENANCE)
        payload.setdefault("user_id", (operation.get("actor") or {}).get("user_id"))
        if payload.get("queue") == INTERACTIVE:
            interactive.append(payload)
        else:
            await kick(rt.broker, payload)
            resent += 1
        return closed, resent, leases
    if (
        payload.get("stage")
        and payload.get("queue") == INTERACTIVE
        and operation.get("run_attempt") == 0
    ):
        # До run.started брокер продлевает аренду через XCLAIM, heartbeat ещё нет.
        # После начала исполнения аренда не заменяет heartbeat операции.
        if leases is None:
            leases = await _interactive_leases(rt)
        leased = leases.get(payload.get("user_id"), set())
        if await _awaiting_delivery(rt, operation, leased):
            return closed, resent, leases
    if not payload.get("stage"):
        error = _operation_problem(Interrupted())
    else:
        error = {
            "code": "dependency_unavailable",
            "title": "Нет heartbeat операции",
        }
        if operation.get("kind") == "book.decisions":
            error.update(decision_orphan_evidence(operation))
    if await finish(
        rt,
        op_id,
        None,
        "failed",
        stale_attempt=operation.get("run_attempt"),
        error=error,
    ):
        closed += 1
    return closed, resent, leases


async def reconcile_operations() -> dict:
    """Закрывает или продолжает операции без свежей метки живости.

    Метод обходит операции в статусе `running`. Свежую метку
    `fas:op:{id}:hb` не трогает. Если метки нет или она старше
    `OP_STALE_SEC`, дальше решает аренда владельца и шаг в нагрузке.
    Живая аренда без шага значит, что процесс API ещё может грузить
    книгу: такую операцию метод оставляет. Идемпотентную операцию со
    шагом ставит в очередь снова. Операцию без шага закрывает как
    `interrupted`, чтобы пустой повтор не записали успехом. Остальные
    закрывает как `dependency_unavailable`. Возвращает числа `resent`
    и `closed`.
    """

    from finance_analysis.domain.kernel import Interrupted

    rt = _rt()
    closed = 0
    resent = 0
    interactive: list[dict] = []
    leases = None
    async for item in rt.store.list("operations"):
        if not item.key.endswith("/op.json"):
            continue
        op_id = item.key.split("/")[1]
        try:
            operation = await read_op(rt.store, op_id)
        except (FasError, OSError, ValueError, TypeError):
            operation = None
        if not operation or operation.get("status") != "running":
            continue
        if not await stale(rt, op_id):
            continue
        if api_book_load(operation):
            try:
                terminal = await recover_load_terminal(rt.store, op_id)
                if terminal is None and not await _lease_live(rt, operation):
                    terminal = await claim_load_terminal(
                        rt.store,
                        op_id,
                        "failed",
                        error=_operation_problem(Interrupted()),
                    )
                if terminal is not None:
                    await finish(rt, op_id, None, **terminal)
                    closed += 1
            except (FasError, OSError, ValueError, TypeError):
                LOG.warning(
                    "не удалось восстановить исход загрузки %s", op_id, exc_info=True
                )
            continue
        closed, resent, leases = await _reconcile_stale_operation(
            rt,
            op_id,
            operation,
            interactive,
            leases,
            closed,
            resent,
        )
    resent += await recover_interactive(rt, interactive)
    LOG.info(
        "reconcile_summary",
        extra={"closed": closed, "resent": resent},
    )
    return {"resent": resent, "closed": closed}
