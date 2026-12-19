"""Идемпотентность HTTP-запросов в Redis."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

import redis.asyncio as redis_async

from finance_analysis.domain.book import Actor
from finance_analysis.domain.kernel import (
    DependencyUnavailable,
    IdempotencyReused,
    RequestInProgress,
)
from finance_analysis.settings import Settings

LOG = logging.getLogger(__name__)


def _pending_idem(digest: str, owner: str | None) -> str:
    payload = {"hash": digest, "status": "pending"}
    if owner is not None:
        payload["owner"] = owner
    return json.dumps(payload)


class RedisIdempotency:
    redis: redis_async.Redis
    settings: Settings

    def _script(self, name: str) -> Any: ...

    def _idem_pending_ttl(self) -> int:
        return max(
            int(self.settings.lock_ttl_ms / 1000),
            int(self.settings.load_sync_sec) + 30,
            30,
        )

    async def idem_begin(
        self,
        actor: Actor,
        method: str,
        route: str,
        key: str,
        body: bytes,
        *,
        owner: str | None = None,
    ) -> dict | None:
        digest = hashlib.sha256(body).hexdigest()
        redis_key = f"fas:idem:{actor.user_id}:{actor.client_id}:{method}:{route}:{key}"
        for _attempt in range(5):
            try:
                existing = await self.redis.get(redis_key)
            except redis_async.RedisError as exc:
                raise DependencyUnavailable("Redis недоступен") from exc
            if existing:
                stored = json.loads(existing)
                if stored["hash"] != digest:
                    raise IdempotencyReused(
                        "ключ идемпотентности использован с другим телом"
                    )
                if stored["status"] == "pending":
                    raise RequestInProgress(
                        "запрос с этим ключом ещё выполняется", extra={"retry_after": 1}
                    )
                return stored
            try:
                ok = await self.redis.set(
                    redis_key,
                    _pending_idem(digest, owner),
                    nx=True,
                    ex=self._idem_pending_ttl(),
                )
            except redis_async.RedisError as exc:
                raise DependencyUnavailable("Redis недоступен") from exc
            if ok:
                return None
        raise RequestInProgress(
            "запрос с этим ключом ещё выполняется", extra={"retry_after": 1}
        )

    @asynccontextmanager
    async def idem_keepalive(
        self,
        actor: Actor,
        method: str,
        route: str,
        key: str,
        body: bytes,
        owner: str,
    ) -> AsyncIterator[None]:
        redis_key = f"fas:idem:{actor.user_id}:{actor.client_id}:{method}:{route}:{key}"
        expected = _pending_idem(hashlib.sha256(body).hexdigest(), owner)
        ttl = self._idem_pending_ttl()

        async def renew() -> None:
            while True:
                await asyncio.sleep(ttl / 3)
                try:
                    # One old owner cannot extend a replacement even for the same body.
                    if not await self._script("renew")(
                        keys=[redis_key], args=[expected, ttl * 1000]
                    ):
                        return
                except redis_async.RedisError:
                    # A transient outage can recover before the lease expires.
                    continue

        task = asyncio.create_task(renew())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def idem_abort(
        self,
        actor: Actor,
        method: str,
        route: str,
        key: str,
        body: bytes,
        *,
        owner: str | None = None,
    ) -> None:
        redis_key = f"fas:idem:{actor.user_id}:{actor.client_id}:{method}:{route}:{key}"
        try:
            if owner is None:
                await self._script("abort_pending")(keys=[redis_key])
            else:
                pending = _pending_idem(hashlib.sha256(body).hexdigest(), owner)
                await self._script("release")(keys=[redis_key], args=[pending])
        except redis_async.RedisError:
            return

    async def idem_finish(
        self,
        actor: Actor,
        method: str,
        route: str,
        key: str,
        body: bytes,
        response: dict,
        status: int,
        *,
        owner: str | None = None,
    ) -> None:
        digest = hashlib.sha256(body).hexdigest()
        redis_key = f"fas:idem:{actor.user_id}:{actor.client_id}:{method}:{route}:{key}"
        payload = json.dumps(
            {
                "hash": digest,
                "status": "done",
                "response": response,
                "http_status": status,
            }
        )
        if owner is None:
            with suppress(redis_async.RedisError):
                await self.redis.set(
                    redis_key, payload, ex=self.settings.idempotency_ttl
                )
            return

        expected = _pending_idem(digest, owner)
        for attempt in range(3):
            try:
                # A zero result means we no longer own the pending reservation
                # (including an earlier successful write with a lost ACK).
                await self._script("finish_pending")(
                    keys=[redis_key],
                    args=[expected, payload, self.settings.idempotency_ttl],
                )
                return
            except (redis_async.ConnectionError, redis_async.TimeoutError):
                if attempt < 2:
                    await asyncio.sleep(0.05 * (attempt + 1))
                    continue
                LOG.warning(
                    "не удалось сохранить исход идемпотентного запроса после повторов",
                    exc_info=True,
                )
            except redis_async.RedisError:
                LOG.warning(
                    "не удалось сохранить исход идемпотентного запроса", exc_info=True
                )
                return
