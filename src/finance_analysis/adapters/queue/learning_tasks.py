"""Задачи обучения глоссария (§4.13.5): cluster_unmapped и glossary_mine — `batch`, слияние — `maintenance`.

Все задачи идемпотентны: повтор даёт те же предложения (дедупликация по кластеру и метке).
"""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack

import anyio

from finance_analysis.adapters.ml import HdbscanCluster, build_models
from finance_analysis.adapters.queue import runtime as runtime_mod
from finance_analysis.adapters.storage.parquet_io import PyarrowParquet
from finance_analysis.adapters.vector.numpy_index import NumpyIndex
from finance_analysis.application.calibrators import CalibratorStore
from finance_analysis.application.examples import ExampleStore
from finance_analysis.application.glossary import GlossaryStore
from finance_analysis.application.learning import Learning
from finance_analysis.application.service import FasService
from finance_analysis.bootstrap import compose_service
from finance_analysis.domain.periods import package_of

CLUSTER_TASK = "fas.cluster_unmapped"
MINE_TASK = "fas.glossary_mine"
COMPACT_TASK = "fas.compact_learning"
RECALIBRATE_TASK = "fas.recalibrate"

_CACHE: dict = {}
_SERVICE: dict = {}
_CPU: dict = {}
_MODELS: dict = {}
_LAZY: asyncio.Lock | None = None
_LAZY_LOOP: asyncio.AbstractEventLoop | None = None


def _lock() -> asyncio.Lock:
    """Замок текущего цикла. Следующий цикл тестов получает свой."""

    global _LAZY, _LAZY_LOOP
    loop = asyncio.get_running_loop()
    if _LAZY is None or _LAZY_LOOP is not loop:
        _LAZY = asyncio.Lock()
        _LAZY_LOOP = loop
    return _LAZY


def _shared_cpu(settings):
    """Один ограничитель на процесс воркера. Второй с тем же числом — уже не потолок."""

    rt = runtime_mod.RUNTIME
    key = id(rt) if rt is not None else id(settings)
    found = _CPU.get(key)
    if found is None:
        found = anyio.CapacityLimiter(settings.cpu_threads)
        _CPU[key] = found
    return found


def _take_models(settings):
    """Один Models на процесс. Вызывающий уже держит _lock()."""

    key = id(runtime_mod.RUNTIME)
    found = _MODELS.get(key)
    if found is not None:
        return found, False
    found = build_models(settings)
    _MODELS[key] = found
    return found, True


async def _learning() -> tuple[Learning, GlossaryStore, CalibratorStore]:
    async with _lock():
        return _learning_cached()


def _learning_cached() -> tuple[Learning, GlossaryStore, CalibratorStore]:
    rt = runtime_mod.RUNTIME
    if rt is None:
        raise RuntimeError("worker runtime не привязан")
    cached = _CACHE.get(id(rt))
    if cached:
        return cached
    settings = rt.settings
    parquet = PyarrowParquet()
    models, _created = _take_models(settings)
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
        cpu=_shared_cpu(settings),
    )
    built = (learning, glossary, CalibratorStore(rt.store))
    _CACHE.clear()
    _CACHE[id(rt)] = built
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

    async with _lock():
        await _shutdown_cached()


async def _shutdown_cached() -> None:
    rt = runtime_mod.RUNTIME
    key = id(rt) if rt is not None else None
    service = _SERVICE.pop(key, None) if key is not None else None
    cached = _CACHE.pop(key, None) if key is not None else None
    if key is not None:
        _CPU.pop(key, None)
        _MODELS.pop(key, None)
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


async def _mine_service() -> FasService:
    """Собирает сервис фасада на хранилище воркера и возвращает его.

    Ночной разбор предложений и шаги глоссария и подбора идут через этот
    сервис: у него те же книги, глоссарий и замки, что у воркера. Повторный
    вызов возвращает уже собранный экземпляр. Сервис держит аренду владельца
    `fas:api:{id}`, чтобы проверка сирот на API не закрыла его операции как
    прерванные перезапуском. Метку живости самого шага пишет очередь, не этот
    метод.
    """

    async with _lock():
        rt = runtime_mod.RUNTIME
        if rt is None:
            raise RuntimeError("worker runtime не привязан")
        key = id(rt)
        cached = _SERVICE.get(key)
        if cached:
            await cached.refresh_owner_lease()
            cached.hold_owner()
            return cached
        settings = rt.settings
        cpu = _shared_cpu(settings)
        models, created = _take_models(settings)
        from finance_analysis.adapters.ml import close_models

        async with AsyncExitStack() as stack:
            if created:
                stack.push_async_callback(close_models, models)
                stack.callback(_MODELS.pop, key, None)
            service = compose_service(settings, rt.store, rt.locks, cpu=cpu, models=models)
            stack.push_async_callback(service.builder.aclose)
            await service.refresh_owner_lease()
            service.hold_owner()
            _SERVICE.clear()
            _SERVICE[key] = service
            stack.pop_all()
            return service


async def glossary_mine() -> dict:
    service = await _mine_service()
    package, document = await _active(service.glossary)
    return await service.learning.mine(package, document)


async def compact_learning() -> dict:
    learning, _glossary, _cal = await _learning()
    return await learning.compact()


async def recalibrate() -> dict:
    """Обучает калибратор-кандидат; активирует его только `fas calibrator activate` (§5.6)."""

    learning, _glossary, calibrators = await _learning()
    rt = runtime_mod.RUNTIME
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
