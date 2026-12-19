"""Публикация и подписка Redis."""

from __future__ import annotations

import asyncio

import redis.asyncio as redis_async


class RedisPubSub:
    redis: redis_async.Redis

    async def publish(self, channel: str, message: str) -> None:
        try:
            await self.redis.publish(channel, message)
        except redis_async.RedisError:
            return

    async def messages(self, channel: str):
        async with self.redis.pubsub() as pubsub:
            await pubsub.subscribe(channel)
            while True:
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=1.0
                )
                if not message or message.get("type") != "message":
                    await asyncio.sleep(0.2)
                    continue
                data = message.get("data")
                if isinstance(data, bytes):
                    data = data.decode()
                if isinstance(data, str):
                    yield data
