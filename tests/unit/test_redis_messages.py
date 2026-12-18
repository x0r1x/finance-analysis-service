"""PubSub закрывается, даже если subscribe не удался."""

import pytest
import redis.asyncio as redis_async

from finance_analysis.adapters.redis.runtime import RedisRuntime


async def test_messages_closes_pubsub_when_subscribe_fails(settings, monkeypatch):
    runtime = RedisRuntime.connect(settings)
    closed = False
    real_pubsub = runtime.redis.pubsub

    def pubsub():
        channel = real_pubsub()

        async def subscribe(*_args, **_kwargs):
            raise redis_async.RedisError("subscribe failed")

        async def aclose():
            nonlocal closed
            closed = True
            await real_aclose()

        real_aclose = channel.aclose
        channel.subscribe = subscribe
        channel.aclose = aclose
        return channel

    monkeypatch.setattr(runtime.redis, "pubsub", pubsub)
    try:
        with pytest.raises(redis_async.RedisError):
            async for _message in runtime.messages("fas:glossary:changed"):
                pass
    finally:
        await runtime.close()
    assert closed
