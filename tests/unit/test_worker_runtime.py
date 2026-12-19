"""WorkerRuntime: фабрика сервиса обязательна, метод собирает сервис на своём состоянии."""

import inspect
from types import SimpleNamespace
from typing import get_type_hints

import pytest

from finance_analysis.adapters.queue import runtime as runtime_mod
from finance_analysis.adapters.queue.runtime import (
    ServiceFactory,
    WorkerRuntime,
    configure,
)


def _unused_factory(*_args, **_kwargs):
    raise AssertionError("service factory should not run")


def _runtime(**overrides):
    values = {
        "settings": SimpleNamespace(cpu_threads=1),
        "redis": object(),
        "store": object(),
        "schedule": None,
        "broker": None,
        "locks": object(),
        "service_factory": _unused_factory,
    }
    values.update(overrides)
    return WorkerRuntime(**values)


def test_service_factory_is_explicitly_required():
    runtime_param = inspect.signature(WorkerRuntime).parameters["service_factory"]
    assert runtime_param.default is inspect.Parameter.empty
    assert WorkerRuntime.__annotations__["service_factory"] == "ServiceFactory"
    assert get_type_hints(WorkerRuntime)["service_factory"] == ServiceFactory
    configure_param = inspect.signature(configure).parameters["service_factory"]
    assert configure_param.default is inspect.Parameter.empty
    with pytest.raises(TypeError):
        WorkerRuntime(
            settings=SimpleNamespace(cpu_threads=1),
            redis=object(),
            store=object(),
            schedule=None,
            broker=None,
            locks=object(),
        )
    with pytest.raises(TypeError):
        configure(
            settings=SimpleNamespace(cpu_threads=1),
            redis=object(),
            store=object(),
            schedule=None,
            broker=None,
            locks=object(),
        )


def test_configure_rejects_a_missing_service_factory():
    with pytest.raises(TypeError):
        configure(
            settings=SimpleNamespace(cpu_threads=1),
            redis=object(),
            store=object(),
            schedule=None,
            broker=None,
            locks=object(),
            service_factory=None,
        )


def test_direct_runtime_rejects_a_missing_service_factory():
    with pytest.raises(TypeError):
        WorkerRuntime(
            settings=SimpleNamespace(cpu_threads=1),
            redis=object(),
            store=object(),
            schedule=None,
            broker=None,
            locks=object(),
            service_factory=None,
        )


@pytest.mark.asyncio
async def test_worker_service_uses_its_own_runtime(monkeypatch):
    seen = {}

    class _Service:
        def __init__(self, settings, store, locks, *, cpu, models):
            seen["settings"] = settings
            seen["store"] = store
            seen["locks"] = locks
            seen["cpu"] = cpu
            seen["models"] = models
            self.builder = SimpleNamespace(aclose=_aclose)

        async def refresh_owner_lease(self):
            return None

        def hold_owner(self):
            return None

    async def _aclose():
        return None

    def factory(settings, store, locks, *, cpu, models):
        return _Service(settings, store, locks, cpu=cpu, models=models)

    own = _runtime(
        settings=SimpleNamespace(cpu_threads=2, name="own"),
        store=object(),
        locks=object(),
        service_factory=factory,
    )
    other = _runtime(
        settings=SimpleNamespace(cpu_threads=1, name="other"),
        store=object(),
        locks=object(),
        service_factory=_unused_factory,
    )
    monkeypatch.setattr(runtime_mod, "RUNTIME", other)
    monkeypatch.setattr(
        runtime_mod, "build_models", lambda settings: ("models", settings.name)
    )
    previous_service = dict(runtime_mod._SERVICE)
    previous_cpu = dict(runtime_mod._CPU)
    previous_models = dict(runtime_mod._MODELS)
    runtime_mod._SERVICE.clear()
    runtime_mod._CPU.clear()
    runtime_mod._MODELS.clear()
    try:
        service = await own.worker_service()
    finally:
        runtime_mod._SERVICE.clear()
        runtime_mod._SERVICE.update(previous_service)
        runtime_mod._CPU.clear()
        runtime_mod._CPU.update(previous_cpu)
        runtime_mod._MODELS.clear()
        runtime_mod._MODELS.update(previous_models)
    assert service.builder is not None
    assert seen["settings"] is own.settings
    assert seen["store"] is own.store
    assert seen["locks"] is own.locks
    assert seen["models"] == ("models", "own")
