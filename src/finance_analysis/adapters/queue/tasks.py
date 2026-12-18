"""Задачи worker-а: выполнение операции, GC, сверка (§4.13.5, §4.14.4)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import subprocess
import time
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path

import redis.asyncio as redis_async
from taskiq.kicker import AsyncKicker

from finance_analysis.adapters.queue import runtime as runtime_mod
from finance_analysis.adapters.queue.fairness import (
    claim_delivery,
    claimed_op,
    deliver_once,
    fair_keys,
    held_op,
    holder_op_ids,
    park_once,
    release_claim,
    release_if_holder_gone,
    unread_messages,
)
from finance_analysis.adapters.queue.fairness import complete as fair_complete
from finance_analysis.adapters.queue.isolated import run_isolated
from finance_analysis.adapters.queue.names import (
    BATCH,
    CONSUMER_GROUP,
    DLQ,
    INTERACTIVE,
    MAINTENANCE,
)
from finance_analysis.adapters.queue.retry import full_jitter
from finance_analysis.application.gc import gc_incomplete
from finance_analysis.application.operations import (
    api_book_load,
    append_event,
    claim_load_terminal,
    decision_orphan_evidence,
    is_terminal,
    read_events,
    read_op,
    read_op_with_reconcile_flag,
    recover_load_terminal,
    try_append_reconcile_failure,
)
from finance_analysis.application.stage_registry import STAGE_CALLS
from finance_analysis.domain.kernel import FasError

LOG = logging.getLogger(__name__)
_DIAGNOSTIC_TTL_SEC = 86_400


async def _incr_expiring(redis, key: str, ttl: int = _DIAGNOSTIC_TTL_SEC) -> int:
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, ttl, nx=True)
        used, _expire = await pipe.execute()
    return int(used)

RUN_TASK = "fas.run"
GC_TASK = "fas.gc_builds"
RECONCILE_TASK = "fas.reconcile_operations"
SWEEP_TRACES_TASK = "fas.sweep_traces"
# Повторно ставить можно только идемпотентные виды. glossary.validate сюда
# не входит: повтор записал бы успех, не повторив запись релиза.
# analysis.full сюда не входит: после падения клиент ставит новый type=full.
_IDEMPOTENT = {"book.load", "glossary.remap"}
# Один analysis_id и одна публикация результата. Повтор доставки считает снова,
# второй result.json не пишет. analysis.full в этот набор не входит.
_RESULT_ONCE = {"analysis.audit", "analysis.ratios", "analysis.impact"}


def _rt():
    if runtime_mod.RUNTIME is None:
        raise RuntimeError("worker runtime не привязан")
    return runtime_mod.RUNTIME


def register_tasks(broker, *, schedules: bool, cron: str, settings=None) -> None:
    from finance_analysis.adapters.queue.learning_tasks import register_learning

    broker.register_task(run_operation, task_name=RUN_TASK)
    labels = {"queue_name": MAINTENANCE}
    register_learning(broker, schedules=schedules, settings=settings, batch=BATCH, maintenance=MAINTENANCE)
    sweep_cron = getattr(settings, "trace_sweep_cron", None) or "15 3 * * *"
    if schedules:
        broker.register_task(gc_builds, task_name=GC_TASK, schedule=[{"cron": cron}], **labels)
        broker.register_task(
            reconcile_operations,
            task_name=RECONCILE_TASK,
            schedule=[{"cron": "* * * * *"}],
            **labels,
        )
        broker.register_task(sweep_traces, task_name=SWEEP_TRACES_TASK, schedule=[{"cron": sweep_cron}], **labels)
    else:
        broker.register_task(gc_builds, task_name=GC_TASK, **labels)
        broker.register_task(reconcile_operations, task_name=RECONCILE_TASK, **labels)
        broker.register_task(sweep_traces, task_name=SWEEP_TRACES_TASK, **labels)


def _payload_of(message) -> dict:
    if message.args and isinstance(message.args[0], dict):
        return message.args[0]
    if isinstance(message.kwargs, dict):
        return message.kwargs
    return {}


async def fail_exhausted(message, exception: BaseException) -> None:
    rt = _rt()
    payload = _payload_of(message)
    op_id = payload.get("op_id")
    reason = f"{type(exception).__name__}: {exception}"
    await _dlq(rt, op_id or "", reason, payload)
    if op_id:
        await _finish(rt, op_id, None, "failed", error={"code": "task_failed", "detail": reason})
        await _release_fair(rt, payload)


async def run_operation(payload: dict) -> dict:
    rt = _rt()
    op_id = payload["op_id"]
    if await _cancelled(rt, op_id):
        await _finish(rt, op_id, None, "cancelled")
        await _release_fair(rt, payload)
        return {"status": "cancelled"}
    if payload.get("needs_book_lock") and payload.get("job_id"):
        async with rt.locks.try_lock(f"book:{payload['job_id']}", rt.settings.lock_ttl_ms) as fence:
            if fence is None:
                await _reschedule(rt, payload)
                return {"status": "rescheduled"}
            return await _run_locked(rt, payload)
    return await _run_locked(rt, payload)


async def _run_locked(rt, payload: dict) -> dict:
    op_id = payload["op_id"]
    decision, attempt = await _begin_run(rt, op_id)
    if decision == "skip":
        return {"status": "skipped"}
    stop = asyncio.Event()
    beater = asyncio.create_task(_beat(rt, op_id, attempt, stop))
    terminal = decision == "poison"
    try:
        if decision == "poison":
            await _dlq(rt, op_id, "poison_task", payload)
            await _finish(
                rt,
                op_id,
                attempt,
                "failed",
                error={"code": "poison_task", "title": "Задача исчерпала попытки", "status": 500},
            )
            return {"status": "failed", "code": "poison_task"}
        result = await _stage(rt, payload, attempt)
        # Статус внутри результата домена (например active у релиза) — не статус
        # операции. Его забирает только поле result. Пропущенная запись (skipped)
        # уже закрыта шагом: здесь операцию успехом не помечаем.
        status = result.get("status")
        if status == "skipped":
            terminal = True
            return result
        if not is_terminal(status):
            status = "succeeded" if result.get("ok", True) else "failed"
        error = result.get("error")
        if status == "failed" and isinstance(error, dict):
            await _finish(rt, op_id, attempt, status, error=error)
        elif status == "succeeded" and "result" in result:
            await _finish(rt, op_id, attempt, status, result=result["result"])
        else:
            await _finish(rt, op_id, attempt, status, result=result)
        terminal = True
        return result
    finally:
        stop.set()
        beater.cancel()
        with suppress(asyncio.CancelledError):
            await beater
        await rt.redis.delete(f"fas:op:{op_id}:hb")
        if terminal:
            await _release_fair(rt, payload)


async def _begin_run(rt, op_id: str) -> tuple[str, int]:
    key = f"fas:op:{op_id}:attempt"
    attempt = await _incr_expiring(rt.redis, key)
    raw = await rt.redis.get(f"fas:op:{op_id}:hb")
    if raw:
        text = raw.decode() if isinstance(raw, bytes) else str(raw)
        attempt_s, _, ts_s = text.partition(":")
        try:
            fresh = time.time() - float(ts_s) < max(rt.settings.op_heartbeat_sec * 2, 1)
            hb_attempt = int(attempt_s)
        except ValueError:
            fresh = False
            hb_attempt = attempt
        if fresh and hb_attempt != attempt:
            await rt.redis.decr(key)
            return "skip", hb_attempt
    limit = rt.settings.task_retry_max + 1
    if attempt > limit:
        return "poison", attempt
    # Закрытую операцию повтор задачи не открывает заново. Иначе проверка
    # зависших операций уже записала отказ, а поздний воркер переписал бы
    # книгу и мог бы поставить успех.
    try:
        current = await read_op(rt.store, op_id)
    except (FasError, OSError, ValueError, TypeError):
        current = None
    if current and is_terminal(current.get("status", "")):
        await rt.redis.decr(key)
        return "skip", attempt
    await append_event(rt.store, op_id, {"type": "run.started", "status": "running", "run_attempt": attempt})
    return "run", attempt


async def _beat(rt, op_id: str, attempt: int, stop: asyncio.Event) -> None:
    interval = rt.settings.op_heartbeat_sec
    ttl = max(int(interval * 2), 1)
    key = f"fas:op:{op_id}:hb"
    while not stop.is_set():
        try:
            await rt.redis.set(key, f"{attempt}:{time.time()}", ex=ttl)
        except redis_async.RedisError:
            pass
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            continue


async def _stage(rt, payload: dict, attempt: int) -> dict:
    if not payload.get("stage"):
        # Повтор без шага не выполняет работу. Проверка зависших операций
        # раньше ставила такую задачу снова, и этот возврат записывал
        # незавершённую загрузку как успех.
        from finance_analysis.application.service import _operation_problem
        from finance_analysis.domain.kernel import Interrupted

        return {"ok": False, "status": "failed", "error": _operation_problem(Interrupted())}
    name = payload["stage"]
    args = payload.get("stage_args") or {}
    op_id = payload["op_id"]
    if name == "sleep":
        return await _sleep(rt, op_id, attempt, float(args.get("seconds") or 0))
    if name == "kill":
        await _incr_expiring(rt.redis, f"fas:exec:{op_id}")
        os.kill(os.getpid(), signal.SIGKILL)
        return {"ok": False, "status": "failed"}
    if name == "oom":
        await _incr_expiring(rt.redis, f"fas:exec:{op_id}")
        _oom()
        return {"ok": False, "status": "failed"}
    if name == "duckdb":
        return await _duckdb(rt, payload)
    if name == "once":
        commits = await _incr_expiring(rt.redis, f"fas:commit:{op_id}")
        return {"ok": True, "status": "succeeded", "commits": commits}
    if name == "marker":
        marker = f"fas:marker:{op_id}"
        async with rt.redis.pipeline(transaction=True) as pipe:
            pipe.set(marker, "1", nx=True)
            pipe.expire(marker, _DIAGNOSTIC_TTL_SEC, nx=True)
            await pipe.execute()
        await _sleep(rt, op_id, attempt, float(args.get("seconds") or 0))
        return {"ok": True, "status": "succeeded"}
    if name in STAGE_CALLS:
        return await _service_stage(name, args, op_id)
    return {"ok": True, "status": "succeeded"}


async def _service_stage(name: str, args: dict, op_id: str) -> dict:
    """Выполняет шаг глоссария или подбора на сервисе воркера.

    `name` — имя шага из задачи. `args` — аргументы, которые API положило
    в `stage_args`. `op_id` — операция. Идентификатор передаётся в метод,
    чтобы запись головы не случилась после отмены и после того, как
    проверка зависших операций уже закрыла операцию.

    Успех возвращает словарь с полем `result`: туда кладётся ответ домена,
    даже если в нём есть свой `status` (например `active`). Иначе проверка
    очереди приняла бы статус релиза за статус операции. Ошибка возвращается
    как провал с телом problem+json и не поднимается наружу: очередь не
    должна повторять уже записанный отказ. Пропуск записи (`skipped`) тоже
    не считается успехом.
    """

    from finance_analysis.adapters.queue.learning_tasks import _mine_service
    from finance_analysis.application.service import _operation_problem

    service = await _mine_service()
    handler = service.stages[name]
    call = dict(args)
    call["op_id"] = op_id
    try:
        value = await handler(**call)
    except Exception as exc:  # noqa: BLE001 — ошибка шага закрывает операцию и не уходит в повтор Taskiq
        return {"ok": False, "status": "failed", "error": _operation_problem(exc)}
    if isinstance(value, dict) and value.get("skipped"):
        return {"ok": True, "status": "skipped"}
    return {"ok": True, "status": "succeeded", "result": value}


async def _sleep(rt, op_id: str, attempt: int, seconds: float) -> dict:
    await _incr_expiring(rt.redis, f"fas:exec:{op_id}")
    started = f"fas:start:{op_id}"
    async with rt.redis.pipeline(transaction=True) as pipe:
        pipe.rpush(started, str(time.time()))
        pipe.expire(started, _DIAGNOSTIC_TTL_SEC, nx=True)
        await pipe.execute()
    flagged = False
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    try:
        while True:
            if await _overlap(rt, op_id, attempt) and not flagged:
                await _incr_expiring(rt.redis, f"fas:op:{op_id}:parallel")
                flagged = True
            if loop.time() >= deadline:
                return {"ok": True, "status": "succeeded"}
            if await _cancelled(rt, op_id):
                return {"ok": False, "status": "cancelled"}
            await asyncio.sleep(min(0.05, max(deadline - loop.time(), 0)))
    finally:
        await rt.redis.hdel(f"fas:op:{op_id}:runners", str(attempt))


async def _overlap(rt, op_id: str, attempt: int) -> bool:
    """Другой живой запуск — параллельный дубль."""
    key = f"fas:op:{op_id}:runners"
    now = time.time()
    await rt.redis.hset(key, str(attempt), str(now))
    await rt.redis.expire(key, 300)
    window = max(rt.settings.op_heartbeat_sec * 2, 1)
    others = await rt.redis.hgetall(key)
    for name, raw in others.items():
        label = name.decode() if isinstance(name, bytes) else str(name)
        if label == str(attempt):
            continue
        text = raw.decode() if isinstance(raw, bytes) else str(raw)
        try:
            if now - float(text) < window:
                return True
        except ValueError:
            continue
    return False


def _write_cgroup(path: Path, text: str) -> None:
    payload = text if text.endswith("\n") else f"{text}\n"
    try:
        path.write_text(payload)
    except OSError:
        subprocess.run(
            ["sudo", "-n", "tee", str(path)],
            input=payload,
            text=True,
            check=True,
            stdout=subprocess.DEVNULL,
        )


def _enter_cgroup(cgroup: str) -> None:
    """Переносит текущий процесс в cgroup. На чужом sibling это может сделать только root."""

    _write_cgroup(Path(cgroup, "cgroup.procs"), str(os.getpid()))


def _oom() -> None:
    """Входит в cgroup и только потом ставит memory.max, чтобы OOM остался внутри него."""

    raw = os.environ.get("FAS_OOM_CGROUP")
    if not raw:
        raise RuntimeError("FAS_OOM_CGROUP не задан")
    cgroup = Path(raw)
    _enter_cgroup(raw)
    group = cgroup / "memory.oom.group"
    if group.is_file():
        _write_cgroup(group, "0")
    swap = cgroup / "memory.swap.max"
    if swap.is_file():
        _write_cgroup(swap, "0")
    _write_cgroup(cgroup / "memory.max", os.environ.get("FAS_OOM_BYTES") or "268435456")
    blobs: list[bytearray] = []
    while True:
        blobs.append(bytearray(8 * 1024 * 1024))


async def _duckdb(rt, payload: dict) -> dict:
    op_id = payload["op_id"]
    cancel = asyncio.Event()

    async def _watch() -> None:
        while not cancel.is_set():
            if await _cancelled(rt, op_id):
                cancel.set()
                return
            await asyncio.sleep(0.05)

    watcher = asyncio.create_task(_watch())
    try:
        return await run_isolated(
            "duckdb_scan",
            {"rounds": int((payload.get("stage_args") or {}).get("rounds") or 10**12)},
            rt.settings.heavy_stage_timeout_sec,
            grace=rt.settings.heavy_stage_kill_grace_sec,
            memory_mb=rt.settings.heavy_stage_memory_mb,
            cancelled=cancel.is_set,
        )
    finally:
        watcher.cancel()


async def _cancelled(rt, op_id: str) -> bool:
    if await rt.redis.exists(f"fas:op:{op_id}:cancel"):
        return True
    try:
        current = await read_op(rt.store, op_id)
    except (FasError, OSError, ValueError, TypeError):
        return False
    return current.get("status") == "cancelled"


async def _finish(
    rt, op_id: str, attempt: int | None, status: str, *, stale_attempt: int | None = None, **fields,
) -> bool:
    if attempt is not None:
        current = int(await rt.redis.get(f"fas:op:{op_id}:attempt") or 0)
        if current != attempt:
            return False
    try:
        # Фиксируем длину журнала до повторной проверки состояния.
        events = await read_events(rt.store, op_id) if stale_attempt is not None else None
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
        if not await _stale(rt, op_id, require_heartbeat=True, attempt=stale_attempt, events=events):
            return False
        if not await try_append_reconcile_failure(rt.store, op_id, after=len(events), error=event["error"]):
            return False
    else:
        await append_event(rt.store, op_id, event)
    try:
        await rt.redis.publish(f"fas:op:{op_id}", event["status"])
    except redis_async.RedisError:
        pass
    return True


async def _dlq(rt, op_id: str, reason: str, payload: dict) -> None:
    await rt.redis.xadd(
        DLQ,
        {"op_id": op_id, "reason": reason, "payload": json.dumps(payload, ensure_ascii=False)},
        maxlen=rt.settings.taskiq_stream_maxlen,
        approximate=True,
    )


async def _reschedule(rt, payload: dict) -> None:
    delay = full_jitter(rt.settings.task_retry_base_sec, rt.settings.task_retry_max_delay_sec, 1)
    when = datetime.now(UTC) + timedelta(seconds=delay)
    kicker = AsyncKicker(RUN_TASK, rt.broker, {}).with_labels(queue_name=payload.get("queue") or INTERACTIVE)
    await kicker.schedule_by_time(rt.schedule, when, payload)


async def _release_fair(rt, payload: dict) -> None:
    queue = payload.get("queue")
    user = payload.get("user_id")
    if queue != INTERACTIVE or not user:
        return
    nxt = await fair_complete(rt.redis, queue, user)
    if nxt:
        await _deliver(rt, user, nxt)


async def _kick(broker, payload: dict) -> None:
    task = broker.find_task(RUN_TASK)
    await task.kicker().with_labels(queue_name=payload.get("queue") or INTERACTIVE).kiq(payload)


async def _deliver(rt, user: str, payload: dict) -> bool:
    """Ставит payload в поток, если эту операцию ещё не забрал другой процесс."""

    op_id = _op_id(payload)
    if not user or not op_id:
        await _kick(rt.broker, payload)
        return True
    return await deliver_once(
        rt.redis, INTERACTIVE, user, op_id, lambda: _kick(rt.broker, payload)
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
        await _park(redis, user, lost)
        await release_if_holder_gone(redis, INTERACTIVE, user, covered=holding, resolving=resolving)
        return 0
    if chosen is not None:
        await _park(redis, user, [payload for payload in lost if payload is not chosen])
        await release_if_holder_gone(redis, INTERACTIVE, user, keep=1, resolving=resolving)
        if await _deliver(rt, user, chosen):
            return 1
        return 0
    if head is not None:
        await _park(redis, user, lost)
        nxt = await release_if_holder_gone(redis, INTERACTIVE, user, resolving=resolving)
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
        await release_if_holder_gone(redis, INTERACTIVE, user, keep=1, resolving=resolving)
        return 0
    try:
        await _park(redis, user, lost[1:])
        await release_if_holder_gone(redis, INTERACTIVE, user, keep=1, resolving=resolving)
    except Exception:
        await release_claim(redis, INTERACTIVE, user, op_id, delivered=False)
        raise
    if await _deliver(rt, user, target):
        return 1
    await release_claim(redis, INTERACTIVE, user, op_id, delivered=False)
    return 0


async def sweep_traces(now: datetime | None = None) -> dict:
    """Снимает следы, у которых вышел retained_until. Планировщик ставит задачу по cron."""

    from finance_analysis.adapters.storage.trace_wiring import open_trace_tail
    from finance_analysis.application.trace_tail import sweep_expired_traces

    rt = _rt()
    moment = now or datetime.now(UTC)
    async with rt.locks.try_lock("trace-sweep", rt.settings.lock_ttl_ms) as fence:
        if fence is None:
            return {"removed": 0, "skipped": "locked"}
        pointer, _retainer = open_trace_tail(rt.settings)
        removed = await sweep_expired_traces(rt.store, pointer, now=moment)
    return {"removed": removed}


async def gc_builds() -> dict:
    rt = _rt()
    async with rt.locks.try_lock("gc", rt.settings.lock_ttl_ms) as fence:
        if fence is None:
            return {"skipped": "locked"}

        async def locked(job: str) -> bool:
            return bool(await rt.redis.exists(f"fas:lock:book:{job}"))

        return await gc_incomplete(
            rt.store,
            max_age_s=rt.settings.gc_age_seconds(),
            is_locked=locked,
        )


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
    message = _wait_body(fields.get(b"data", fields.get("data", "")))
    if not message or message.get("task_name") != RUN_TASK:
        return None
    args = message.get("args")
    if not isinstance(args, list) or not args or not isinstance(args[0], dict):
        return None
    payload = args[0]
    user, op_id = payload.get("user_id"), payload.get("op_id")
    if payload.get("queue") == INTERACTIVE and isinstance(user, str) and isinstance(op_id, str):
        return user, op_id
    return None


async def _pending_runs(rt, *, fresh_only: bool):
    """Читаем только записи fas.run из PEL, без подтверждённой истории потока."""
    start = "-"
    page_size = 128
    while True:
        try:
            rows = await rt.redis.xpending_range(INTERACTIVE, CONSUMER_GROUP, start, "+", page_size)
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
    if not await _stale(rt, holder, require_heartbeat=True):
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
    return attempt == 0 or not await _stale(rt, holder, require_heartbeat=True, attempt=attempt)


async def _in_transfer(rt, user: str, op_id: str, waiting: set[str]) -> bool:
    """LPOP и бронь атомарны. После XADD held может исчезнуть до чтения воркером."""
    claim = await claimed_op(rt.redis, INTERACTIVE, user)
    queued = op_id in waiting
    if not queued and claim != op_id:
        return False
    if claim and claim != op_id and not await _live_lease_holder(rt, claim, pending=False):
        claim = None
    if claim and await held_op(rt.redis, INTERACTIVE, user) == claim:
        return True
    window = min(int(rt.settings.op_stale_sec * 1000), rt.settings.taskiq_idle_timeout_ms)
    async for fields, age_ms in unread_messages(rt.redis, INTERACTIVE):
        identity = _interactive_identity(fields)
        if not identity or identity[0] != user:
            continue
        holder = identity[1]
        if queued and holder != op_id and not await _stale(rt, holder, require_heartbeat=True):
            return True
        if holder == claim and age_ms < window:
            # При передаче старая операция получает новую запись в потоке.
            # При первичном submit и операция, и запись ещё молоды.
            age = await _created_age(rt, claim)
            return age is not None and age * 1000 >= window
    return False


async def _awaiting_delivery(rt, operation: dict, leased: set[str]) -> bool:
    payload = operation["payload"]
    user = payload.get("user_id")
    if not user or payload.get("queue") != INTERACTIVE or operation.get("run_attempt") != 0:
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
    async for owner, holder, fresh in _pending_runs(rt, fresh_only=op_id not in waiting):
        if owner != user:
            continue
        if holder == op_id:
            if fresh:
                return True
        elif op_id in waiting:
            if fresh and await _live_lease_holder(rt, holder):
                return True
            if not fresh and not await _stale(rt, holder, require_heartbeat=True):
                return True
    if op_id not in waiting:
        return False
    # За время проверки могли передать как сам запрос, так и его предшественника.
    remaining, _ = await _waiting(rt.redis, wait_key)
    return not waiting.issubset(remaining)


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

    from finance_analysis.application.service import _operation_problem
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
        if not await _stale(rt, op_id):
            continue
        if api_book_load(operation):
            try:
                terminal = await recover_load_terminal(rt.store, op_id)
                if terminal is None and not await _lease_live(rt, operation):
                    terminal = await claim_load_terminal(
                        rt.store, op_id, "failed", error=_operation_problem(Interrupted()),
                    )
                if terminal is not None:
                    await _finish(rt, op_id, None, **terminal)
                    closed += 1
            except (FasError, OSError, ValueError, TypeError):
                LOG.warning("не удалось восстановить исход загрузки %s", op_id, exc_info=True)
            continue
        payload = dict(operation.get("payload") or {})
        if await _lease_live(rt, operation) and not payload.get("stage"):
            continue
        if _resumable(operation):
            payload.setdefault("op_id", op_id)
            payload.setdefault("kind", operation.get("kind"))
            payload.setdefault("queue", payload.get("queue") or MAINTENANCE)
            payload.setdefault("user_id", (operation.get("actor") or {}).get("user_id"))
            if payload.get("queue") == INTERACTIVE:
                interactive.append(payload)
            else:
                await _kick(rt.broker, payload)
                resent += 1
            continue
        if payload.get("stage") and payload.get("queue") == INTERACTIVE and operation.get("run_attempt") == 0:
            # До run.started брокер продлевает аренду через XCLAIM, heartbeat ещё нет.
            # После начала исполнения аренда не заменяет heartbeat операции.
            if leases is None:
                leases = await _interactive_leases(rt)
            leased = leases.get(payload.get("user_id"), set())
            if await _awaiting_delivery(rt, operation, leased):
                continue
        if not payload.get("stage"):
            error = _operation_problem(Interrupted())
        else:
            error = {"code": "dependency_unavailable", "title": "Нет heartbeat операции"}
            if operation.get("kind") == "book.decisions":
                error.update(decision_orphan_evidence(operation))
        if await _finish(rt, op_id, None, "failed", stale_attempt=operation.get("run_attempt"), error=error):
            closed += 1
    resent += await _recover_interactive(rt, interactive)
    return {"resent": resent, "closed": closed}


def _awaiting_first_heartbeat(settings, attempt: int, events: list[dict]) -> bool:
    """Только run.started текущей попытки открывает окно. Progress его не продлевает."""
    window = min(settings.op_stale_sec, max(2 * settings.op_heartbeat_sec, 1))
    for event in reversed(events):
        if event.get("type") == "requeue" or is_terminal(event.get("status", "")):
            return False
        if event.get("type") == "run.started":
            age = _age(event.get("at"))
            return event.get("run_attempt") == attempt and age is not None and 0 <= age < window
    return False


async def _stale(
    rt, op_id: str, *, require_heartbeat: bool = False, attempt: int | None = None, events: list[dict] | None = None,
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
