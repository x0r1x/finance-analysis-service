"""Замок и heartbeat не пересекаются с отпусканием, счётчики имеют TTL."""

import asyncio

import pytest
import redis.asyncio as redis_async

from finance_analysis.adapters.queue.execution import runner as tasks
from finance_analysis.adapters.queue.interactive import delivery as delivery_tasks
from finance_analysis.adapters.redis import locks as redis_locks
from finance_analysis.domain.book import Actor
from finance_analysis.domain.kernel import DependencyUnavailable, RequestInProgress


async def test_lock_releases_only_after_the_renew_task(redis_runtime, monkeypatch):
    created: list[asyncio.Task] = []
    real_create = redis_locks.asyncio.create_task
    real_evalsha = redis_runtime.redis.evalsha

    def create(coro, **kwargs):
        task = real_create(coro, **kwargs)
        created.append(task)
        return task

    async def evalsha(sha, numkeys, *args):
        assert created and created[-1].done()
        return await real_evalsha(sha, numkeys, *args)

    monkeypatch.setattr(redis_locks.asyncio, "create_task", create)
    monkeypatch.setattr(redis_runtime.redis, "evalsha", evalsha)
    async with redis_runtime.lock("book", 60_000) as fence:
        assert fence.fence >= 1
    assert not await redis_runtime.held("book")


async def test_try_lock_releases_only_after_the_renew_task(redis_runtime, monkeypatch):
    created: list[asyncio.Task] = []
    real_create = redis_locks.asyncio.create_task
    real_evalsha = redis_runtime.redis.evalsha

    def create(coro, **kwargs):
        task = real_create(coro, **kwargs)
        created.append(task)
        return task

    async def evalsha(sha, numkeys, *args):
        assert created and created[-1].done()
        return await real_evalsha(sha, numkeys, *args)

    monkeypatch.setattr(redis_locks.asyncio, "create_task", create)
    monkeypatch.setattr(redis_runtime.redis, "evalsha", evalsha)
    async with redis_runtime.try_lock("book", 60_000) as fence:
        assert fence is not None
    assert not await redis_runtime.held("book")


async def test_fence_failure_still_raises_when_release_fails(
    redis_runtime, monkeypatch
):
    real_incr = redis_runtime.redis.incr

    async def incr(key):
        if str(key).startswith("fas:fence:"):
            raise redis_async.RedisError("fence")
        return await real_incr(key)

    async def evalsha(*_args):
        raise redis_async.RedisError("release")

    monkeypatch.setattr(redis_runtime.redis, "incr", incr)
    monkeypatch.setattr(redis_runtime.redis, "evalsha", evalsha)
    with pytest.raises(DependencyUnavailable):
        async with redis_runtime.lock("book", 1_000):
            pass


async def test_run_locked_deletes_heartbeat_after_the_beater(
    redis_runtime, monkeypatch
):
    created: list[asyncio.Task] = []
    real_create = tasks.asyncio.create_task
    real_delete = redis_runtime.redis.delete

    def create(coro, **kwargs):
        task = real_create(coro, **kwargs)
        created.append(task)
        return task

    async def delete(key, *args):
        if str(key).endswith(":hb"):
            assert created and created[-1].done()
        return await real_delete(key, *args)

    async def missing(*_args, **_kwargs):
        raise OSError("missing")

    async def ok(*_args, **_kwargs):
        return {"ok": True, "status": "succeeded"}

    monkeypatch.setattr(tasks.asyncio, "create_task", create)
    monkeypatch.setattr(tasks, "read_op", missing)
    monkeypatch.setattr(delivery_tasks, "read_op", missing)
    monkeypatch.setattr(tasks, "append_event", ok)
    monkeypatch.setattr(delivery_tasks, "append_event", ok)
    monkeypatch.setattr(tasks, "_stage", ok)
    monkeypatch.setattr(tasks, "release_fair", ok)
    monkeypatch.setattr(redis_runtime.redis, "delete", delete)
    rt = type(
        "Rt",
        (),
        {
            "redis": redis_runtime.redis,
            "settings": redis_runtime.settings,
            "store": object(),
        },
    )()
    await tasks._run_locked(rt, {"op_id": "01HB", "stage": "sleep"})
    assert await redis_runtime.redis.get("fas:op:01HB:hb") is None


async def test_beat_continues_after_a_redis_error():
    calls = 0
    stop = asyncio.Event()

    async def set_key(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise redis_async.RedisError("down")
        stop.set()
        return True

    rt = type("Rt", (), {})()
    rt.redis = type("Redis", (), {"set": set_key})()
    rt.settings = type("Settings", (), {"op_heartbeat_sec": 0.01})()
    await tasks._beat(rt, "01HB", 1, stop)
    assert calls >= 2


async def test_attempt_and_diagnostic_counters_keep_ttl(redis_runtime, monkeypatch):
    async def missing(*_args, **_kwargs):
        raise OSError("missing")

    async def ok(*_args, **_kwargs):
        return {}

    monkeypatch.setattr(tasks, "read_op", missing)
    monkeypatch.setattr(tasks, "append_event", ok)
    rt = type(
        "Rt",
        (),
        {
            "redis": redis_runtime.redis,
            "settings": redis_runtime.settings,
            "store": object(),
        },
    )()
    op = "01TTL"
    await tasks._begin_run(rt, op)
    attempt = f"fas:op:{op}:attempt"
    first = await redis_runtime.redis.ttl(attempt)
    await asyncio.sleep(1.1)
    await tasks._begin_run(rt, op)
    second = await redis_runtime.redis.ttl(attempt)
    assert 0 < second < first
    await tasks._stage(rt, {"op_id": op, "stage": "once"}, 1)
    await tasks._sleep(rt, op, 1, 0)
    assert await redis_runtime.redis.ttl(f"fas:commit:{op}") > 0
    assert await redis_runtime.redis.ttl(f"fas:exec:{op}") > 0


async def test_marker_and_start_keys_expire_and_do_not_refresh(redis_runtime):
    rt = type(
        "Rt",
        (),
        {
            "redis": redis_runtime.redis,
            "settings": redis_runtime.settings,
            "store": object(),
        },
    )()
    op = "01MARK"
    payload = {"op_id": op, "stage": "marker", "stage_args": {"seconds": 0}}
    await tasks._stage(rt, payload, 1)
    marker = f"fas:marker:{op}"
    start = f"fas:start:{op}"
    first_marker = await redis_runtime.redis.ttl(marker)
    first_start = await redis_runtime.redis.ttl(start)
    await asyncio.sleep(1.1)
    await tasks._stage(rt, payload, 1)
    assert 0 < await redis_runtime.redis.ttl(marker) < first_marker
    assert 0 < await redis_runtime.redis.ttl(start) < first_start
    assert await redis_runtime.redis.llen(start) == 2


async def test_idem_begin_stops_after_five_lost_races(redis_runtime, monkeypatch):
    sets = 0

    async def get(_key):
        return None

    async def set_nx(*_args, **_kwargs):
        nonlocal sets
        sets += 1
        return False

    monkeypatch.setattr(redis_runtime.redis, "get", get)
    monkeypatch.setattr(redis_runtime.redis, "set", set_nx)
    with pytest.raises(RequestInProgress):
        await redis_runtime.idem_begin(Actor(user_id="alex"), "POST", "/r", "k", b"{}")
    assert sets == 5
