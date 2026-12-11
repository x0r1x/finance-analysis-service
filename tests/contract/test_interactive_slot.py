"""Слот fas:interactive отпускается, если держателя уже нет в потоке.

Фикстура — Redis контрактных тестов и локальное хранилище. Живой Redis
стека не используется.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from redis.exceptions import ResponseError

from finance_analysis.adapters.queue import runtime as runtime_mod
from finance_analysis.adapters.queue.fairness import (
    complete,
    fair_keys,
    holders_in_stream,
    release_if_holder_gone,
)
from finance_analysis.adapters.queue.jobs import TaskiqJobs
from finance_analysis.adapters.queue.names import CONSUMER_GROUP, INTERACTIVE
from finance_analysis.adapters.queue.runtime import WorkerRuntime
from finance_analysis.adapters.queue.tasks import reconcile_operations
from finance_analysis.application import keys
from finance_analysis.application.operations import create_op, read_op
from finance_analysis.domain.book import Actor
from finance_analysis.domain.errors import DependencyUnavailable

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


async def test_two_recoverable_payloads_keep_the_second_in_wait(settings, redis_runtime):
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
        real_eval = redis.eval

        async def eval_and_pause(script, numkeys, *args):
            result = await real_eval(script, numkeys, *args)
            text = script.decode() if isinstance(script, bytes) else str(script)
            if "INCR" in text and "LPOP" not in text:
                admitted.set()
                await released.wait()
            return result

        redis.eval = eval_and_pause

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
        redis.eval = real_eval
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


async def test_missing_consumer_group_does_not_pin_every_message(settings, redis_runtime):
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
        assert CONSUMER_GROUP in {item.decode() if isinstance(item, bytes) else item for item in names}


async def test_missing_consumer_group_errors_when_it_cannot_be_created(settings, redis_runtime):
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
