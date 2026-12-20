"""Замки и fence Redis."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager, suppress
from typing import Any

import redis.asyncio as redis_async

from finance_analysis.application.ports import Fence
from finance_analysis.domain.kernel import DependencyUnavailable

LOG = logging.getLogger("fas.redis")
_LOCK_WAIT_WARN_MS = 1000


class RedisLocks:
    redis: redis_async.Redis

    def _script(self, name: str) -> Any: ...

    def lock(self, name: str, ttl_ms: int):
        runtime = self

        @asynccontextmanager
        async def _ctx():
            key = f"fas:lock:{name}"
            fence_key = f"fas:fence:{name}"
            token = uuid.uuid4().hex
            timeout = ttl_ms / 1000
            deadline = time.monotonic() + timeout
            acquired = False
            wait_started = time.monotonic()
            while time.monotonic() < deadline:
                try:
                    ok = await runtime.redis.set(key, token, nx=True, px=ttl_ms)
                except redis_async.RedisError as exc:
                    raise DependencyUnavailable("Redis недоступен") from exc
                if ok:
                    acquired = True
                    break
                await asyncio.sleep(0.05)
            wait_ms = int((time.monotonic() - wait_started) * 1000)
            if wait_ms >= _LOCK_WAIT_WARN_MS:
                LOG.warning(
                    "lock_wait",
                    extra={"lock_name": name, "wait_ms": wait_ms},
                )
            if not acquired:
                LOG.warning(
                    "lock_timeout",
                    extra={"lock_name": name, "wait_ms": wait_ms},
                )
                raise TimeoutError(name)
            try:
                fence = int(await runtime.redis.incr(fence_key))
            except redis_async.RedisError as exc:
                with suppress(redis_async.RedisError):
                    await runtime._script("release")(keys=[key], args=[token])
                raise DependencyUnavailable("Redis недоступен") from exc
            stop = asyncio.Event()

            async def _renew() -> None:
                interval = max(ttl_ms / 3000, 0.2)
                while not stop.is_set():
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=interval)
                        return
                    except TimeoutError:
                        pass
                    try:
                        await runtime._script("renew")(
                            keys=[key], args=[token, str(ttl_ms)]
                        )
                    except redis_async.RedisError:
                        return

            task = asyncio.create_task(_renew())
            try:
                yield Fence(token=token, fence=fence)
            finally:
                stop.set()
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                with suppress(redis_async.RedisError):
                    await runtime._script("release")(keys=[key], args=[token])

        return _ctx()

    def try_lock(self, name: str, ttl_ms: int):
        """Одна попытка захвата. None — блокировка занята, задача переставляется (§4.13.5)."""
        runtime = self

        @asynccontextmanager
        async def _ctx():
            key = f"fas:lock:{name}"
            fence_key = f"fas:fence:{name}"
            token = uuid.uuid4().hex
            try:
                ok = await runtime.redis.set(key, token, nx=True, px=ttl_ms)
            except redis_async.RedisError as exc:
                raise DependencyUnavailable("Redis недоступен") from exc
            if not ok:
                LOG.warning(
                    "lock_miss",
                    extra={"lock_name": name, "wait_ms": 0},
                )
                yield None
                return
            try:
                fence = int(await runtime.redis.incr(fence_key))
            except redis_async.RedisError as exc:
                with suppress(redis_async.RedisError):
                    await runtime._script("release")(keys=[key], args=[token])
                raise DependencyUnavailable("Redis недоступен") from exc
            stop = asyncio.Event()

            async def _renew() -> None:
                interval = max(ttl_ms / 3000, 0.2)
                while not stop.is_set():
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=interval)
                        return
                    except TimeoutError:
                        pass
                    try:
                        await runtime._script("renew")(
                            keys=[key], args=[token, str(ttl_ms)]
                        )
                    except redis_async.RedisError:
                        return

            task = asyncio.create_task(_renew())
            try:
                yield Fence(token=token, fence=fence)
            finally:
                stop.set()
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                with suppress(redis_async.RedisError):
                    await runtime._script("release")(keys=[key], args=[token])

        return _ctx()

    async def held(self, name: str) -> bool:
        try:
            return bool(await self.redis.exists(f"fas:lock:{name}"))
        except redis_async.RedisError:
            return False
