"""Redis 8.6.8 для chaos-тестов 0.22. Системный Redis на 6379 не трогаем."""

from __future__ import annotations

import os
import signal
from pathlib import Path

import pytest

from tests.conftest import EphemeralRedis

REDIS_SERVER = os.environ.get(
    "FAS_REDIS_SERVER", "/tmp/redis-src/redis-8.6.8/src/redis-server"
)


class Redis86:
    def __init__(self, directory: Path) -> None:
        self._redis = EphemeralRedis(REDIS_SERVER, directory, db=0, appendonly=True)
        self.port = 0
        self.directory = directory
        self.url = ""

    def start(self) -> None:
        self._redis.start()
        self.port = self._redis.port
        self.url = self._redis.url
        self.directory = self._redis.directory

    def kill(self) -> None:
        proc = self._redis.proc
        if proc is None or proc.poll() is not None:
            self._redis.proc = None
            return
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=5)
        self._redis.proc = None

    def tail(self) -> str:
        try:
            return self._redis.log_path.read_text(encoding="utf-8")[-4000:]
        except OSError:
            return ""


@pytest.fixture(scope="session")
def redis86(tmp_path_factory, worker_id):
    if not Path(REDIS_SERVER).is_file():
        pytest.skip("нет бинарника Redis 8.6.8")
    server = Redis86(tmp_path_factory.mktemp(f"chaos-redis-{worker_id}"))
    server.start()
    yield server
    server.kill()
