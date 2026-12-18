"""Квоты, слоты пользователя и бюджет CLM."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import redis.asyncio as redis_async

from finance_analysis.application.ports import BudgetDecision
from finance_analysis.domain.book import Actor
from finance_analysis.domain.kernel import (
    DependencyUnavailable,
    RateLimited,
    TooManyInflight,
)

LOG = logging.getLogger(__name__)
_USER_INFLIGHT_STALE_SEC = 120


class RedisLimits:
    redis: redis_async.Redis

    async def rate_limit(self, actor: Actor) -> None:
        now_ms = int(time.time() * 1000)
        checks: list[tuple[str, float, int]] = []
        if actor.user_id != "anonymous":
            checks.append((f"fas:rl:user:{actor.user_id}", self.settings.rate_user_rps, self.settings.rate_user_burst))
        if actor.client_id != "anonymous":
            checks.append(
                (f"fas:rl:client:{actor.client_id}", self.settings.rate_client_rps, self.settings.rate_client_burst)
            )
        if actor.user_id == "anonymous" and actor.client_id == "anonymous":
            checks.append(("fas:rl:anon", self.settings.rate_anon_rps, 20))
        for key, rps, burst in checks:
            interval = max(int(1000 / rps), 1)
            try:
                allowed, retry = await self._script("gcra")(
                    keys=[key], args=[str(now_ms), str(interval), str(burst), "1"]
                )
            except redis_async.RedisError:
                return
            if int(allowed) == 0:
                raise RateLimited("превышена квота", extra={"retry_after": max(int(retry), 1)})

    @asynccontextmanager
    async def user_inflight(self, actor: Actor) -> AsyncIterator[None]:
        key = f"fas:conc:user:{actor.user_id}"
        member = uuid.uuid4().hex
        ttl = _USER_INFLIGHT_STALE_SEC
        limit = self.settings.user_max_inflight
        try:
            if not await self._script("acquire_user_slot")(keys=[key], args=[time.time(), ttl, limit, member]):
                raise TooManyInflight("слишком много запросов пользователя", extra={"retry_after": 1, "limit": limit})
        except redis_async.RedisError as exc:
            raise DependencyUnavailable("Redis недоступен") from exc

        async def renew() -> None:
            while True:
                await asyncio.sleep(ttl / 3)
                try:
                    if not await self._script("renew_user_slot")(keys=[key], args=[time.time(), ttl, member]):
                        LOG.warning("Redis больше не хранит слот выполняемого запроса")
                        return
                except redis_async.RedisError:
                    continue

        task = asyncio.create_task(renew())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            try:
                await self.redis.zrem(key, member)
            except redis_async.RedisError:
                pass

    async def take(self, key: str, limit: int, ttl: int) -> BudgetDecision:
        """Атомарный счётчик бюджета (CLM на книгу, §4.13.4): INCR + TTL при первом взятии."""

        try:
            async with self.redis.pipeline(transaction=True) as pipe:
                pipe.incr(key)
                pipe.expire(key, ttl, nx=True)
                pipe.pttl(key)
                used, _, ttl_ms = await pipe.execute()
        except redis_async.RedisError as exc:
            # Ответ мог потеряться уже после EXEC. Не повторяем и не компенсируем INCR.
            raise DependencyUnavailable("Не удалось проверить бюджет CLM") from exc
        return BudgetDecision(int(used) <= limit, int(ttl_ms))
