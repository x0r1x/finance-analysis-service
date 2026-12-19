"""Задачи обучения глоссария (§4.13.5): cluster_unmapped и glossary_mine — `batch`, слияние — `maintenance`.

Все задачи идемпотентны: повтор даёт те же предложения (дедупликация по кластеру и метке).
"""

from __future__ import annotations

from contextlib import AsyncExitStack

from finance_analysis.adapters.ml import HdbscanCluster
from finance_analysis.adapters.queue import runtime as runtime_mod
from finance_analysis.adapters.queue.names import (
    CLUSTER_TASK,
    COMPACT_TASK,
    MINE_TASK,
    RECALIBRATE_TASK,
)
from finance_analysis.adapters.queue.runtime import (
    CACHE,
    CPU,
    MODELS,
    SERVICE,
    lock,
    shared_cpu,
    take_models,
)
from finance_analysis.adapters.storage import PyarrowParquet
from finance_analysis.adapters.vector.numpy_index import NumpyIndex
from finance_analysis.application.calibrators import CalibratorStore
from finance_analysis.application.examples import ExampleStore
from finance_analysis.application.glossary import GlossaryStore
from finance_analysis.application.learning import Learning
from finance_analysis.domain.periods import package_of


async def _learning() -> tuple[Learning, GlossaryStore, CalibratorStore]:
    async with lock():
        return _learning_cached()


def _learning_cached() -> tuple[Learning, GlossaryStore, CalibratorStore]:
    rt = runtime_mod.RUNTIME
    if rt is None:
        raise RuntimeError("worker runtime не привязан")
    cached = CACHE.get(id(rt))
    if cached:
        return cached
    settings = rt.settings
    parquet = PyarrowParquet()
    models, _created = take_models(settings)
    glossary = GlossaryStore(
        rt.store,
        rt.locks,
        lock_ttl_ms=settings.lock_ttl_ms,
        model_type_max_labels=settings.model_type_max_labels,
    )
    examples = ExampleStore(
        rt.store,
        parquet,
        NumpyIndex(),
        model=settings.embed_model if models.embed else "",
    )
    learning = Learning(
        rt.store,
        parquet,
        glossary,
        examples,
        models,
        HdbscanCluster(),
        settings,
        cpu=shared_cpu(settings),
    )
    built = (learning, glossary, CalibratorStore(rt.store))
    CACHE.clear()
    CACHE[id(rt)] = built
    return built


async def _active(glossary: GlossaryStore):
    """Активный пакет. Без головы — `NotFound`; git-базу не публикует."""

    state = await glossary.ensure()
    document = await glossary.document(state["active"])
    return package_of(document), document


async def cluster_unmapped() -> dict:
    learning, glossary, _cal = await _learning()
    package, _document = await _active(glossary)
    return await learning.cluster_unmapped(package)


async def shutdown_cached() -> None:
    """Останавливает сервис воркера до закрытия замков Redis."""

    async with lock():
        await _shutdown_cached()


async def _shutdown_cached() -> None:
    rt = runtime_mod.RUNTIME
    key = id(rt) if rt is not None else None
    service = SERVICE.pop(key, None) if key is not None else None
    cached = CACHE.pop(key, None) if key is not None else None
    if key is not None:
        CPU.pop(key, None)
        MODELS.pop(key, None)
    from finance_analysis.adapters.ml import close_models

    learning = cached[0] if isinstance(cached, tuple) and cached else None
    learning_models = getattr(learning, "models", None)
    service_models = getattr(service, "models", None)

    async def close_service_models() -> None:
        if service_models is not None:
            await close_models(service_models)

    async def close_learning_models() -> None:
        if learning_models is not None and learning_models is not service_models:
            await close_models(learning_models)

    async def close_builder() -> None:
        if service is not None:
            await service.builder.aclose()

    async with AsyncExitStack() as stack:
        stack.push_async_callback(close_builder)
        stack.push_async_callback(close_learning_models)
        stack.push_async_callback(close_service_models)
        if service is not None:
            service.draining = True
            await service.settle()


async def glossary_mine() -> dict:
    service = await runtime_mod.current_worker_service()
    package, document = await _active(service.glossary)
    return await service.learning.mine(package, document)


async def compact_learning() -> dict:
    learning, _glossary, _cal = await _learning()
    return await learning.compact()


async def recalibrate() -> dict:
    """Обучает калибратор-кандидат; активирует его только `fas calibrator activate` (§5.6)."""

    learning, _glossary, calibrators = await _learning()
    rt = runtime_mod.RUNTIME
    if rt is None:
        raise RuntimeError("worker runtime не привязан")
    body = await calibrators.train(
        await learning.examples.all_rows(), max_risk=rt.settings.calibrator_max_risk
    )
    return {"version": body["version"], "metrics": body["metrics"]}


def register_learning(
    broker, *, schedules: bool, settings, batch: str, maintenance: str
) -> None:
    plan = [
        (
            cluster_unmapped,
            CLUSTER_TASK,
            batch,
            getattr(settings, "unmapped_cluster_cron", None),
        ),
        (
            glossary_mine,
            MINE_TASK,
            batch,
            getattr(settings, "glossary_mine_cron", None),
        ),
        (
            compact_learning,
            COMPACT_TASK,
            maintenance,
            getattr(settings, "compact_cron", None),
        ),
        (recalibrate, RECALIBRATE_TASK, batch, None),
    ]
    for function, name, queue, cron in plan:
        if schedules and cron:
            broker.register_task(
                function, task_name=name, schedule=[{"cron": cron}], queue_name=queue
            )
        else:
            broker.register_task(function, task_name=name, queue_name=queue)
