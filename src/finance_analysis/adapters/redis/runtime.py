"""Фасад Redis: замки, публикация, квоты, идемпотентность и кэш."""

from __future__ import annotations

from typing import Any, cast

import redis.asyncio as redis_async

from finance_analysis.adapters.redis.cache import RedisCache
from finance_analysis.adapters.redis.client import (
    open_redis,
    redis_script,
    version_at_least,
)
from finance_analysis.adapters.redis.idempotency import RedisIdempotency
from finance_analysis.adapters.redis.limits import RedisLimits
from finance_analysis.adapters.redis.locks import RedisLocks
from finance_analysis.adapters.redis.pubsub import RedisPubSub
from finance_analysis.domain.kernel import DependencyUnavailable
from finance_analysis.settings import Settings

__all__ = ["RedisRuntime", "open_redis", "redis_script", "version_at_least"]


class RedisRuntime(RedisLocks, RedisPubSub, RedisLimits, RedisIdempotency, RedisCache):
    def __init__(self, client: redis_async.Redis, settings: Settings) -> None:
        self.redis = client
        self.settings = settings
        self._scripts: dict[str, object] = {}

    def _script(self, name: str):
        found = self._scripts.get(name)
        if found is None:
            found = redis_script(self.redis, name)
            self._scripts[name] = found
        return found

    @classmethod
    def connect(cls, settings: Settings) -> RedisRuntime:
        if not settings.fas_redis_url:
            raise DependencyUnavailable("FAS_REDIS_URL не задан")
        return cls(open_redis(settings.fas_redis_url, settings), settings)

    async def server_version(self) -> str | None:
        try:
            info = await self.redis.info("server")
        except redis_async.RedisError:
            return None
        decoded = cast(dict[Any, Any], info)
        version = decoded.get("redis_version") or decoded.get(b"redis_version")
        if isinstance(version, bytes):
            return version.decode()
        return str(version) if version else None

    async def ping(self) -> bool:
        try:
            return bool(await self.redis.ping())
        except redis_async.RedisError:
            return False

    async def close(self) -> None:
        await self.redis.aclose()
