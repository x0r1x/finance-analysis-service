"""Пул Redis закрывается вместе с клиентом, таймауты и повторы ограничены."""

import pytest

from finance_analysis.adapters.queue.jobs import TaskiqJobs
from finance_analysis.adapters.redis.runtime import RedisRuntime
from tests.conftest import _teardown_redis


async def test_runtime_close_closes_the_connection_pool(settings):
    runtime = RedisRuntime.connect(settings)
    await runtime.ping()
    pool = runtime.redis.connection_pool
    conn = pool._available_connections[0]
    assert conn.is_connected
    assert runtime.redis.auto_close_connection_pool is True
    await runtime.close()
    assert conn.is_connected is False


def _kwargs(client) -> dict:
    return client.connection_pool.connection_kwargs


async def test_runtime_client_limits_health_checks_and_retries(settings):
    runtime = RedisRuntime.connect(settings)
    try:
        kwargs = _kwargs(runtime.redis)
        assert kwargs["health_check_interval"] == 30
        assert kwargs["socket_timeout"] == 1
        assert kwargs["socket_connect_timeout"] == 1
        assert (
            runtime.redis.connection_pool.max_connections
            == settings.redis_max_connections
        )
        assert kwargs["retry"].get_retries() < 10
    finally:
        await runtime.close()


async def test_jobs_client_uses_the_same_timeouts(settings, monkeypatch):
    async def storage(_settings):
        return object()

    monkeypatch.setattr("finance_analysis.adapters.queue.jobs.open_storage", storage)
    jobs = await TaskiqJobs.open(settings)
    try:
        kwargs = _kwargs(jobs.redis)
        assert kwargs["socket_timeout"] is not None
        assert kwargs["socket_connect_timeout"] is not None
        assert kwargs["health_check_interval"] == 30
        assert (
            jobs.redis.connection_pool.max_connections == settings.redis_max_connections
        )
        assert kwargs["retry"].get_retries() < 10
        assert jobs.redis.auto_close_connection_pool is True
    finally:
        await jobs.redis.aclose()
        await jobs.schedule.shutdown()


async def test_teardown_closes_runtime_when_flush_fails(settings, monkeypatch):
    runtime = RedisRuntime.connect(settings)
    await runtime.ping()
    conn = runtime.redis.connection_pool._available_connections[0]

    async def boom():
        raise RuntimeError("flush")

    monkeypatch.setattr(runtime.redis, "flushdb", boom)
    with pytest.raises(RuntimeError, match="flush"):
        await _teardown_redis(runtime)
    assert conn.is_connected is False
