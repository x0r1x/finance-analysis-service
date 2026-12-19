"""Общие фикстуры фазы 0."""

from __future__ import annotations

import os
import random
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import pytest

from finance_analysis.adapters.builder.fixture import FixtureBuilder
from finance_analysis.adapters.redis.runtime import RedisRuntime, version_at_least
from finance_analysis.adapters.storage.parquet_io import PyarrowParquet
from finance_analysis.adapters.storage.store import S3Store, open_storage
from finance_analysis.adapters.wren.query import WrenQuery
from finance_analysis.application.service import FasService
from finance_analysis.settings import Settings
from tests.books import ALIASES, BUILDER_ROOT

JOB = ALIASES["packt"]
REDIS_SERVER = os.environ.get(
    "FAS_REDIS_SERVER", "/tmp/redis-src/redis-8.6.8/src/redis-server"
)
_STARTED_URL: str | None = None
_REDIS_PORT_MIN = 20000
_REDIS_PORT_MAX = 45000


def worker_token() -> str:
    return os.environ.get("PYTEST_XDIST_WORKER") or "master"


def redis_url_for_worker(url: str, worker: str) -> str:
    if worker == "master":
        return url
    if not worker.startswith("gw") or not worker[2:].isdigit():
        raise ValueError(f"неизвестный pytest worker {worker}")
    index = int(worker[2:])
    if index > 15:
        raise RuntimeError(
            "общий Redis даёт только DB 0..15; нужен свой процесс на worker"
        )
    parsed = urlparse(url)
    return urlunparse(parsed._replace(path=f"/{index}"))


def redis_url() -> str:
    explicit = os.environ.get("FAS_TEST_REDIS")
    if explicit:
        return redis_url_for_worker(explicit, worker_token())
    if _STARTED_URL:
        return _STARTED_URL
    raise RuntimeError("Redis ещё не запущен фикстурой redis86_url")


def _redis_86(version: str | None) -> bool:
    return (
        bool(version)
        and version_at_least(version, (8, 6, 5))
        and not version_at_least(version, (8, 7, 0))
    )


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False


class EphemeralRedis:
    """Redis на порту, который bind делает сам redis-server. Каталог свой."""

    def __init__(
        self,
        server: str,
        directory: Path,
        *,
        db: int = 15,
        appendonly: bool = False,
    ) -> None:
        self.server = server
        self.directory = directory
        self.db = db
        self.appendonly = appendonly
        self.port = 0
        self.url = ""
        self.proc: subprocess.Popen | None = None
        self.log_path = directory / "redis.log"
        self._log = None

    def start(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        last_error = "redis 8.6 не открыл порт"
        # После kill порт уже известен: chaos и settings держат тот же URL.
        reserved = self.port
        for _ in range(32):
            port = reserved or random.randint(_REDIS_PORT_MIN, _REDIS_PORT_MAX)
            self._log = open(self.log_path, "a", encoding="utf-8")  # noqa: SIM115
            command = [
                self.server,
                "--port",
                str(port),
                "--bind",
                "127.0.0.1",
                "--dir",
                str(self.directory),
                "--appendonly",
                "yes" if self.appendonly else "no",
                "--save",
                "",
                "--protected-mode",
                "yes",
                "--daemonize",
                "no",
                "--logfile",
                str(self.log_path),
            ]
            if self.appendonly:
                command.extend(
                    ["--appendfsync", "everysec", "--maxmemory-policy", "noeviction"]
                )
            self.proc = subprocess.Popen(
                command,
                stdout=self._log,
                stderr=subprocess.STDOUT,
            )
            deadline = time.time() + 15
            while time.time() < deadline:
                if _port_open(port) and self.proc.poll() is None:
                    self.port = port
                    self.url = f"redis://127.0.0.1:{port}/{self.db}"
                    return
                if self.proc.poll() is not None:
                    last_error = self.log_path.read_text(encoding="utf-8")[-2000:]
                    break
                time.sleep(0.05)
            else:
                last_error = self.log_path.read_text(encoding="utf-8")[-2000:]
            self.kill()
        raise RuntimeError(last_error or "redis 8.6 не открыл порт")

    def kill(self) -> None:
        proc = self.proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        self.proc = None
        if self._log is not None:
            self._log.close()
            self._log = None


def start_ephemeral_redis(
    server: str, directory: Path, *, db: int = 15, appendonly: bool = False
) -> EphemeralRedis:
    redis = EphemeralRedis(server, directory, db=db, appendonly=appendonly)
    redis.start()
    return redis


@pytest.fixture(scope="session")
def redis86_url(tmp_path_factory, worker_id):
    global _STARTED_URL
    explicit = os.environ.get("FAS_TEST_REDIS")
    if explicit:
        url = redis_url_for_worker(explicit, worker_id)
        _STARTED_URL = url
        yield url
        return
    if not Path(REDIS_SERVER).is_file():
        pytest.skip("нет бинарника Redis 8.6.8 (FAS_REDIS_SERVER)")
    directory = tmp_path_factory.mktemp(f"redis-{worker_id}")
    server = start_ephemeral_redis(REDIS_SERVER, directory, db=15)
    _STARTED_URL = server.url
    try:
        yield server.url
    finally:
        server.kill()


@pytest.fixture
def settings(tmp_path, redis86_url) -> Settings:
    return Settings(
        FAS_DATA_DIR=str(tmp_path / "data"),
        FAS_S3_PREFIX="fas",
        FAS_REDIS_URL=redis86_url,
        WREN_ENGINE_POOL=2,
        WREN_POOL_MEMORY_MB=512,
        WREN_DUCKDB_MEMORY_MB=256,
        WREN_DUCKDB_THREADS=1,
        WREN_THREADS=2,
        CPU_THREADS=2,
        SYNC_DEADLINE_MS=15000,
        LOAD_SYNC_SEC=60,
        RATE_USER_RPS=1000,
        RATE_CLIENT_RPS=1000,
        RATE_ANON_RPS=1000,
        RATE_USER_BURST=1000,
        USER_MAX_INFLIGHT=32,
        API_MAX_INFLIGHT=64,
    )


async def _teardown_redis(runtime) -> None:
    try:
        await runtime.redis.flushdb()
    finally:
        await runtime.close()


@pytest.fixture
async def redis_runtime(settings, redis86_url):
    del redis86_url
    runtime = RedisRuntime.connect(settings)
    version = await runtime.server_version()
    if not _redis_86(version):
        await runtime.close()
        pytest.fail(f"контрактные тесты требуют Redis 8.6.x, сейчас {version}")
    await runtime.redis.flushdb()
    try:
        yield runtime
    finally:
        await _teardown_redis(runtime)


@pytest.fixture
def builder() -> FixtureBuilder:
    return FixtureBuilder(BUILDER_ROOT)


@pytest.fixture
async def local_service(settings, redis_runtime, builder):
    from finance_analysis.adapters.storage.trace_wiring import open_trace_tail

    store = await open_storage(settings)
    pointer, retainer = open_trace_tail(settings)
    service = FasService(
        settings,
        store,
        PyarrowParquet(),
        builder,
        WrenQuery(settings),
        redis_runtime,
        trace_pointer=pointer,
        trace_retainer=retainer,
    )
    yield service


@pytest.fixture
async def task_workers(settings, local_service, tmp_path):
    """Поднимает очереди Taskiq и два воркера на каталоге фикстур.

    Сервис теста начинает ставить задачи в эти очереди. Воркеры
    `fas:glossary` и `fas:interactive` читают тот же каталог данных и Redis,
    а книги берут из каталога фикстур. После теста процессы останавливаются,
    а соединение очереди закрывается.
    """

    from finance_analysis.adapters.queue import GLOSSARY, INTERACTIVE, TaskiqJobs
    from tests.chaos.harness import WorkerProc

    jobs = await TaskiqJobs.open(settings)
    await jobs.startup()
    local_service.jobs = jobs
    extra = {"FAS_FIXTURE_DIR": str(local_service.builder.root)}
    glossary = WorkerProc(settings, tmp_path, "glossary", queue=GLOSSARY, extra=extra)
    interactive = WorkerProc(
        settings, tmp_path, "interactive", queue=INTERACTIVE, extra=extra
    )
    try:
        glossary.wait_ready(40)
        interactive.wait_ready(40)
        yield jobs
    finally:
        glossary.stop()
        interactive.stop()
        local_service.jobs = None
        await jobs.shutdown()


def s3_settings(tmp_path, endpoint: str, bucket: str = "fas") -> Settings:
    return Settings(
        FAS_DATA_DIR=str(tmp_path / "data"),
        FAS_S3_BUCKET=bucket,
        FAS_S3_PREFIX="fas",
        FAS_S3_ENDPOINT=endpoint,
        FAS_S3_REGION="ap-northeast-1",
        FAS_S3_ACCESS_KEY="minioadmin",
        FAS_S3_SECRET_KEY="minioadmin",
        FAS_S3_SSL=False,
        FAS_REDIS_URL=redis_url(),
        WREN_ENGINE_POOL=2,
        WREN_POOL_MEMORY_MB=512,
        WREN_DUCKDB_MEMORY_MB=256,
        WREN_DUCKDB_THREADS=1,
        WREN_THREADS=2,
        CPU_THREADS=2,
        SYNC_DEADLINE_MS=15000,
        LOAD_SYNC_SEC=60,
        RATE_ANON_RPS=1000,
        RATE_USER_RPS=1000,
        RATE_USER_BURST=1000,
    )


def _start_minio(binary: Path, data: Path) -> tuple[subprocess.Popen, int]:
    last_error = "MinIO не открыл порт"
    for _ in range(32):
        port = random.randint(_REDIS_PORT_MIN, _REDIS_PORT_MAX)
        console = random.randint(_REDIS_PORT_MIN, _REDIS_PORT_MAX)
        if console == port:
            continue
        proc = subprocess.Popen(
            [
                str(binary),
                "server",
                str(data),
                "--address",
                f"127.0.0.1:{port}",
                "--console-address",
                f"127.0.0.1:{console}",
            ],
            env={
                **os.environ,
                "MINIO_ROOT_USER": "minioadmin",
                "MINIO_ROOT_PASSWORD": "minioadmin",
                "MINIO_REGION": "ap-northeast-1",
                "MINIO_SITE_REGION": "ap-northeast-1",
            },
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.time() + 20
        while time.time() < deadline:
            if _port_open(port):
                return proc, port
            if proc.poll() is not None:
                last_error = "MinIO завершился"
                break
            time.sleep(0.2)
        else:
            proc.kill()
            last_error = "MinIO не открыл порт"
        if proc.poll() is None:
            proc.kill()
    pytest.skip(last_error)


@pytest.fixture(scope="session")
def minio_endpoint(tmp_path_factory, worker_id, redis86_url):
    del redis86_url
    explicit = os.environ.get("FAS_TEST_MINIO")
    if explicit:
        yield explicit.rstrip("/")
        return
    binary = Path("/tmp/minio")
    if not binary.is_file():
        pytest.skip("бинарник MinIO не найден")
    data = tmp_path_factory.mktemp(f"minio-{worker_id}")
    proc, port = _start_minio(binary, data)
    endpoint = f"http://127.0.0.1:{port}"
    import boto3

    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id="minioadmin",
        aws_secret_access_key="minioadmin",
        region_name="ap-northeast-1",
    )
    buckets = {item["Name"] for item in client.list_buckets().get("Buckets", [])}
    if "fas" not in buckets:
        client.create_bucket(
            Bucket="fas",
            CreateBucketConfiguration={"LocationConstraint": "ap-northeast-1"},
        )
    yield endpoint
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.fixture
async def s3_store(minio_endpoint, tmp_path):
    settings = s3_settings(tmp_path, minio_endpoint, bucket=f"fas-{os.getpid()}")
    # общий бакет fas: префикс уникален на тест
    settings = settings.model_copy(
        update={
            "fas_s3_bucket": "fas",
            "fas_s3_prefix": f"t{os.getpid()}{id(tmp_path)}",
        }
    )
    store = S3Store(
        bucket=settings.fas_s3_bucket,
        prefix=settings.fas_s3_prefix,
        endpoint=settings.fas_s3_endpoint,
        region=settings.fas_s3_region,
        access_key=settings.fas_s3_access_key or "",
        secret_key=settings.fas_s3_secret_key or "",
    )
    await store.selftest()
    yield store
    await store.delete_prefix("")
