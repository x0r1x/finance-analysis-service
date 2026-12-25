"""Слот fas:interactive отпускается, если держателя уже нет в потоке.

Фикстура — Redis контрактных тестов и локальное хранилище. Живой Redis
стека не используется.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from importlib.resources import files

import pytest
import redis.asyncio as redis_async
from redis.exceptions import ResponseError

from finance_analysis.adapters.queue import (
    CONSUMER_GROUP,
    INTERACTIVE,
    TaskiqJobs,
    WorkerRuntime,
    complete,
    fair_keys,
    holders_in_stream,
    reconcile_operations,
    release_if_holder_gone,
    run_operation,
    settle_open,
)
from finance_analysis.adapters.queue import delivery as tasks_mod
from finance_analysis.adapters.queue import jobs as jobs_mod
from finance_analysis.adapters.queue import runtime as runtime_mod
from finance_analysis.application import keys
from finance_analysis.application.operations import create_op, read_op
from finance_analysis.domain.book import Actor
from finance_analysis.domain.kernel import DependencyUnavailable, RateLimited

pytestmark = pytest.mark.asyncio


def _op_ids(rows) -> list[str]:
    found = []
    for _msg_id, fields in rows:
        data = fields.get(b"data", fields.get("data"))
        if isinstance(data, bytes):
            data = data.decode()
        body = json.loads(data)
        args = body.get("args") or []
        payload = args[0] if args else {}
        if isinstance(payload, dict) and payload.get("op_id"):
            found.append(payload["op_id"])
    return found


async def _backdate(store, op_id: str) -> None:
    key = keys.operation_key(op_id)
    body = json.loads(await store.get(key))
    body["created_at"] = "2020-01-01T00:00:00Z"
    await store.put(key, json.dumps(body).encode())


def _wait_ids(raw) -> list[str]:
    found = []
    for item in raw:
        text = item.decode() if isinstance(item, bytes) else item
        found.append(json.loads(text)["op_id"])
    return found


@asynccontextmanager
async def _bound(settings, redis_runtime):
    jobs = await TaskiqJobs.open(settings)
    await jobs.startup()
    runtime_mod.RUNTIME = WorkerRuntime(
        settings=settings,
        redis=jobs.redis,
        store=jobs.store,
        schedule=jobs.schedule,
        broker=jobs.brokers[INTERACTIVE],
        locks=redis_runtime,
        service_factory=lambda *a, **k: None,
    )
    try:
        yield jobs
    finally:
        runtime_mod.RUNTIME = None
        await jobs.shutdown()


async def _ratios(store, *, user: str = "anonymous") -> dict:
    operation = await create_op(
        store,
        "analysis",
        None,
        Actor(user_id=user),
        {
            "type": "ratios",
            "stage": "analysis.ratios",
            "queue": INTERACTIVE,
            "user_id": user,
        },
    )
    await _backdate(store, operation["id"])
    return operation


async def _submit_once(jobs, actor: Actor) -> str:
    op = await jobs.submit(
        "probe", {"stage": "once", "idempotent": True}, queue=INTERACTIVE, actor=actor
    )
    return op["id"]


async def _run_next(redis, expected: str, *, cancelled: bool = False) -> None:
    rows = await redis.xreadgroup(CONSUMER_GROUP, "worker", {INTERACTIVE: ">"}, count=1)
    assert rows and _op_ids(rows[0][1]) == [expected]
    msg_id, fields = rows[0][1][0]
    try:
        result = await run_operation(json.loads(fields[b"data"])["args"][0])
        if cancelled:
            assert result["status"] == "cancelled"
            assert not await redis.exists(f"fas:commit:{expected}")
        else:
            assert result["status"] == "succeeded"
            assert result["commits"] == 1
    finally:
        await redis.xack(INTERACTIVE, CONSUMER_GROUP, msg_id)


async def test_handoff_counts_each_completion_once(settings, redis_runtime):
    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        actor = Actor(user_id="owner")
        count, wait = fair_keys(INTERACTIVE, actor.user_id)
        first = await _submit_once(jobs, actor)
        second = await _submit_once(jobs, actor)
        counts = [int(await redis.get(count))]
        for op_id in (first, second):
            await _run_next(redis, op_id)
            counts.append(int(await redis.get(count)))
        assert counts == [2, 1, 0]
        third = await _submit_once(jobs, actor)
        assert await redis.llen(wait) == 0
        await _run_next(redis, third)
        assert _op_ids(await redis.xrange(INTERACTIVE)) == [first, second, third]
        assert int(await redis.get(count)) == 0


@pytest.mark.parametrize("cancel", [True, False])
@pytest.mark.parametrize("arrives", ["before_handoff", "before_replay", "after_replay"])
async def test_handoff_replay_keeps_successors_slot(
    settings, redis_runtime, local_service, cancel, arrives
):
    """Повтор той же записи PEL не снимает допуск B и не отправляет C."""
    settings.user_max_queued = 3 if arrives == "before_handoff" else 2
    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        actor = Actor(user_id="Очередь-17")
        count, wait = fair_keys(INTERACTIVE, actor.user_id)
        first, second = [await _submit_once(jobs, actor) for _ in range(2)]
        third = await _submit_once(jobs, actor) if arrives == "before_handoff" else None
        if cancel:
            result = await local_service.ops.cancel_op(first, actor)
            assert result["status"] == "cancelled"
        rows = await redis.xreadgroup(CONSUMER_GROUP, "original", {INTERACTIVE: ">"})
        msg_id, fields = rows[0][1][0]
        result = await run_operation(json.loads(fields[b"data"])["args"][0])
        assert result["status"] == ("cancelled" if cancel else "succeeded")
        assert _op_ids(await redis.xrange(INTERACTIVE)) == [first, second]
        assert int(await redis.get(count)) == 1 + int(third is not None)
        if arrives == "before_replay":
            third = await _submit_once(jobs, actor)
            # Бронь отправки уже истекла. Допуск B действует до её завершения.
            await redis.pexpireat(f"fas:fair:kick:{INTERACTIVE}:{actor.user_id}", 1)

        reclaimed = await redis.xclaim(
            INTERACTIVE, CONSUMER_GROUP, "retry", 0, [msg_id]
        )
        assert _op_ids(reclaimed) == [first]
        replay = await run_operation(json.loads(reclaimed[0][1][b"data"])["args"][0])
        assert replay["status"] == ("cancelled" if cancel else "skipped")
        assert await redis.xack(INTERACTIVE, CONSUMER_GROUP, msg_id) == 1
        assert int(await redis.get(count)) == 1 + int(third is not None)
        if arrives == "after_replay":
            third = await _submit_once(jobs, actor)
        assert third is not None
        assert await holders_in_stream(redis, INTERACTIVE, actor.user_id) == 1
        assert _wait_ids(await redis.lrange(wait, 0, -1)) == [third]
        assert int(await redis.get(count)) == 2
        if settings.user_max_queued == 2:
            with pytest.raises(RateLimited):
                await _submit_once(jobs, actor)
        await _run_next(redis, second)
        await _run_next(redis, third)
        assert _op_ids(await redis.xrange(INTERACTIVE)) == [first, second, third]
        assert await redis.get(f"fas:commit:{first}") == (None if cancel else b"1")
        assert int(await redis.get(count)) == 0


async def test_handoff_replay_during_transfer(
    settings, redis_runtime, local_service, monkeypatch
):
    """Повтор A между LPOP(B) и XADD(B) не забирает C из wait."""
    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        actor = Actor(user_id="transfer")
        count, wait = fair_keys(INTERACTIVE, actor.user_id)
        first, second, third = [await _submit_once(jobs, actor) for _ in range(3)]
        await local_service.ops.cancel_op(first, actor)
        rows = await redis.xreadgroup(CONSUMER_GROUP, "original", {INTERACTIVE: ">"})
        msg_id, fields = rows[0][1][0]
        deliver = tasks_mod._deliver

        async def replay(rt, user, payload):
            assert payload["op_id"] == second
            monkeypatch.setattr(tasks_mod, "_deliver", deliver)
            claimed = await redis.xclaim(
                INTERACTIVE, CONSUMER_GROUP, "retry", 0, [msg_id]
            )
            await run_operation(json.loads(claimed[0][1][b"data"])["args"][0])
            assert _wait_ids(await redis.lrange(wait, 0, -1)) == [third]
            assert int(await redis.get(count)) == 2
            return await deliver(rt, user, payload)

        monkeypatch.setattr(tasks_mod, "_deliver", replay)
        await run_operation(json.loads(fields[b"data"])["args"][0])
        await redis.xack(INTERACTIVE, CONSUMER_GROUP, msg_id)
        await _run_next(redis, second)
        await _run_next(redis, third)
        assert int(await redis.get(count)) == 0


async def test_handoff_replay_preserves_open_admission(
    settings, redis_runtime, local_service, monkeypatch
):
    """A закончилась между admit(B) и RPUSH(B). Повтор A не расходует допуск B."""
    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        actor = Actor(user_id="delayed")
        count, _ = fair_keys(INTERACTIVE, actor.user_id)
        first = await _submit_once(jobs, actor)
        await local_service.ops.cancel_op(first, actor)
        rows = await redis.xreadgroup(CONSUMER_GROUP, "original", {INTERACTIVE: ">"})
        msg_id, fields = rows[0][1][0]
        push = jobs_mod.fairness.push_waiting

        async def delayed(*args):
            await run_operation(json.loads(fields[b"data"])["args"][0])
            claimed = await redis.xclaim(
                INTERACTIVE, CONSUMER_GROUP, "retry", 0, [msg_id]
            )
            await run_operation(json.loads(claimed[0][1][b"data"])["args"][0])
            await redis.xack(INTERACTIVE, CONSUMER_GROUP, msg_id)
            assert int(await redis.get(count)) == 1
            await push(*args)

        monkeypatch.setattr(jobs_mod.fairness, "push_waiting", delayed)
        second = await _submit_once(jobs, actor)
        await _backdate(jobs.store, second)
        await reconcile_operations()
        await _run_next(redis, second)
        assert int(await redis.get(count)) == 0


@pytest.mark.parametrize("cancel", [True, False])
@pytest.mark.parametrize("lost_third", [False, True])
async def test_recover_interrupted_handoff(
    settings, redis_runtime, local_service, monkeypatch, cancel, lost_third
):
    """Между LPOP и XADD процесс погиб. Отмена не должна оставить вечный held."""
    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        actor = Actor(user_id="handoff")
        count, wait = fair_keys(INTERACTIVE, actor.user_id)
        first, second = [await _submit_once(jobs, actor) for _ in range(2)]
        if lost_third:
            saved = []

            async def before_push(_redis, _queue, _user, payload):
                saved.append(payload["op_id"])
                raise redis_async.ConnectionError("before RPUSH")

            with monkeypatch.context() as patch:
                patch.setattr(jobs_mod.fairness, "push_waiting", before_push)
                with pytest.raises(redis_async.ConnectionError, match="before RPUSH"):
                    await _submit_once(jobs, actor)
            (third,) = saved
            assert (await read_op(jobs.store, third))["status"] == "running"
        else:
            third = await _submit_once(jobs, actor)
        other = await _submit_once(jobs, Actor(user_id="other"))
        for op_id in (second, third):
            await _backdate(jobs.store, op_id)
        interrupted = {}

        async def crash(_rt, _user, payload):
            assert payload["op_id"] == second
            interrupted.update(payload)
            raise RuntimeError("before XADD")

        with monkeypatch.context() as patch:
            patch.setattr(tasks_mod, "_deliver", crash)
            with pytest.raises(RuntimeError, match="before XADD"):
                await _run_next(redis, first)
        assert (await read_op(jobs.store, first))["status"] == "succeeded"
        held = f"fas:fair:held:{INTERACTIVE}:{actor.user_id}"
        assert _text(await redis.get(held)) == second
        waiting = [] if lost_third else [third]
        assert _wait_ids(await redis.lrange(wait, 0, -1)) == waiting
        assert await holders_in_stream(redis, INTERACTIVE, actor.user_id) == 0
        if cancel:
            result = await local_service.ops.cancel_op(second, actor)
            assert result["status"] == "cancelled"
        await _run_next(redis, other)
        for _ in range(3):
            await reconcile_operations()
        expected = [first, other] + ([] if cancel else [second])
        if not cancel:
            await _run_next(redis, second)
        assert _op_ids(await redis.xrange(INTERACTIVE)) == [*expected, third]
        if lost_third:
            fourth = await _submit_once(jobs, actor)
            assert _wait_ids(await redis.lrange(wait, 0, -1)) == [fourth]
        # Позднее продолжение прежней передачи не может вернуть B в поток.
        assert not await tasks_mod._deliver(
            runtime_mod.RUNTIME, actor.user_id, interrupted
        )
        await _run_next(redis, third)
        assert (await read_op(jobs.store, third))["status"] == "succeeded"
        if lost_third:
            assert _op_ids(await redis.xrange(INTERACTIVE)) == [
                *expected,
                third,
                fourth,
            ]
            await _run_next(redis, fourth)
        assert await redis.get(f"fas:commit:{first}") == b"1"
        assert await redis.get(f"fas:commit:{second}") == (None if cancel else b"1")
        assert int(await redis.get(count)) == 0
        assert await redis.llen(wait) == 0


@pytest.mark.parametrize("cancel", [True, False])
async def test_live_handoff_keeps_exclusive_delivery(
    settings, redis_runtime, local_service, monkeypatch, cancel
):
    """Сверка во время XADD не перехватывает живую бронь отправителя."""
    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        actor = Actor(user_id="sender")
        count, wait = fair_keys(INTERACTIVE, actor.user_id)
        first, second, third = [await _submit_once(jobs, actor) for _ in range(3)]
        for op_id in (second, third):
            await _backdate(jobs.store, op_id)
        rows = await redis.xreadgroup(CONSUMER_GROUP, "worker", {INTERACTIVE: ">"})
        msg_id, fields = rows[0][1][0]
        real_kick = tasks_mod._kick

        async def while_sending(broker, payload):
            assert payload["op_id"] == second
            monkeypatch.setattr(tasks_mod, "_kick", real_kick)
            # A завершена. Проверяем защиту отправителя независимо от PEL.
            await redis.xack(INTERACTIVE, CONSUMER_GROUP, msg_id)
            if cancel:
                await local_service.ops.cancel_op(second, actor)
            assert await reconcile_operations() == {"resent": 0, "closed": 0}
            assert _op_ids(await redis.xrange(INTERACTIVE)) == [first]
            await real_kick(broker, payload)

        monkeypatch.setattr(tasks_mod, "_kick", while_sending)
        await run_operation(json.loads(fields[b"data"])["args"][0])
        assert _op_ids(await redis.xrange(INTERACTIVE)) == [first, second]
        assert _wait_ids(await redis.lrange(wait, 0, -1)) == [third]
        await _run_next(redis, second, cancelled=cancel)
        await _run_next(redis, third)
        assert int(await redis.get(count)) == 0


async def test_dead_holder_releases_slot_and_kicks_wait_once(settings, redis_runtime):
    """Держатель слота умер до _release_fair: wait кикается один раз.

    У anonymous счётчик уже 2, поток пуст, heartbeat нет. Новый submit
    типа ratios не делает kiq: payload лежит в wait, операция running,
    progress 0. Смерть держателя — сверка видит операцию без heartbeat
    и старше окна зависания, а сообщения в потоке нет. После неё ожидающий
    payload кикается один раз, занятость падает, и следующий первый слот
    снова идёт в поток.
    """

    jobs = await TaskiqJobs.open(settings)
    await jobs.startup()
    redis = jobs.redis
    count_key, wait_key = fair_keys(INTERACTIVE, "anonymous")
    await redis.set(count_key, 2)
    runtime_mod.RUNTIME = WorkerRuntime(
        settings=settings,
        redis=redis,
        store=jobs.store,
        schedule=jobs.schedule,
        broker=jobs.brokers[INTERACTIVE],
        locks=redis_runtime,
        service_factory=lambda *a, **k: None,
    )
    try:
        assert await redis.xlen(INTERACTIVE) == 0
        assert await redis.keys("fas:op:*:hb") == []

        operation = await jobs.submit(
            "analysis",
            {"type": "ratios", "stage": "analysis.ratios"},
            queue=INTERACTIVE,
            actor=Actor(),
        )
        assert operation["status"] == "running"
        assert operation["progress"] == 0
        assert await redis.xlen(INTERACTIVE) == 0
        waiting = await redis.lrange(wait_key, 0, -1)
        assert len(waiting) == 1
        parked = json.loads(waiting[0])
        assert parked["op_id"] == operation["id"]
        assert parked["type"] == "ratios"
        assert int(await redis.get(count_key)) == 3

        await _backdate(jobs.store, operation["id"])
        await reconcile_operations()

        rows = await redis.xrange(INTERACTIVE)
        assert _op_ids(rows) == [operation["id"]]
        assert await redis.llen(wait_key) == 0
        assert int(await redis.get(count_key)) == 1
        current = await read_op(jobs.store, operation["id"])
        assert current["status"] == "running"
        assert current["progress"] == 0

        await reconcile_operations()
        assert _op_ids(await redis.xrange(INTERACTIVE)) == [operation["id"]]

        assert await complete(redis, INTERACTIVE, "anonymous") is None
        assert int(await redis.get(count_key)) == 0

        nxt = await jobs.submit(
            "analysis",
            {"type": "ratios", "stage": "analysis.ratios"},
            queue=INTERACTIVE,
            actor=Actor(),
        )
        assert _op_ids(await redis.xrange(INTERACTIVE)) == [operation["id"], nxt["id"]]
        assert await redis.llen(wait_key) == 0
        assert nxt["status"] == "running"
        assert nxt["progress"] == 0
    finally:
        runtime_mod.RUNTIME = None
        await jobs.shutdown()


async def test_concurrent_reconcile_kicks_the_waiter_once(settings, redis_runtime):
    """Две сверки сразу не уменьшают счётчик дважды и не кикают payload дважды."""

    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        count_key, wait_key = fair_keys(INTERACTIVE, "anonymous")
        await redis.set(count_key, 2)
        operation = await jobs.submit(
            "analysis",
            {"type": "ratios", "stage": "analysis.ratios"},
            queue=INTERACTIVE,
            actor=Actor(),
        )
        await _backdate(jobs.store, operation["id"])
        arrived: set[int] = set()
        both = asyncio.Event()
        real_xlen = redis.xlen

        async def xlen(key):
            result = await real_xlen(key)
            if key == INTERACTIVE:
                arrived.add(id(asyncio.current_task()))
                if len(arrived) >= 2:
                    both.set()
                else:
                    await both.wait()
            return result

        redis.xlen = xlen
        await asyncio.gather(reconcile_operations(), reconcile_operations())
        redis.xlen = real_xlen
        assert _op_ids(await redis.xrange(INTERACTIVE)) == [operation["id"]]
        assert await redis.llen(wait_key) == 0
        assert int(await redis.get(count_key)) == 1


async def test_two_recoverable_payloads_keep_the_second_in_wait(
    settings, redis_runtime
):
    """Два восстанавливаемых payload одного пользователя: в потоке один, второй в wait."""

    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        count_key, wait_key = fair_keys(INTERACTIVE, "anonymous")
        first = await _ratios(jobs.store)
        second = await _ratios(jobs.store)
        await redis.set(count_key, 2)
        report = await reconcile_operations()
        streamed = _op_ids(await redis.xrange(INTERACTIVE))
        assert report == {"resent": 1, "closed": 0}
        waiting = _wait_ids(await redis.lrange(wait_key, 0, -1))
        assert len(streamed) == 1
        assert len(waiting) == 1
        assert set(streamed + waiting) == {first["id"], second["id"]}
        assert int(await redis.get(count_key)) == 2
        assert (await read_op(jobs.store, first["id"]))["status"] == "running"
        assert (await read_op(jobs.store, second["id"]))["status"] == "running"


async def test_submit_and_release_do_not_drop_the_new_slot(settings, redis_runtime):
    """Submit и отпуск слота не разрывают INCR и запись в wait."""

    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        count_key, wait_key = fair_keys(INTERACTIVE, "anonymous")
        await redis.set(count_key, 2)
        admitted = asyncio.Event()
        released = asyncio.Event()
        admit = (
            files("finance_analysis.adapters.queue")
            .joinpath("lua", "admit.lua")
            .read_text(encoding="utf-8")
        )
        admit_sha = hashlib.sha1(admit.encode()).hexdigest()
        real_evalsha = redis.evalsha

        async def evalsha_and_pause(script_sha, numkeys, *args):
            result = await real_evalsha(script_sha, numkeys, *args)
            if script_sha == admit_sha:
                admitted.set()
                await released.wait()
            return result

        redis.evalsha = evalsha_and_pause

        async def release():
            await admitted.wait()
            await release_if_holder_gone(redis, INTERACTIVE, "anonymous")
            released.set()

        operation, _none = await asyncio.gather(
            jobs.submit(
                "analysis",
                {"type": "ratios", "stage": "analysis.ratios"},
                queue=INTERACTIVE,
                actor=Actor(),
            ),
            release(),
        )
        redis.evalsha = real_evalsha
        streamed = _op_ids(await redis.xrange(INTERACTIVE))
        waiting = _wait_ids(await redis.lrange(wait_key, 0, -1))
        assert streamed.count(operation["id"]) + waiting.count(operation["id"]) == 1
        holders = await holders_in_stream(redis, INTERACTIVE, "anonymous")
        assert int(await redis.get(count_key) or 0) == holders + len(waiting)

        await _backdate(jobs.store, operation["id"])
        await reconcile_operations()
        assert _op_ids(await redis.xrange(INTERACTIVE)) == [operation["id"]]
        assert await redis.llen(wait_key) == 0
        assert int(await redis.get(count_key)) == 1


async def test_delivered_op_is_not_kicked_again(settings, redis_runtime):
    """Повтор сверки не ставит вторую копию уже доставленного сообщения."""

    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        count_key, wait_key = fair_keys(INTERACTIVE, "anonymous")
        await redis.set(count_key, 2)
        operation = await jobs.submit(
            "analysis",
            {"type": "ratios", "stage": "analysis.ratios"},
            queue=INTERACTIVE,
            actor=Actor(),
        )
        await _backdate(jobs.store, operation["id"])
        await reconcile_operations()
        body = {
            "op_id": operation["id"],
            "type": "ratios",
            "stage": "analysis.ratios",
            "queue": INTERACTIVE,
            "user_id": "anonymous",
            "kind": "analysis",
        }
        await redis.rpush(wait_key, json.dumps(body))
        await reconcile_operations()
        assert _op_ids(await redis.xrange(INTERACTIVE)) == [operation["id"]]
        assert operation["id"] not in _wait_ids(await redis.lrange(wait_key, 0, -1))
        assert int(await redis.get(count_key)) == 1


async def test_missing_consumer_group_does_not_pin_every_message(
    settings, redis_runtime
):
    """Нет группы потребителей: старые записи не держат слот, группа восстанавливается."""

    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        count_key, wait_key = fair_keys(INTERACTIVE, "anonymous")
        operation = await _ratios(jobs.store)
        body = {
            "op_id": operation["id"],
            "type": "ratios",
            "stage": "analysis.ratios",
            "queue": INTERACTIVE,
            "user_id": "anonymous",
            "kind": "analysis",
        }
        await redis.rpush(wait_key, json.dumps(body))
        await redis.set(count_key, 3)
        stale = {"op_id": "other-holder", "user_id": "anonymous", "queue": INTERACTIVE}
        await redis.xadd(INTERACTIVE, {b"data": json.dumps({"args": [stale]}).encode()})
        await redis.xgroup_destroy(INTERACTIVE, CONSUMER_GROUP)
        assert await holders_in_stream(redis, INTERACTIVE, "anonymous") == 0
        await reconcile_operations()
        assert _op_ids(await redis.xrange(INTERACTIVE)).count(operation["id"]) == 1
        assert await redis.llen(wait_key) == 0
        assert int(await redis.get(count_key)) == 1
        groups = await redis.xinfo_groups(INTERACTIVE)
        names = []
        for row in groups:
            if isinstance(row, dict):
                names.append(row.get("name", row.get(b"name")))
            else:
                paired = dict(zip(row[0::2], row[1::2], strict=False))
                names.append(paired.get("name", paired.get(b"name")))
        assert CONSUMER_GROUP in {
            item.decode() if isinstance(item, bytes) else item for item in names
        }


async def test_missing_consumer_group_errors_when_it_cannot_be_created(
    settings, redis_runtime
):
    """Группу не восстановить — это ошибка, а не курсор 0-0."""

    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        await redis.xadd(INTERACTIVE, {b"data": b"{}"})
        await redis.xgroup_destroy(INTERACTIVE, CONSUMER_GROUP)

        async def _fail_create(*_args, **_kwargs):
            raise ResponseError("BUSY something else")

        redis.xgroup_create = _fail_create
        with pytest.raises(DependencyUnavailable):
            await holders_in_stream(redis, INTERACTIVE, "anonymous")


def _text(value) -> str:
    if isinstance(value, bytes):
        return value.decode()
    return str(value)


async def test_publish_crash_open_is_recovered_with_the_op(settings, redis_runtime):
    """Ошибка publish не оставляет вечный open: допуск привязан к op_id и снимается сверкой."""

    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        count_key, _wait_key = fair_keys(INTERACTIVE, "anonymous")
        open_key = f"fas:fair:open:{INTERACTIVE}:anonymous"
        ops_key = f"fas:fair:open-ops:{INTERACTIVE}:anonymous"
        captured: list[str] = []

        async def boom(channel, _message):
            text = channel.decode() if isinstance(channel, bytes) else str(channel)
            captured.append(text.removeprefix("fas:op:"))
            raise redis_async.RedisError("publish died")

        async def settle_died(*_args, **_kwargs):
            return None

        redis.publish = boom
        real_settle = jobs_mod.fairness.settle_open
        jobs_mod.fairness.settle_open = settle_died
        try:
            with pytest.raises(DependencyUnavailable):
                await jobs.submit(
                    "analysis",
                    {"type": "ratios", "stage": "analysis.ratios"},
                    queue=INTERACTIVE,
                    actor=Actor(),
                )
        finally:
            jobs_mod.fairness.settle_open = real_settle
        op_id = captured[0]
        assert await redis.sismember(ops_key, op_id)
        assert int(await redis.get(open_key) or 0) == 1
        await _backdate(jobs.store, op_id)
        await reconcile_operations()
        assert int(await redis.get(open_key) or 0) == 0
        assert not await redis.sismember(ops_key, op_id)
        assert _op_ids(await redis.xrange(INTERACTIVE)) == [op_id]
        assert int(await redis.get(count_key) or 0) == 1


async def test_complete_claims_op_and_failed_kick_is_recovered(settings, redis_runtime):
    """complete резервирует op_id. Сбой _kick не оставляет held и не кикает второй раз."""

    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        count_key, wait_key = fair_keys(INTERACTIVE, "anonymous")
        operation = await _ratios(jobs.store)
        body = {
            "op_id": operation["id"],
            "type": "ratios",
            "stage": "analysis.ratios",
            "queue": INTERACTIVE,
            "user_id": "anonymous",
            "kind": "analysis",
        }
        await redis.set(count_key, 1)
        await redis.rpush(wait_key, json.dumps(body))
        nxt = await complete(redis, INTERACTIVE, "anonymous")
        assert nxt["op_id"] == operation["id"]
        assert (
            _text(await redis.get(f"fas:fair:kick:{INTERACTIVE}:anonymous"))
            == operation["id"]
        )
        real_kick = tasks_mod._kick

        async def boom(_broker, _payload):
            raise redis_async.RedisError("kick died")

        tasks_mod._kick = boom
        try:
            with pytest.raises(redis_async.RedisError):
                await tasks_mod._deliver(runtime_mod.RUNTIME, "anonymous", nxt)
        finally:
            tasks_mod._kick = real_kick
        await reconcile_operations()
        assert _op_ids(await redis.xrange(INTERACTIVE)) == [operation["id"]]
        await reconcile_operations()
        assert _op_ids(await redis.xrange(INTERACTIVE)) == [operation["id"]]
        assert int(await redis.get(f"fas:fair:held:{INTERACTIVE}:anonymous") or 0) == 0


async def test_two_recovers_share_one_lost_without_duplicates(settings, redis_runtime):
    """Два _recover_user видят один lost. Это не waiter из test_concurrent_reconcile.

    Резерв op_id стоит до _kick. Кикает один процесс, в wait нет второй копии.
    Вторая сверка читает ожидание только после кика первой.
    """

    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        count_key, wait_key = fair_keys(INTERACTIVE, "anonymous")
        first = await _ratios(jobs.store)
        second = await _ratios(jobs.store)
        await redis.set(count_key, 2)
        assert await redis.llen(wait_key) == 0
        arrived: set[int] = set()
        both = asyncio.Event()
        real_xlen = redis.xlen
        real_lrange = redis.lrange
        kicks: list[tuple[str, str]] = []
        real_kick = tasks_mod._kick
        kicked = asyncio.Event()
        wait_reads = 0

        async def xlen(key):
            result = await real_xlen(key)
            if key == INTERACTIVE:
                arrived.add(id(asyncio.current_task()))
                if len(arrived) >= 2:
                    both.set()
                else:
                    await both.wait()
            return result

        async def lrange(key, start, stop):
            nonlocal wait_reads
            if key == wait_key:
                wait_reads += 1
                if wait_reads >= 2:
                    await kicked.wait()
            return await real_lrange(key, start, stop)

        async def spy(broker, payload):
            claim = await redis.get(f"fas:fair:kick:{INTERACTIVE}:anonymous")
            kicks.append((payload["op_id"], _text(claim)))
            await real_kick(broker, payload)
            kicked.set()

        redis.xlen = xlen
        redis.lrange = lrange
        tasks_mod._kick = spy
        try:
            await asyncio.gather(reconcile_operations(), reconcile_operations())
        finally:
            redis.xlen = real_xlen
            redis.lrange = real_lrange
            tasks_mod._kick = real_kick
        streamed = _op_ids(await redis.xrange(INTERACTIVE))
        waiting = _wait_ids(await redis.lrange(wait_key, 0, -1))
        assert len(kicks) == 1
        assert kicks[0][0] == kicks[0][1]
        assert len(streamed) == 1
        assert len(waiting) == 1
        assert streamed.count(streamed[0]) == 1
        assert waiting.count(waiting[0]) == 1
        assert set(streamed + waiting) == {first["id"], second["id"]}
        assert int(await redis.get(count_key) or 0) == 2


def _stream_message(op_id: str) -> dict[bytes, bytes]:
    body = {
        "op_id": op_id,
        "user_id": "anonymous",
        "queue": INTERACTIVE,
        "type": "ratios",
    }
    return {b"data": json.dumps({"args": [body]}).encode()}


async def test_held_reservation_is_the_op_not_another_holder(settings, redis_runtime):
    """A в потоке не снимает резерв B. Резерв — op_id, он жив, пока B не в потоке."""

    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        count_key, wait_key = fair_keys(INTERACTIVE, "anonymous")
        holder = await _ratios(jobs.store)
        reserved = await _ratios(jobs.store)
        body = {
            "op_id": reserved["id"],
            "type": "ratios",
            "stage": "analysis.ratios",
            "queue": INTERACTIVE,
            "user_id": "anonymous",
            "kind": "analysis",
        }
        await redis.set(count_key, 2)
        await redis.rpush(wait_key, json.dumps(body))
        await redis.xadd(INTERACTIVE, _stream_message(holder["id"]))
        nxt = await complete(redis, INTERACTIVE, "anonymous")
        assert nxt["op_id"] == reserved["id"]
        held_key = f"fas:fair:held:{INTERACTIVE}:anonymous"
        assert _text(await redis.get(held_key)) == reserved["id"]
        await release_if_holder_gone(
            redis, INTERACTIVE, "anonymous", covered={holder["id"]}
        )
        assert _text(await redis.get(held_key)) == reserved["id"]
        # A завершена, но до XACK ещё видна в потоке. Допуск остаётся только у B.
        assert int(await redis.get(count_key) or 0) == 1
        assert _op_ids(await redis.xrange(INTERACTIVE)) == [holder["id"]]
        await redis.xadd(INTERACTIVE, _stream_message(reserved["id"]))
        await release_if_holder_gone(
            redis,
            INTERACTIVE,
            "anonymous",
            covered={holder["id"], reserved["id"]},
        )
        assert int(await redis.get(held_key) or 0) == 0
        assert int(await redis.get(count_key) or 0) == 1


async def test_finished_claim_does_not_block_the_next_op(settings, redis_runtime):
    """Успешный _kick отпускает claim. Следующая операция того же пользователя ставится в поток."""

    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        count_key, wait_key = fair_keys(INTERACTIVE, "anonymous")
        first = await _ratios(jobs.store)
        second = await _ratios(jobs.store)
        bodies = [
            {
                "op_id": operation["id"],
                "type": "ratios",
                "stage": "analysis.ratios",
                "queue": INTERACTIVE,
                "user_id": "anonymous",
                "kind": "analysis",
            }
            for operation in (first, second)
        ]
        await redis.set(count_key, 2)
        for body in bodies:
            await redis.rpush(wait_key, json.dumps(body))
        popped = await complete(redis, INTERACTIVE, "anonymous")
        assert await tasks_mod._deliver(runtime_mod.RUNTIME, "anonymous", popped)
        popped = await complete(redis, INTERACTIVE, "anonymous")
        assert popped["op_id"] == second["id"]
        assert await tasks_mod._deliver(runtime_mod.RUNTIME, "anonymous", popped)
        assert _op_ids(await redis.xrange(INTERACTIVE)) == [first["id"], second["id"]]


async def test_crash_after_admit_before_create_op_is_recoverable(
    settings, redis_runtime
):
    """Падение между admit и create_op оставляет op_id в допуске, и сверка снимает слот."""

    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        count_key, _wait = fair_keys(INTERACTIVE, "anonymous")
        open_key = f"fas:fair:open:{INTERACTIVE}:anonymous"
        ops_key = f"fas:fair:open-ops:{INTERACTIVE}:anonymous"
        seen: list[set[str]] = []
        real_create = jobs_mod.create_op
        real_rollback = jobs_mod.fairness.rollback

        async def die(*_args, **_kwargs):
            members = await redis.smembers(ops_key)
            seen.append({_text(item) for item in members})
            raise RuntimeError("died before create_op")

        async def rollback_died(*_args, **_kwargs):
            return None

        jobs_mod.create_op = die
        jobs_mod.fairness.rollback = rollback_died
        try:
            with pytest.raises(RuntimeError, match="died before create_op"):
                await jobs.submit(
                    "analysis",
                    {"type": "ratios", "stage": "analysis.ratios"},
                    queue=INTERACTIVE,
                    actor=Actor(),
                )
        finally:
            jobs_mod.create_op = real_create
            jobs_mod.fairness.rollback = real_rollback
        assert seen and seen[0]
        op_id = next(iter(seen[0]))
        await release_if_holder_gone(redis, INTERACTIVE, "anonymous", resolving={op_id})
        assert int(await redis.get(open_key) or 0) == 0
        assert int(await redis.get(count_key) or 0) == 0
        assert not await redis.sismember(ops_key, op_id)
        await real_rollback(redis, INTERACTIVE, "anonymous", op_id)
        assert int(await redis.get(open_key) or 0) == 0
        assert int(await redis.get(count_key) or 0) == 0


async def test_settle_keeps_the_other_open_reservation(settings, redis_runtime):
    """Повторный settle уже снятого допуска не съедает открытый резерв другой операции."""

    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        open_key = f"fas:fair:open:{INTERACTIVE}:anonymous"
        ops_key = f"fas:fair:open-ops:{INTERACTIVE}:anonymous"
        count_key, _wait = fair_keys(INTERACTIVE, "anonymous")
        await redis.set(count_key, 2)
        await redis.set(open_key, 2)
        await redis.sadd(ops_key, "op-a", "op-b")
        await release_if_holder_gone(
            redis, INTERACTIVE, "anonymous", resolving={"op-a"}
        )
        await settle_open(redis, INTERACTIVE, "anonymous", "op-a")
        assert int(await redis.get(open_key) or 0) == 1
        assert await redis.sismember(ops_key, "op-b")
        assert not await redis.sismember(ops_key, "op-a")


async def test_delayed_submit_does_not_kick_twice(settings, redis_runtime):
    """Сверка успевает поставить задачу, пока submit держит kick: в потоке одно сообщение."""

    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        started = asyncio.Event()
        resume = asyncio.Event()
        real_kick = jobs.kick

        async def delayed(payload):
            started.set()
            await resume.wait()
            await real_kick(payload)

        jobs.kick = delayed
        submit_task = asyncio.create_task(
            jobs.submit(
                "analysis",
                {"type": "ratios", "stage": "analysis.ratios"},
                queue=INTERACTIVE,
                actor=Actor(),
            )
        )
        await started.wait()
        running = [
            item
            async for item in jobs.store.list("operations")
            if item.key.endswith("/op.json")
        ]
        op_id = running[0].key.split("/")[1]
        await _backdate(jobs.store, op_id)
        await reconcile_operations()
        resume.set()
        operation = await submit_task
        assert _op_ids(await redis.xrange(INTERACTIVE)) == [operation["id"]]


async def test_pending_read_error_is_dependency_unavailable(settings, redis_runtime):
    """Ошибка XPENDING не превращается в пустой список держателей."""

    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        await redis.xadd(INTERACTIVE, {b"data": b"{}"})

        async def boom(*_args, **_kwargs):
            raise ResponseError("NOGROUP No such key")

        redis.xpending = boom
        with pytest.raises(DependencyUnavailable):
            await holders_in_stream(redis, INTERACTIVE, "anonymous")
