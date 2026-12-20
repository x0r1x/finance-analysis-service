"""Сбой одного ресурса не пропускает закрытие остальных."""

import asyncio
from types import SimpleNamespace

import pytest
import redis.asyncio as redis_async

from finance_analysis.adapters.queue import INTERACTIVE, TaskiqJobs
from finance_analysis.adapters.queue import runtime as runtime_mod
from finance_analysis.cli import _requeue, _with_service
from finance_analysis.domain.book import Actor
from finance_analysis.domain.kernel import DependencyUnavailable
from finance_analysis.settings import Settings


def _settings(tmp_path) -> Settings:
    return Settings(
        FAS_REDIS_URL="redis://127.0.0.1:1/0", FAS_DATA_DIR=str(tmp_path / "data")
    )


async def test_assemble_closes_opened_resources_when_jobs_fail(monkeypatch, tmp_path):
    import finance_analysis.main as main_mod

    closed: list[str] = []

    class Support:
        async def ping(self):
            return True

        async def server_version(self):
            return "8.6.7"

        async def close(self):
            closed.append("support")

    class Jobs:
        async def startup(self):
            raise RuntimeError("startup")

        async def shutdown(self):
            closed.append("jobs")

    service = SimpleNamespace(
        builder=SimpleNamespace(aclose=_record(closed, "builder")),
        models=object(),
        jobs=None,
    )

    async def storage(_settings):
        return object()

    async def open_jobs(_settings):
        return Jobs()

    monkeypatch.setattr(main_mod, "open_storage", storage)
    monkeypatch.setattr(main_mod.RedisRuntime, "connect", lambda _settings: Support())
    monkeypatch.setattr(main_mod, "compose_service", lambda *_args, **_kwargs: service)
    monkeypatch.setattr(main_mod, "close_models", _record(closed, "models"))
    monkeypatch.setattr(main_mod.TaskiqJobs, "open", open_jobs)

    with pytest.raises(RuntimeError, match="startup"):
        await main_mod.assemble(_settings(tmp_path))
    assert closed == ["jobs", "models", "builder", "support"]


async def test_watch_glossary_reconnects_after_redis_error():
    import finance_analysis.main as main_mod

    seen: list[str] = []

    class Support:
        def __init__(self):
            self.calls = 0

        async def cache_get(self, _key):
            return None

        async def messages(self, _channel):
            self.calls += 1
            if self.calls == 1:
                raise redis_async.RedisError("pubsub down")
            yield "v2"
            await asyncio.Event().wait()

    async def catch(version):
        seen.append(version)

    task = asyncio.create_task(
        main_mod._watch_glossary(SimpleNamespace(catch_glossary=catch), Support())
    )
    try:
        for _ in range(40):
            if seen == ["v2"]:
                break
            await asyncio.sleep(0.05)
        assert seen == ["v2"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_lifespan_shutdown_continues_when_pubsub_fails(monkeypatch, tmp_path):
    import finance_analysis.main as main_mod

    closed: list[str] = []

    async def broken_watch(_service, _support):
        try:
            await asyncio.Event().wait()
        finally:
            raise redis_async.RedisError("pubsub")

    class Jobs:
        async def shutdown(self):
            closed.append("jobs")

    service = SimpleNamespace(
        jobs=Jobs(),
        models=object(),
        builder=SimpleNamespace(aclose=_record(closed, "builder")),
        draining=False,
        sweep_orphans=_ok,
        recover_semantic_model=_ok,
        refresh_owner_lease=_ok,
        hold_owner=lambda: None,
        settle=_record(closed, "settle"),
        ready=_async_value({"status": "ok"}),
    )
    support = SimpleNamespace(close=_record(closed, "support"))

    async def assemble(_settings):
        return service, support

    monkeypatch.setattr(main_mod, "assemble", assemble)
    monkeypatch.setattr(main_mod, "_watch_glossary", broken_watch)
    monkeypatch.setattr(main_mod, "close_models", _record(closed, "models"))
    monkeypatch.setattr(
        main_mod, "stop_for_serve", lambda _supervisor: closed.append("children")
    )

    app = SimpleNamespace(state=SimpleNamespace())
    async with main_mod.app_lifespan(_settings(tmp_path), object())(app):
        assert app.state.service is service
    assert closed == ["settle", "models", "jobs", "support", "builder", "children"]


async def test_worker_clears_runtime_after_cached_service(monkeypatch, tmp_path):
    from finance_analysis.adapters.queue import worker as worker_mod

    order: list[str] = []
    locks = SimpleNamespace(
        redis=object(),
        server_version=_async_value("8.6.7"),
        close=_record(order, "locks"),
    )

    class Broker:
        consumer_name = "worker-1"

        def __init__(self, *_args, **_kwargs):
            pass

        def add_middlewares(self, *_args, **_kwargs):
            pass

        async def startup(self):
            order.append("broker-up")

        async def shutdown(self):
            order.append("broker")

    class Schedule:
        async def shutdown(self):
            order.append("schedule")

    class Receiver:
        def __init__(self, *_args, **_kwargs):
            pass

        async def listen(self, _stop):
            order.append("listen")
            assert runtime_mod.RUNTIME is not None

    async def shutdown_cached():
        order.append("cached")
        assert runtime_mod.RUNTIME is not None

    monkeypatch.setattr(worker_mod.RedisRuntime, "connect", lambda _settings: locks)
    monkeypatch.setattr(worker_mod, "open_schedule", lambda _url: Schedule())
    monkeypatch.setattr(worker_mod, "open_storage", _async_value(object()))
    monkeypatch.setattr(worker_mod, "build_broker", lambda *_args, **_kwargs: Broker())
    monkeypatch.setattr(worker_mod, "shutdown_cached", shutdown_cached)
    monkeypatch.setattr(worker_mod, "Receiver", Receiver)
    monkeypatch.setattr(
        asyncio.get_running_loop(), "add_signal_handler", lambda *_args: None
    )
    runtime_mod.RUNTIME = object()
    try:
        await worker_mod.serve(
            _settings(tmp_path),
            queue=INTERACTIVE,
            max_async_tasks=1,
            ready_path=str(tmp_path / "ready"),
        )
        assert runtime_mod.RUNTIME is None
    finally:
        runtime_mod.RUNTIME = None
    assert order.index("cached") < order.index("locks")
    assert order.index("listen") < order.index("cached")


@pytest.mark.parametrize("fails", ["startup", "ready"])
async def test_worker_clears_runtime_when_startup_or_ready_file_fails(
    monkeypatch, tmp_path, fails
):
    from finance_analysis.adapters.queue import worker as worker_mod

    order: list[str] = []
    locks = SimpleNamespace(
        redis=object(),
        server_version=_async_value("8.6.7"),
        close=_record(order, "locks"),
    )

    class Broker:
        consumer_name = "worker-1"

        async def startup(self):
            order.append("broker-up")
            assert runtime_mod.RUNTIME is not None
            if fails == "startup":
                raise RuntimeError("startup")

        async def shutdown(self):
            order.append("broker")

    class Schedule:
        async def shutdown(self):
            order.append("schedule")

    async def shutdown_cached():
        order.append("cached")
        assert runtime_mod.RUNTIME is not None

    monkeypatch.setattr(worker_mod.RedisRuntime, "connect", lambda _settings: locks)
    monkeypatch.setattr(worker_mod, "open_schedule", lambda _url: Schedule())
    monkeypatch.setattr(worker_mod, "open_storage", _async_value(object()))
    monkeypatch.setattr(worker_mod, "build_broker", lambda *_args, **_kwargs: Broker())
    monkeypatch.setattr(worker_mod, "shutdown_cached", shutdown_cached)
    runtime_mod.RUNTIME = object()
    ready = tmp_path if fails == "ready" else tmp_path / "ready"
    try:
        with pytest.raises(RuntimeError if fails == "startup" else OSError):
            await worker_mod.serve(
                _settings(tmp_path),
                queue=INTERACTIVE,
                max_async_tasks=1,
                ready_path=str(ready),
            )
        assert runtime_mod.RUNTIME is None
    finally:
        runtime_mod.RUNTIME = None
    assert order[:2] == ["broker-up", "cached"]
    assert order.index("cached") < order.index("locks")


async def test_shutdown_cached_stops_owner_models_and_builder():
    from finance_analysis.adapters.queue import learning as learning_tasks

    closed: list[str] = []
    service = SimpleNamespace(
        draining=False,
        models=object(),
        builder=SimpleNamespace(aclose=_record(closed, "builder")),
        settle=_record(closed, "settle"),
    )
    runtime = object()
    previous = runtime_mod.RUNTIME
    runtime_mod.RUNTIME = runtime
    learning_tasks.SERVICE[id(runtime)] = service
    learning_tasks.CACHE[id(runtime)] = object()
    learning_tasks.CPU[id(runtime)] = object()

    async def close_models(_models):
        closed.append("models")

    from finance_analysis.adapters import ml

    original = getattr(ml, "close_models", None)
    ml.close_models = close_models
    try:
        await learning_tasks.shutdown_cached()
    finally:
        if original is None:
            del ml.close_models
        else:
            ml.close_models = original
        runtime_mod.RUNTIME = previous
        learning_tasks.SERVICE.pop(id(runtime), None)
        learning_tasks.CACHE.pop(id(runtime), None)
        learning_tasks.CPU.pop(id(runtime), None)
    assert service.draining is True
    assert closed == ["settle", "models", "builder"]
    assert id(runtime) not in learning_tasks.SERVICE


async def test_shutdown_cached_closes_learning_models_when_settle_fails():
    from finance_analysis.adapters import ml
    from finance_analysis.adapters.queue import learning as learning_tasks

    closed: list[str] = []
    service = SimpleNamespace(
        draining=False,
        models="service-models",
        builder=SimpleNamespace(aclose=_record(closed, "builder")),
    )

    async def settle():
        closed.append("settle")
        raise RuntimeError("settle")

    service.settle = settle
    learning = SimpleNamespace(models="learning-models")
    runtime = object()
    previous = runtime_mod.RUNTIME
    runtime_mod.RUNTIME = runtime
    learning_tasks.SERVICE[id(runtime)] = service
    learning_tasks.CACHE[id(runtime)] = (learning, None, None)

    async def close_models(models):
        closed.append(models)

    original = getattr(ml, "close_models", None)
    ml.close_models = close_models
    try:
        with pytest.raises(RuntimeError, match="settle"):
            await learning_tasks.shutdown_cached()
    finally:
        if original is None:
            del ml.close_models
        else:
            ml.close_models = original
        runtime_mod.RUNTIME = previous
        learning_tasks.SERVICE.pop(id(runtime), None)
        learning_tasks.CACHE.pop(id(runtime), None)
    assert service.draining is True
    assert closed == ["settle", "service-models", "learning-models", "builder"]


async def test_shutdown_cached_closes_learning_models_without_a_service():
    from finance_analysis.adapters import ml
    from finance_analysis.adapters.queue import learning as learning_tasks

    closed: list[str] = []
    learning = SimpleNamespace(models="learning-models")
    runtime = object()
    previous = runtime_mod.RUNTIME
    runtime_mod.RUNTIME = runtime
    learning_tasks.CACHE[id(runtime)] = (learning, None, None)

    async def close_models(models):
        closed.append(models)

    original = getattr(ml, "close_models", None)
    ml.close_models = close_models
    try:
        await learning_tasks.shutdown_cached()
    finally:
        if original is None:
            del ml.close_models
        else:
            ml.close_models = original
        runtime_mod.RUNTIME = previous
        learning_tasks.CACHE.pop(id(runtime), None)
    assert closed == ["learning-models"]


async def test_jobs_shutdown_continues_after_a_broker_error(tmp_path):
    closed: list[str] = []

    class Broker:
        def __init__(self, name):
            self.name = name

        async def shutdown(self):
            closed.append(self.name)
            if self.name == "a":
                raise RuntimeError("broker")

    jobs = TaskiqJobs(
        _settings(tmp_path),
        object(),
        SimpleNamespace(aclose=_record(closed, "redis")),
        SimpleNamespace(shutdown=_record(closed, "schedule")),
        {"a": Broker("a"), "b": Broker("b")},
    )
    with pytest.raises(RuntimeError, match="broker"):
        await jobs.shutdown()
    assert closed == ["a", "b", "redis", "schedule"]


async def test_submit_settles_the_open_slot_when_publish_fails(monkeypatch, tmp_path):
    from finance_analysis.adapters.queue import jobs as jobs_mod

    settled: list[str] = []

    async def admit(*_args):
        return 1

    async def create_op(*_args, **_kwargs):
        return {"id": "01OP"}

    async def settle(_redis, _queue, _user, op_id):
        settled.append(op_id)

    async def publish(_channel, _message):
        raise redis_async.RedisError("publish")

    monkeypatch.setattr(jobs_mod.fairness, "admit", admit)
    monkeypatch.setattr(jobs_mod.fairness, "settle_open", settle)
    monkeypatch.setattr(jobs_mod, "create_op", create_op)
    jobs = TaskiqJobs(
        _settings(tmp_path),
        object(),
        SimpleNamespace(publish=publish),
        object(),
        {INTERACTIVE: object()},
    )
    with pytest.raises(DependencyUnavailable):
        await jobs.submit("load", {}, queue=INTERACTIVE, actor=Actor(user_id="alex"))
    assert settled == ["01OP"]


async def test_requeue_closes_jobs_when_startup_fails(monkeypatch):
    import finance_analysis.cli as cli_mod

    closed: list[str] = []

    class Jobs:
        async def startup(self):
            raise RuntimeError("startup")

        async def shutdown(self):
            closed.append("jobs")

    async def open_jobs(_settings):
        return Jobs()

    monkeypatch.setattr(cli_mod.TaskiqJobs, "open", open_jobs)
    with pytest.raises(RuntimeError, match="startup"):
        await _requeue(None)
    assert closed == ["jobs"]


async def test_with_service_closes_every_resource_when_jobs_fail(monkeypatch):
    closed: list[str] = []

    class Jobs:
        async def shutdown(self):
            closed.append("jobs")
            raise RuntimeError("jobs")

    service = SimpleNamespace(
        jobs=Jobs(),
        models=object(),
        builder=SimpleNamespace(aclose=_record(closed, "builder")),
        settle=_record(closed, "settle"),
    )
    support = SimpleNamespace(close=_record(closed, "support"))

    async def assemble(_settings):
        return service, support

    monkeypatch.setattr("finance_analysis.main.assemble", assemble)
    monkeypatch.setattr(
        "finance_analysis.adapters.ml.close_models", _record(closed, "models")
    )
    with pytest.raises(RuntimeError, match="jobs"):
        await _with_service(lambda _service: _ok())
    assert closed == ["settle", "jobs", "models", "builder", "support"]


def _record(sink: list[str], name: str):
    async def _run(*_args, **_kwargs):
        sink.append(name)

    return _run


async def _ok(*_args, **_kwargs):
    return None


def _async_value(value):
    async def _run(*_args, **_kwargs):
        return value

    return _run
