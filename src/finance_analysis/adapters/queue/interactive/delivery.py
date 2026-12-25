"""Доставка слота fas:interactive и закрытие операции."""

from __future__ import annotations

import contextlib
import json
import time
from datetime import UTC, datetime

import redis.asyncio as redis_async

from finance_analysis.adapters.queue.broker.fairness import (
    claim_delivery,
    deliver_once,
    fair_keys,
    held_op,
    holder_op_ids,
    park_once,
    release_claim,
    release_if_holder_gone,
)
from finance_analysis.adapters.queue.broker.fairness import complete as fair_complete
from finance_analysis.adapters.queue.names import (
    INTERACTIVE,
    RUN_TASK,
)
from finance_analysis.application.operations import (
    api_book_load,
    append_event,
    is_terminal,
    read_events,
    read_op,
    try_append_reconcile_failure,
)
from finance_analysis.domain.kernel import FasError


async def _finish(
    rt,
    op_id: str,
    attempt: int | None,
    status: str,
    *,
    stale_attempt: int | None = None,
    **fields,
) -> bool:
    if attempt is not None:
        current = int(await rt.redis.get(f"fas:op:{op_id}:attempt") or 0)
        if current != attempt:
            return False
    try:
        # Фиксируем длину журнала до повторной проверки состояния.
        events = (
            await read_events(rt.store, op_id) if stale_attempt is not None else None
        )
        operation = await read_op(rt.store, op_id)
    except (FasError, OSError, ValueError, TypeError):
        return False
    if is_terminal(operation.get("status", "")):
        return False
    event = {"status": status, **fields}
    if api_book_load(operation):
        event = await append_event(rt.store, op_id, event, terminal_once=True)
    elif events is not None:
        if operation.get("run_attempt") != stale_attempt:
            return False
        if not await _stale(
            rt, op_id, require_heartbeat=True, attempt=stale_attempt, events=events
        ):
            return False
        if not await try_append_reconcile_failure(
            rt.store, op_id, after=len(events), error=event["error"]
        ):
            return False
    else:
        await append_event(rt.store, op_id, event)
    with contextlib.suppress(redis_async.RedisError):
        await rt.redis.publish(f"fas:op:{op_id}", event["status"])
    return True


async def _release_fair(rt, payload: dict) -> None:
    queue = payload.get("queue")
    user = payload.get("user_id")
    op_id = _op_id(payload)
    if queue != INTERACTIVE or not user or not op_id:
        return
    nxt = await fair_complete(rt.redis, queue, user, op_id)
    if nxt:
        await _deliver(rt, user, nxt)


async def _kick(broker, payload: dict) -> None:
    task = broker.find_task(RUN_TASK)
    await (
        task.kicker()
        .with_labels(queue_name=payload.get("queue") or INTERACTIVE)
        .kiq(payload)
    )


async def _deliver(rt, user: str, payload: dict, *, from_wait: bool = True) -> bool:
    """Ставит payload в поток, если эту операцию ещё не забрал другой процесс."""

    op_id = _op_id(payload)
    if not user or not op_id:
        await _kick(rt.broker, payload)
        return True
    return await deliver_once(
        rt.redis,
        INTERACTIVE,
        user,
        op_id,
        lambda: _kick(rt.broker, payload),
        from_wait=from_wait,
    )


def _wait_body(raw) -> dict | None:
    text = raw.decode() if isinstance(raw, bytes) else raw
    try:
        body = json.loads(text)
    except json.JSONDecodeError:
        return None
    if isinstance(body, dict):
        return body
    return None


async def _recover_interactive(rt, payloads: list[dict]) -> int:
    """Восстанавливает interactive по конкретной операции, а не по любому сообщению."""

    by_user: dict[str, list[dict]] = {}
    resent = 0
    for payload in payloads:
        user = payload.get("user_id")
        if not user:
            await _kick(rt.broker, payload)
            resent += 1
            continue
        by_user.setdefault(str(user), []).append(payload)
    for user, items in by_user.items():
        resent += await _recover_user(rt, user, items)
    return resent


def _op_id(payload: dict) -> str:
    return str(payload.get("op_id") or "")


async def _waiting(redis, wait_key: str) -> tuple[set[str], dict | None]:
    waiting: set[str] = set()
    head = None
    for raw in await redis.lrange(wait_key, 0, -1):
        body = _wait_body(raw)
        if body is None:
            continue
        if body.get("op_id"):
            waiting.add(str(body["op_id"]))
        if head is None:
            head = body
    return waiting, head


def _lost(items: list[dict], holding: set[str], waiting: set[str]) -> list[dict]:
    return [
        payload
        for payload in items
        if _op_id(payload) not in holding and _op_id(payload) not in waiting
    ]


async def _park(redis, user: str, payloads: list[dict]) -> None:
    for payload in payloads:
        await park_once(redis, INTERACTIVE, user, payload)


def _resolving(items: list[dict]) -> set[str]:
    return {op_id for payload in items if (op_id := _op_id(payload))}


async def _terminal_held(rt, reserved: str | None) -> str | None:
    """В список повторов попадают только running. Отмену подтверждает журнал."""
    if not reserved:
        return None
    try:
        operation = await read_op(rt.store, reserved)
    except (FasError, OSError, ValueError, TypeError):
        return None
    return reserved if is_terminal(operation.get("status", "")) else None


async def _recover_user(rt, user: str, items: list[dict]) -> int:
    redis = rt.redis
    holding = await holder_op_ids(redis, INTERACTIVE, user)
    _count, wait_key = fair_keys(INTERACTIVE, user)
    waiting, head = await _waiting(redis, wait_key)
    lost = sorted(_lost(items, holding, waiting), key=_op_id)
    resolving = _resolving(items)
    reserved = await held_op(redis, INTERACTIVE, user)
    chosen = next((payload for payload in lost if _op_id(payload) == reserved), None)
    if holding:
        await _park(redis, user, [payload for payload in lost if payload is not chosen])
        await release_if_holder_gone(
            redis, INTERACTIVE, user, covered=holding, resolving=resolving
        )
        return 0
    if chosen is not None:
        await _park(redis, user, [payload for payload in lost if payload is not chosen])
        await release_if_holder_gone(
            redis, INTERACTIVE, user, keep=1, resolving=resolving
        )
        if await _deliver(rt, user, chosen):
            return 1
        return 0
    # После сбоя RPUSH очередь может быть пуста при незавершённой передаче.
    # Сначала разрешаем прежний резерв и атомарно выбираем нового владельца.
    if head is not None or reserved is not None:
        await _park(redis, user, lost)
        nxt = await release_if_holder_gone(
            redis,
            INTERACTIVE,
            user,
            resolving=resolving,
            terminal_held=await _terminal_held(rt, reserved),
        )
        if not nxt:
            return 0
        if await _deliver(rt, user, nxt):
            return 1
        return 0
    if not lost:
        await release_if_holder_gone(redis, INTERACTIVE, user, resolving=resolving)
        return 0
    target = lost[0]
    op_id = _op_id(target)
    if not await claim_delivery(redis, INTERACTIVE, user, op_id):
        await _park(redis, user, lost[1:])
        await release_if_holder_gone(
            redis, INTERACTIVE, user, keep=1, resolving=resolving
        )
        return 0
    try:
        await _park(redis, user, lost[1:])
        await release_if_holder_gone(
            redis, INTERACTIVE, user, keep=1, resolving=resolving
        )
    except Exception:
        await release_claim(redis, INTERACTIVE, user, op_id, delivered=False)
        raise
    if await _deliver(rt, user, target, from_wait=False):
        return 1
    await release_claim(redis, INTERACTIVE, user, op_id, delivered=False)
    return 0


def _awaiting_first_heartbeat(settings, attempt: int, events: list[dict]) -> bool:
    """Только run.started текущей попытки открывает окно. Progress его не продлевает."""
    window = min(settings.op_stale_sec, max(2 * settings.op_heartbeat_sec, 1))
    for event in reversed(events):
        if event.get("type") == "requeue" or is_terminal(event.get("status", "")):
            return False
        if event.get("type") == "run.started":
            age = _age(event.get("at"))
            return (
                event.get("run_attempt") == attempt
                and age is not None
                and 0 <= age < window
            )
    return False


async def _stale(
    rt,
    op_id: str,
    *,
    require_heartbeat: bool = False,
    attempt: int | None = None,
    events: list[dict] | None = None,
) -> bool:
    raw = await rt.redis.get(f"fas:op:{op_id}:hb")
    text = raw.decode() if isinstance(raw, bytes) else str(raw or "")
    hb_attempt, _, ts_s = text.partition(":")
    if attempt and hb_attempt != str(attempt):
        if events is None:
            events = await read_events(rt.store, op_id)
        if _awaiting_first_heartbeat(rt.settings, attempt, events):
            return False
    if not raw:
        if require_heartbeat:
            return True
        created = await _created_age(rt, op_id)
        return created is None or created >= rt.settings.op_stale_sec
    try:
        age = time.time() - float(ts_s)
    except ValueError:
        return True
    return age >= rt.settings.op_stale_sec


async def _created_age(rt, op_id: str) -> float | None:
    try:
        operation = await read_op(rt.store, op_id)
    except (FasError, OSError, ValueError, TypeError):
        return None
    return _age(operation.get("created_at"))


def _age(raw: str | None) -> float | None:
    if not isinstance(raw, str):
        return None
    try:
        stamp = datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None
    return (datetime.now(UTC) - stamp).total_seconds()


created_age = _created_age
finish = _finish
kick = _kick
recover_interactive = _recover_interactive
release_fair = _release_fair
stale = _stale
wait_body = _wait_body
waiting = _waiting
