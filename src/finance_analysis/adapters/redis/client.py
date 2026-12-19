"""Пул Redis и загрузка Lua через register_script."""

from __future__ import annotations

from functools import cache
from importlib.resources import files

import redis.asyncio as redis_async
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

from finance_analysis.settings import Settings

# redis-py 8.1 по умолчанию повторяет команду 10 раз. Healthcheck PING тогда
# держит запрос на время всех попыток. Одной повторной попытки достаточно.
_REDIS_RETRIES = 1
_SOCKET_TIMEOUT = 1
_HEALTH_CHECK_INTERVAL = 30


@cache
def _lua(name: str) -> str:
    script = files("finance_analysis.adapters.redis").joinpath("lua", f"{name}.lua")
    return script.read_text(encoding="utf-8")


def redis_script(client, name: str):
    """EVALSHA с перезагрузкой при NOSCRIPT."""

    return client.register_script(_lua(name))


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


def version_at_least(
    version: str | None, minimum: tuple[int, int, int] = (8, 6, 5)
) -> bool:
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
