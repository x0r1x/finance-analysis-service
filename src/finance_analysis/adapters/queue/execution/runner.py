"""Прогон операции в worker-е (§4.13.5, §4.14.4)."""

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

from finance_analysis.adapters.logging.context import (
    bind_payload,
    clear_contextvars,
)
from finance_analysis.adapters.queue import runtime as runtime_mod
from finance_analysis.adapters.queue.execution.isolation import run_isolated
from finance_analysis.adapters.queue.interactive.delivery import (
    finish,
    release_fair,
)
from finance_analysis.adapters.queue.names import (
    DLQ,
    INTERACTIVE,
    RUN_TASK,
)
from finance_analysis.adapters.queue.retry import full_jitter
from finance_analysis.adapters.queue.runtime import rt as _rt
from finance_analysis.application.operations import (
    append_event,
    is_terminal,
    read_op,
)
from finance_analysis.application.operations import (
    operation_problem as _operation_problem,
)
from finance_analysis.application.stage_registry import STAGE_CALLS
from finance_analysis.domain.kernel import FasError

LOG = logging.getLogger("fas.queue")
_DIAGNOSTIC_TTL_SEC = 86_400


async def _incr_expiring(redis, key: str, ttl: int = _DIAGNOSTIC_TTL_SEC) -> int:
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, ttl, nx=True)
        used, _expire = await pipe.execute()
    return int(used)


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
    LOG.error(
        "task_dlq",
        extra={
            "op_id": op_id,
            "queue": payload.get("queue"),
            "reason": reason,
        },
    )
    if op_id:
        await finish(
            rt, op_id, None, "failed", error={"code": "task_failed", "detail": reason}
        )
        await release_fair(rt, payload)


async def run_operation(payload: dict) -> dict:
    clear_contextvars()
    bind_payload(payload)
    started = time.perf_counter()
    LOG.info(
        "task_started",
        extra={
            "op_id": payload.get("op_id"),
            "job_id": payload.get("job_id"),
            "queue": payload.get("queue"),
            "stage": payload.get("stage"),
        },
    )
    try:
        result = await _run_operation(payload)
        LOG.info(
            "task_completed",
            extra={
                "op_id": payload.get("op_id"),
                "job_id": payload.get("job_id"),
                "queue": payload.get("queue"),
                "stage": payload.get("stage"),
                "status": result.get("status"),
                "duration_ms": int((time.perf_counter() - started) * 1000),
            },
        )
        return result
    finally:
        clear_contextvars()


async def _run_operation(payload: dict) -> dict:
    rt = _rt()
    op_id = payload["op_id"]
    if await _cancelled(rt, op_id):
        await finish(rt, op_id, None, "cancelled")
        await release_fair(rt, payload)
        return {"status": "cancelled"}
    if payload.get("needs_book_lock") and payload.get("job_id"):
        async with rt.locks.try_lock(
            f"book:{payload['job_id']}", rt.settings.lock_ttl_ms
        ) as fence:
            if fence is None:
                await _reschedule(rt, payload)
                return {"status": "rescheduled"}
            return await _run_locked(rt, payload)
    return await _run_locked(rt, payload)


async def _run_locked(rt, payload: dict) -> dict:
    op_id = payload["op_id"]
    decision, attempt = await _begin_run(rt, op_id)
    if decision == "skip":
        LOG.warning(
            "task_skipped",
            extra={"op_id": op_id, "reason": "fresh_heartbeat_or_terminal"},
        )
        return {"status": "skipped"}
    stop = asyncio.Event()
    beater = asyncio.create_task(_beat(rt, op_id, attempt, stop))
    terminal = decision == "poison"
    try:
        if decision == "poison":
            await _dlq(rt, op_id, "poison_task", payload)
            LOG.error(
                "task_dlq",
                extra={
                    "op_id": op_id,
                    "queue": payload.get("queue"),
                    "reason": "poison_task",
                },
            )
            await finish(
                rt,
                op_id,
                attempt,
                "failed",
                error={
                    "code": "poison_task",
                    "title": "Задача исчерпала попытки",
                    "status": 500,
                },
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
        if not isinstance(status, str) or not is_terminal(status):
            status = "succeeded" if result.get("ok", True) else "failed"
        error = result.get("error")
        if status == "failed" and isinstance(error, dict):
            await finish(rt, op_id, attempt, status, error=error)
        elif status == "succeeded" and "result" in result:
            await finish(rt, op_id, attempt, status, result=result["result"])
        else:
            await finish(rt, op_id, attempt, status, result=result)
        terminal = True
        return result
    finally:
        stop.set()
        beater.cancel()
        with suppress(asyncio.CancelledError):
            await beater
        await rt.redis.delete(f"fas:op:{op_id}:hb")
        if terminal:
            await release_fair(rt, payload)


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
    await append_event(
        rt.store,
        op_id,
        {"type": "run.started", "status": "running", "run_attempt": attempt},
    )
    return "run", attempt


async def _beat(rt, op_id: str, attempt: int, stop: asyncio.Event) -> None:
    interval = rt.settings.op_heartbeat_sec
    ttl = max(int(interval * 2), 1)
    key = f"fas:op:{op_id}:hb"
    while not stop.is_set():
        with suppress(redis_async.RedisError):
            await rt.redis.set(key, f"{attempt}:{time.time()}", ex=ttl)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            continue


async def _stage(rt, payload: dict, attempt: int) -> dict:
    if not payload.get("stage"):
        # Повтор без шага не выполняет работу. Проверка зависших операций
        # раньше ставила такую задачу снова, и этот возврат записывал
        # незавершённую загрузку как успех.
        from finance_analysis.domain.kernel import Interrupted

        return {
            "ok": False,
            "status": "failed",
            "error": _operation_problem(Interrupted()),
        }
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

    service = await runtime_mod.current_worker_service()
    handler = service.stages[name]
    call = dict(args)
    call["op_id"] = op_id
    try:
        value = await handler(**call)
    except Exception as exc:
        problem = _operation_problem(exc)
        LOG.exception(
            "task_stage_failed",
            extra={
                "op_id": op_id,
                "job_id": args.get("job_id"),
                "stage": name,
                "error_code": problem.get("code"),
            },
        )
        return {"ok": False, "status": "failed", "error": problem}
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


async def _dlq(rt, op_id: str, reason: str, payload: dict) -> None:
    await rt.redis.xadd(
        DLQ,
        {
            "op_id": op_id,
            "reason": reason,
            "payload": json.dumps(payload, ensure_ascii=False),
        },
        maxlen=rt.settings.taskiq_stream_maxlen,
        approximate=True,
    )


async def _reschedule(rt, payload: dict) -> None:
    delay = full_jitter(
        rt.settings.task_retry_base_sec, rt.settings.task_retry_max_delay_sec, 1
    )
    LOG.warning(
        "task_rescheduled",
        extra={
            "op_id": payload.get("op_id"),
            "job_id": payload.get("job_id"),
            "queue": payload.get("queue"),
            "delay_ms": int(delay * 1000),
            "reason": "book_lock",
        },
    )
    when = datetime.now(UTC) + timedelta(seconds=delay)
    kicker: AsyncKicker = AsyncKicker(RUN_TASK, rt.broker, {}).with_labels(
        queue_name=payload.get("queue") or INTERACTIVE
    )
    await kicker.schedule_by_time(rt.schedule, when, payload)
