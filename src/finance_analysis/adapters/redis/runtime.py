"""Redis: блокировки, кэш, GCRA, идемпотентность. Только redis.asyncio."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from functools import cache
from importlib.resources import files

import redis.asyncio as redis_async
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

from finance_analysis.application.ports import Fence
from finance_analysis.domain.book import Actor
from finance_analysis.domain.kernel import (
    DependencyUnavailable,
    IdempotencyReused,
    RateLimited,
    RequestInProgress,
    TooManyInflight,
)
from finance_analysis.settings import Settings

LOG = logging.getLogger(__name__)

_USER_INFLIGHT_STALE_SEC = 120


@cache
def _lua(name: str) -> str:
    script = files("finance_analysis.adapters.redis").joinpath("lua", f"{name}.lua")
    return script.read_text(encoding="utf-8")


def redis_script(client, name: str):
    """EVALSHA с перезагрузкой при NOSCRIPT."""

    return client.register_script(_lua(name))


# redis-py 8.1 по умолчанию повторяет команду 10 раз. Healthcheck PING тогда
# держит запрос на время всех попыток. Одной повторной попытки достаточно.
_REDIS_RETRIES = 1
_SOCKET_TIMEOUT = 1
_HEALTH_CHECK_INTERVAL = 30


def open_redis(url: str, settings: Settings) -> redis_async.Redis:
    """Общий клиент: внешний пул закрывается вместе с клиентом."""

    pool = redis_async.ConnectionPool.from_url(
        url,
        max_connections=settings.redis_max_connections,
        socket_timeout=_SOCKET_TIMEOUT,
        socket_connect_timeout=_SOCKET_TIMEOUT,
        health_check_interval=_HEALTH_CHECK_INTERVAL,
        retry=Retry(NoBackoff(), _REDIS_RETRIES),
    )
    return redis_async.Redis.from_pool(pool)


def version_at_least(version: str | None, minimum: tuple[int, int, int] = (8, 6, 5)) -> bool:
    if not version:
        return False
    parts: list[int] = []
    for piece in version.split("."):
        digits = ""
        for char in piece:
            if char.isdigit():
                digits += char
            else:
                break
        if not digits:
            break
        parts.append(int(digits))
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3]) >= minimum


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
        from finance_analysis.application.service import Accepted

        return Accepted(parsed["operation"], retry_after=int(parsed.get("retry_after") or 1))
    if kind is None:
        return parsed
    return None


def _pending_idem(digest: str, owner: str | None) -> str:
    payload = {"hash": digest, "status": "pending"}
    if owner is not None:
        payload["owner"] = owner
    return json.dumps(payload)


class RedisRuntime:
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
        version = info.get("redis_version") or info.get(b"redis_version")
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
            while time.monotonic() < deadline:
                try:
                    ok = await runtime.redis.set(key, token, nx=True, px=ttl_ms)
                except redis_async.RedisError as exc:
                    raise DependencyUnavailable("Redis недоступен") from exc
                if ok:
                    acquired = True
                    break
                await asyncio.sleep(0.05)
            if not acquired:
                raise TimeoutError(name)
            try:
                fence = int(await runtime.redis.incr(fence_key))
            except redis_async.RedisError as exc:
                try:
                    await runtime._script("release")(keys=[key], args=[token])
                except redis_async.RedisError:
                    pass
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
                        await runtime._script("renew")(keys=[key], args=[token, str(ttl_ms)])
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
                try:
                    await runtime._script("release")(keys=[key], args=[token])
                except redis_async.RedisError:
                    pass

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
                yield None
                return
            try:
                fence = int(await runtime.redis.incr(fence_key))
            except redis_async.RedisError as exc:
                try:
                    await runtime._script("release")(keys=[key], args=[token])
                except redis_async.RedisError:
                    pass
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
                        await runtime._script("renew")(keys=[key], args=[token, str(ttl_ms)])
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
                try:
                    await runtime._script("release")(keys=[key], args=[token])
                except redis_async.RedisError:
                    pass

        return _ctx()

    async def held(self, name: str) -> bool:
        try:
            return bool(await self.redis.exists(f"fas:lock:{name}"))
        except redis_async.RedisError:
            return False

    async def cache_get(self, key: str) -> bytes | None:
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

    async def publish(self, channel: str, message: str) -> None:
        try:
            await self.redis.publish(channel, message)
        except redis_async.RedisError:
            return

    async def messages(self, channel: str):
        async with self.redis.pubsub() as pubsub:
            await pubsub.subscribe(channel)
            while True:
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if not message or message.get("type") != "message":
                    await asyncio.sleep(0.2)
                    continue
                data = message.get("data")
                if isinstance(data, bytes):
                    data = data.decode()
                if isinstance(data, str):
                    yield data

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

    def _idem_pending_ttl(self) -> int:
        return max(int(self.settings.lock_ttl_ms / 1000), int(self.settings.load_sync_sec) + 30, 30)

    async def idem_begin(
        self, actor: Actor, method: str, route: str, key: str, body: bytes, *, owner: str | None = None,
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
                    raise IdempotencyReused("ключ идемпотентности использован с другим телом")
                if stored["status"] == "pending":
                    raise RequestInProgress("запрос с этим ключом ещё выполняется", extra={"retry_after": 1})
                return stored
            try:
                ok = await self.redis.set(
                    redis_key, _pending_idem(digest, owner), nx=True, ex=self._idem_pending_ttl()
                )
            except redis_async.RedisError as exc:
                raise DependencyUnavailable("Redis недоступен") from exc
            if ok:
                return None
        raise RequestInProgress("запрос с этим ключом ещё выполняется", extra={"retry_after": 1})

    @asynccontextmanager
    async def idem_keepalive(
        self, actor: Actor, method: str, route: str, key: str, body: bytes, owner: str,
    ) -> AsyncIterator[None]:
        redis_key = f"fas:idem:{actor.user_id}:{actor.client_id}:{method}:{route}:{key}"
        expected = _pending_idem(hashlib.sha256(body).hexdigest(), owner)
        ttl = self._idem_pending_ttl()

        async def renew() -> None:
            while True:
                await asyncio.sleep(ttl / 3)
                try:
                    # One old owner cannot extend a replacement even for the same body.
                    if not await self._script("renew")(keys=[redis_key], args=[expected, ttl * 1000]):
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
        self, actor: Actor, method: str, route: str, key: str, body: bytes, *, owner: str | None = None,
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

    async def take(self, key: str, limit: int, ttl: int) -> bool:
        """Атомарный счётчик бюджета (CLM на книгу, §4.13.4): INCR + TTL при первом взятии."""

        try:
            async with self.redis.pipeline(transaction=True) as pipe:
                pipe.incr(key)
                pipe.expire(key, ttl, nx=True)
                used, _expire = await pipe.execute()
        except redis_async.RedisError:
            # Без Redis бюджет не проверить: CLM не вызываем, строка остаётся ambiguous.
            return False
        return int(used) <= limit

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
                try:
                    await self.redis.set(result_key, encoded, px=30_000)
                except redis_async.RedisError:
                    pass
            return value
        finally:
            try:
                await self._script("release")(keys=[lock], args=[token])
            except redis_async.RedisError:
                pass

    async def idem_finish(
        self, actor: Actor, method: str, route: str, key: str, body: bytes, response: dict, status: int,
        *, owner: str | None = None,
    ) -> None:
        digest = hashlib.sha256(body).hexdigest()
        redis_key = f"fas:idem:{actor.user_id}:{actor.client_id}:{method}:{route}:{key}"
        payload = json.dumps({"hash": digest, "status": "done", "response": response, "http_status": status})
        if owner is None:
            try:
                await self.redis.set(redis_key, payload, ex=self.settings.idempotency_ttl)
            except redis_async.RedisError:
                pass
            return

        expected = _pending_idem(digest, owner)
        for attempt in range(3):
            try:
                # A zero result means we no longer own the pending reservation
                # (including an earlier successful write with a lost ACK).
                await self._script("finish_pending")(
                    keys=[redis_key], args=[expected, payload, self.settings.idempotency_ttl]
                )
                return
            except (redis_async.ConnectionError, redis_async.TimeoutError):
                if attempt < 2:
                    await asyncio.sleep(0.05 * (attempt + 1))
                    continue
                LOG.warning("не удалось сохранить исход идемпотентного запроса после повторов", exc_info=True)
            except redis_async.RedisError:
                LOG.warning("не удалось сохранить исход идемпотентного запроса", exc_info=True)
                return
