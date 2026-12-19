"""Изоляция Redis и MinIO для pytest-xdist: свой процесс, порт и каталог на worker."""

from __future__ import annotations

import os
from pathlib import Path

from tests.conftest import (
    redis_url_for_worker,
    start_ephemeral_redis,
    worker_token,
)


def test_worker_token_reads_xdist_env(monkeypatch):
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    assert worker_token() == "master"
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw3")
    assert worker_token() == "gw3"


def test_shared_redis_url_gets_worker_db_index():
    base = "redis://127.0.0.1:6379/15"
    assert redis_url_for_worker(base, "master") == base
    assert redis_url_for_worker(base, "gw0") == "redis://127.0.0.1:6379/0"
    assert redis_url_for_worker(base, "gw2") == "redis://127.0.0.1:6379/2"


def test_two_redis_instances_bind_distinct_ephemeral_ports(tmp_path):
    server = os.environ.get(
        "FAS_REDIS_SERVER", "/tmp/redis-src/redis-8.6.8/src/redis-server"
    )
    if not Path(server).is_file():
        fallback = Path("/tmp/redis-src/redis-8.6.7/src/redis-server")
        if not fallback.is_file():
            import pytest

            pytest.skip("нет бинарника Redis 8.6")
        server = str(fallback)
    first = start_ephemeral_redis(server, tmp_path / "a", db=15)
    second = start_ephemeral_redis(server, tmp_path / "b", db=15)
    try:
        assert first.port != second.port
        assert first.directory != second.directory
        assert first.directory.is_relative_to(tmp_path)
        assert "/tmp/fas-redis-contract" not in str(first.directory)
        assert first.port not in {6379, 6380, 6381}
        assert second.port not in {6379, 6380, 6381}
    finally:
        first.kill()
        second.kill()


def test_ephemeral_redis_restart_keeps_bound_port(tmp_path):
    server = os.environ.get(
        "FAS_REDIS_SERVER", "/tmp/redis-src/redis-8.6.8/src/redis-server"
    )
    if not Path(server).is_file():
        fallback = Path("/tmp/redis-src/redis-8.6.7/src/redis-server")
        if not fallback.is_file():
            import pytest

            pytest.skip("нет бинарника Redis 8.6")
        server = str(fallback)
    redis = start_ephemeral_redis(server, tmp_path / "restart", db=0, appendonly=True)
    port = redis.port
    url = redis.url
    redis.kill()
    redis.start()
    try:
        assert redis.port == port
        assert redis.url == url
    finally:
        redis.kill()
