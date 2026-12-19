"""Восстановление брокера не рвёт занятые xack и xclaim."""

import asyncio

from redis.asyncio import Redis
from redis.exceptions import RedisError

from finance_analysis.adapters.queue.broker import FasStreamBroker


async def test_recover_keeps_inuse_ack_and_claim(settings, redis_runtime):
    broker = FasStreamBroker(
        settings.fas_redis_url, settings=settings, queue_name="fas:recover"
    )
    await broker._ensure_group()
    redis = redis_runtime.redis
    await redis.xadd(broker.queue_name, {"data": "one"})
    await redis.xadd(broker.queue_name, {"data": "two"})
    rows = await redis.xreadgroup(
        broker.consumer_group_name, "other", {broker.queue_name: ">"}, count=2
    )
    ids = [_text(msg_id) for _stream, messages in rows for msg_id, _fields in messages]
    seen: dict[str, bool] = {}
    real_disconnect = broker.connection_pool.disconnect

    async def disconnect(inuse_connections: bool = True):
        seen["inuse"] = inuse_connections
        return await real_disconnect(inuse_connections=inuse_connections)

    broker.connection_pool.disconnect = disconnect

    async def blocked():
        async with Redis(connection_pool=broker.connection_pool) as client:
            return await client.xread({broker.queue_name: "$"}, block=1500)

    async def ack():
        async with Redis(connection_pool=broker.connection_pool) as client:
            return await client.xack(
                broker.queue_name, broker.consumer_group_name, ids[0]
            )

    async def claim():
        async with Redis(connection_pool=broker.connection_pool) as client:
            return await client.xclaim(
                broker.queue_name,
                broker.consumer_group_name,
                broker.consumer_name,
                min_idle_time=0,
                message_ids=[ids[1]],
            )

    waiter = asyncio.create_task(blocked())
    await asyncio.sleep(0.05)
    try:
        acked, claimed, _recovered = await asyncio.gather(
            ack(), claim(), broker._recover()
        )
        await redis.xadd(broker.queue_name, {"data": "wake"})
        assert await asyncio.wait_for(waiter, 3)
    finally:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
        broker.connection_pool.disconnect = real_disconnect
        await real_disconnect()
    assert seen["inuse"] is False
    assert acked == 1
    assert claimed


async def test_reclaim_release_error_stays_inside_finally(settings, monkeypatch):
    broker = FasStreamBroker(
        settings.fas_redis_url, settings=settings, queue_name="fas:reclaim-release"
    )
    await broker._ensure_group()

    def boom(_redis, _name):
        async def _run(*_args, **_kwargs):
            raise RedisError("release")

        return _run

    monkeypatch.setattr(
        "finance_analysis.adapters.queue.broker.stream.redis_script", boom
    )
    await broker._reclaim_once()
    await broker.connection_pool.disconnect()


def _text(value) -> str:
    if isinstance(value, bytes):
        return value.decode()
    return str(value)
