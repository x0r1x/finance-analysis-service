"""Слот fas:interactive отпускается, если держателя уже нет в потоке.

Фикстура — Redis контрактных тестов и локальное хранилище. Живой Redis
стека не используется.
"""

from __future__ import annotations

import json

import pytest

from finance_analysis.adapters.queue import runtime as runtime_mod
from finance_analysis.adapters.queue.fairness import complete, fair_keys
from finance_analysis.adapters.queue.jobs import TaskiqJobs
from finance_analysis.adapters.queue.names import INTERACTIVE
from finance_analysis.adapters.queue.runtime import WorkerRuntime
from finance_analysis.adapters.queue.tasks import reconcile_operations
from finance_analysis.application import keys
from finance_analysis.application.operations import read_op
from finance_analysis.domain.book import Actor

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
