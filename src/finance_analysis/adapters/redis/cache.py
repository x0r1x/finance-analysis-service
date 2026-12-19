"""Кэш и singleflight Redis."""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from typing import Any

import redis.asyncio as redis_async

from finance_analysis.domain.kernel import DependencyUnavailable


def _flight_dump(value) -> str | None:
    if isinstance(value, dict):
        return json.dumps({"kind": "dict", "body": value})
    operation = getattr(value, "operation", None)
    if type(value).__name__ == "Accepted" and isinstance(operation, dict):
        retry = getattr(value, "retry_after", 1)
        return json.dumps(
            {"kind": "accepted", "operation": operation, "retry_after": int(retry or 1)}
        )
    return None


def _flight_value(raw: bytes | str):
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    kind = parsed.get("kind")
    if kind == "dict" and isinstance(parsed.get("body"), dict):
        return parsed["body"]
    if kind == "accepted" and isinstance(parsed.get("operation"), dict):
        from finance_analysis.application.acceptance import Accepted

        return Accepted(
            parsed["operation"], retry_after=int(parsed.get("retry_after") or 1)
        )
    if kind is None:
        return parsed
    return None


class RedisCache:
    redis: redis_async.Redis

    def _script(self, name: str) -> Any: ...

    async def cache_get(self, key: str) -> bytes | str | None:
        try:
            value = await self.redis.get(key)
        except redis_async.RedisError:
            return None
        return value

    async def cache_set(self, key: str, value: bytes, ttl: int) -> None:
        try:
            await self.redis.set(key, value, ex=ttl)
        except redis_async.RedisError as exc:
            raise DependencyUnavailable("Redis недоступен") from exc

    async def cache_delete(self, key: str) -> None:
        try:
            await self.redis.delete(key)
        except redis_async.RedisError:
            return

    async def singleflight(self, key: str, factory):
        """Один расчёт на ключ. При отказе Redis вызывающий считает сам."""

        lock = f"fas:sf:{key}"
        result_key = f"fas:sf:res:{key}"
        token = uuid.uuid4().hex
        try:
            owned = await self.redis.set(lock, token, nx=True, px=30_000)
        except redis_async.RedisError:
            return await factory()
        if not owned:
            for _ in range(200):
                cached = await self.cache_get(result_key)
                if cached:
                    loaded = _flight_value(cached)
                    if loaded is not None:
                        return loaded
                await asyncio.sleep(0.05)
            return await factory()
        try:
            value = await factory()
            encoded = _flight_dump(value)
            if encoded is not None:
                with contextlib.suppress(redis_async.RedisError):
                    await self.redis.set(result_key, encoded, px=30_000)
            return value
        finally:
            with contextlib.suppress(redis_async.RedisError):
                await self._script("release")(keys=[lock], args=[token])
