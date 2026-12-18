"""API и воркер собирают один граф FasService. Redis и Docker здесь не открываются."""

from __future__ import annotations

import asyncio
from pathlib import Path

import anyio
import pytest

from finance_analysis.adapters.builder.fixture import FixtureBuilder
from finance_analysis.adapters.builder.http import HttpBuilder
from finance_analysis.adapters.ml.cluster import HdbscanCluster
from finance_analysis.adapters.queue import runtime as runtime_mod
from finance_analysis.adapters.queue.runtime import WorkerRuntime
from finance_analysis.adapters.storage.parquet_io import PyarrowParquet
from finance_analysis.adapters.storage.trace_pointer import DuckDBTracePointer
from finance_analysis.adapters.storage.trace_retention import S3GovernanceRetainer
from finance_analysis.adapters.vector.numpy_index import NumpyIndex
from finance_analysis.adapters.wren.query import WrenQuery
from finance_analysis.application.ports import Models
from finance_analysis.settings import Settings

_SRC = Path(__file__).resolve().parents[2] / "src"


def _settings(tmp_path: Path) -> Settings:
    """Локальный профиль. Аргументы конструктора перекрывают переменные процесса."""

    return Settings(
        _env_file=None,
        FAS_DATA_DIR=str(tmp_path / "data"),
        FAS_REDIS_URL="redis://compose-service.invalid/0",
        FAS_S3_BUCKET=None,
        FAS_S3_ENDPOINT=None,
        FAS_S3_ACCESS_KEY=None,
        FAS_S3_SECRET_KEY=None,
        FAS_TRACE_RETENTION="analysis",
    )


def _types(service) -> tuple:
    models = tuple(
        getattr(service.models, name) is None
        for name in ("embed", "rerank", "clm", "llm")
    )
    retainer = None if service.trace_retainer is None else type(service.trace_retainer)
    return (
        type(service.parquet),
        type(service.builder),
        type(service.query),
        type(service.models),
        type(service.examples._index),
        type(service.learning.cluster),
        type(service.trace_pointer),
        retainer,
        models,
    )


def _owns(service, store, support, cpu) -> None:
    assert service.store is store
    assert service.support is support
    assert service._cpu is cpu
    assert service.jobs is None
    assert service.learning.on_release == service.begin_remap
    assert service.learning.calibrators is service.calibrators
    assert isinstance(service.parquet, PyarrowParquet)
    assert isinstance(service.query, WrenQuery)
    assert isinstance(service.models, Models)
    assert isinstance(service.examples._index, NumpyIndex)
    assert isinstance(service.learning.cluster, HdbscanCluster)
    assert isinstance(service.trace_pointer, DuckDBTracePointer)
    assert service.trace_retainer is None


async def _stop(service) -> None:
    service.draining = True
    tasks = list(service._tasks)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def test_cpu_is_keyword_only() -> None:
    from finance_analysis.bootstrap import compose_service

    with pytest.raises(TypeError):
        compose_service(object(), object(), object(), object())


async def test_two_calls_build_the_same_collaborator_graph(
    tmp_path, monkeypatch
) -> None:
    from finance_analysis.bootstrap import compose_service

    monkeypatch.delenv("FAS_FIXTURE_DIR", raising=False)
    settings = _settings(tmp_path)
    cpu = anyio.CapacityLimiter(1)
    left_store, right_store = object(), object()
    left_support, right_support = object(), object()

    left = compose_service(settings, left_store, left_support, cpu=cpu)
    right = compose_service(settings, right_store, right_support, cpu=cpu)

    assert _types(left) == _types(right)
    assert isinstance(left.builder, HttpBuilder)
    assert left.builder._cpu is cpu
    assert right.builder._cpu is cpu
    _owns(left, left_store, left_support, cpu)
    _owns(right, right_store, right_support, cpu)
    assert (
        left.trace_pointer.path == Path(settings.fas_data_dir) / "trace_pointer.duckdb"
    )

    fixture = tmp_path / "fixtures"
    fixture.mkdir()
    monkeypatch.setenv("FAS_FIXTURE_DIR", str(fixture))
    built = compose_service(settings, left_store, left_support, cpu=cpu)
    assert isinstance(built.builder, FixtureBuilder)
    assert built.builder.root == fixture
    assert built._cpu is cpu
    assert built.jobs is None


async def test_local_profile_ignores_process_s3(tmp_path, monkeypatch) -> None:
    from finance_analysis.bootstrap import compose_service

    monkeypatch.delenv("FAS_FIXTURE_DIR", raising=False)
    monkeypatch.setenv("FAS_S3_BUCKET", "leak")
    monkeypatch.setenv("FAS_S3_ENDPOINT", "http://s3.invalid")
    monkeypatch.setenv("FAS_S3_ACCESS_KEY", "leak-key")
    monkeypatch.setenv("FAS_S3_SECRET_KEY", "leak-secret")
    monkeypatch.setenv("FAS_TRACE_RETENTION", "days:1")
    service = compose_service(
        _settings(tmp_path), object(), object(), cpu=anyio.CapacityLimiter(1)
    )
    assert service.trace_retainer is None


async def test_s3_profile_opens_governance_retainer(tmp_path, monkeypatch) -> None:
    from finance_analysis.bootstrap import compose_service

    monkeypatch.delenv("FAS_FIXTURE_DIR", raising=False)
    settings = Settings(
        _env_file=None,
        FAS_DATA_DIR=str(tmp_path / "data"),
        FAS_REDIS_URL="redis://compose-service.invalid/0",
        FAS_S3_BUCKET="traces",
        FAS_S3_PREFIX="fas",
        FAS_S3_ENDPOINT="http://s3.invalid",
        FAS_S3_ACCESS_KEY="key",
        FAS_S3_SECRET_KEY="secret",
        FAS_TRACE_RETENTION="days:1",
    )
    service = compose_service(
        settings, object(), object(), cpu=anyio.CapacityLimiter(1)
    )
    assert isinstance(service.trace_retainer, S3GovernanceRetainer)
    assert service.trace_retainer.bucket == "traces"
    assert service.trace_retainer.prefix == "fas"
    assert service.trace_retainer.endpoint == "http://s3.invalid"


class _Support:
    def __init__(self) -> None:
        self.sets = 0

    async def ping(self) -> bool:
        return True

    async def server_version(self) -> str:
        return "8.6.5"

    async def cache_set(self, key, value, ttl) -> None:
        del key, value, ttl
        self.sets += 1

    async def close(self) -> None:
        return None


class _Jobs:
    def __init__(self) -> None:
        self.started = 0

    async def startup(self) -> None:
        self.started += 1

    async def shutdown(self) -> None:
        return None


async def test_api_and_worker_share_the_graph_and_keep_separate_ownership(
    tmp_path, monkeypatch
) -> None:
    import finance_analysis.main as main_mod
    from finance_analysis.adapters.queue.maintenance import learning as learning_tasks
    from finance_analysis.application.service import FasService
    from finance_analysis.bootstrap import compose_service
    from finance_analysis.main import assemble

    monkeypatch.delenv("FAS_FIXTURE_DIR", raising=False)
    settings = _settings(tmp_path)
    api_store, worker_store = object(), object()
    api_support, worker_locks = _Support(), _Support()
    jobs = _Jobs()
    opened: list[str] = []
    storages: list[object] = []
    connects: list[object] = []

    async def fake_storage(given):
        storages.append(given)
        return api_store

    def fake_connect(given):
        connects.append(given)
        return api_support

    async def fake_open(given):
        del given
        opened.append("jobs")
        return jobs

    monkeypatch.setattr(main_mod, "open_storage", fake_storage)
    monkeypatch.setattr(main_mod.RedisRuntime, "connect", fake_connect)
    monkeypatch.setattr(main_mod.TaskiqJobs, "open", fake_open)

    service, support = await assemble(settings)
    assert support is api_support
    assert service.store is api_store
    assert service.support is api_support
    assert service.jobs is jobs
    assert jobs.started == 1
    assert isinstance(service.builder, HttpBuilder)
    assert service.builder._cpu is service._cpu

    runtime = WorkerRuntime(
        settings=settings,
        redis=object(),
        store=worker_store,
        schedule=None,
        broker=None,
        locks=worker_locks,
        service_factory=compose_service,
    )
    held: list[object] = []
    real_hold = FasService.hold_owner

    def spy_hold(self):
        held.append(self)
        return real_hold(self)

    monkeypatch.setattr(FasService, "hold_owner", spy_hold)
    previous = runtime_mod.RUNTIME
    runtime_mod.RUNTIME = runtime
    worker = None
    shared_cpu = None
    try:
        worker = await runtime_mod.current_worker_service()
        again = await runtime_mod.current_worker_service()
        shared_cpu = learning_tasks._CPU[id(runtime)]
    finally:
        runtime_mod.RUNTIME = previous
        learning_tasks._SERVICE.pop(id(runtime), None)
        learning_tasks._CPU.pop(id(runtime), None)
        learning_tasks._MODELS.pop(id(runtime), None)
        if worker is not None:
            await _stop(worker)

    assert again is worker
    assert held == [worker, worker]
    assert worker_locks.sets == 2
    assert _types(service) == _types(worker)
    assert worker.store is worker_store
    assert worker.support is worker_locks
    assert worker.store is not service.store
    assert worker.support is not service.support
    assert worker._cpu is shared_cpu
    assert worker._cpu is not service._cpu
    assert worker.builder._cpu is worker._cpu
    assert worker.jobs is None
    from finance_analysis.application.operations import Operations
    from finance_analysis.application.queries import Queries
    from finance_analysis.application.stage_registry import STAGE_CALLS

    assert isinstance(service.ops, Operations)
    assert isinstance(worker.ops, Operations)
    assert service.ops is not worker.ops
    assert isinstance(service.queries, Queries)
    assert isinstance(worker.queries, Queries)
    assert service.queries is not worker.queries
    assert service.queries.books is service.books
    assert service.queries.query is service.query
    assert worker.queries.books is worker.books
    assert worker.queries.query is worker.query
    assert service.ops.instance_id != worker.ops.instance_id
    assert set(service.stages) == set(STAGE_CALLS)
    assert set(worker.stages) == set(STAGE_CALLS)
    assert service.stages is not worker.stages
    paired = (
        ("glossary.transition", FasService.perform_glossary_transition),
        ("glossary.decide", FasService.perform_proposal_decision),
        ("glossary.remap", FasService.perform_glossary_remap),
        ("mapping.infer", FasService.perform_mapping_infer),
        ("analysis.full", FasService.perform_analysis_full),
        ("analysis.audit", FasService.perform_analysis_audit),
        ("analysis.ratios", FasService.perform_analysis_ratios),
        ("analysis.impact", FasService.perform_analysis_impact),
    )
    for name, method in paired:
        assert service.stages[name].__func__ is method
        assert worker.stages[name].__func__ is method
        assert service.stages[name].__self__ is service
        assert worker.stages[name].__self__ is worker
    assert opened == ["jobs"]
    assert storages == [settings]
    assert connects == [settings]
    _owns(worker, worker_store, worker_locks, worker._cpu)


def test_fas_service_constructor_lives_only_in_bootstrap() -> None:
    hits = []
    for path in sorted(_SRC.rglob("*.py")):
        if "FasService(" in path.read_text(encoding="utf-8"):
            hits.append(path.relative_to(_SRC).as_posix())
    assert hits == ["finance_analysis/bootstrap.py"]
