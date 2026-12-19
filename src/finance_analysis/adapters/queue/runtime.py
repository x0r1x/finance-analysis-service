"""Состояние процесса worker-а. Задаёт worker перед listen."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any

import anyio

from finance_analysis.adapters.ml import build_models
from finance_analysis.application.service import FasService

ServiceFactory = Callable[..., FasService]


@dataclass
class WorkerRuntime:
    settings: Any
    redis: object
    store: object
    schedule: object
    broker: object
    locks: object
    service_factory: ServiceFactory

    def __post_init__(self) -> None:
        if self.service_factory is None:
            raise TypeError("service_factory is required")

    async def worker_service(self) -> FasService:
        """Собирает сервис фасада на хранилище воркера и возвращает его.

        Ночной разбор предложений и шаги глоссария и подбора идут через этот
        сервис: у него те же книги, глоссарий и замки, что у воркера. Повторный
        вызов возвращает уже собранный экземпляр. Сервис держит аренду владельца
        `fas:api:{id}`, чтобы проверка сирот на API не закрыла его операции как
        прерванные перезапуском. Метку живости самого шага пишет очередь, не этот
        метод.
        """

        async with _lock():
            key = id(self)
            cached = _SERVICE.get(key)
            if cached:
                await cached.refresh_owner_lease()
                cached.hold_owner()
                return cached
            settings = self.settings
            cpu = _shared_cpu(settings, key)
            models, created = _take_models(settings, key)
            from finance_analysis.adapters.ml import close_models

            async with AsyncExitStack() as stack:
                if created:
                    stack.push_async_callback(close_models, models)
                    stack.callback(_MODELS.pop, key, None)
                service = self.service_factory(
                    settings, self.store, self.locks, cpu=cpu, models=models
                )
                stack.push_async_callback(service.builder.aclose)
                await service.refresh_owner_lease()
                service.hold_owner()
                _SERVICE.clear()
                _SERVICE[key] = service
                stack.pop_all()
                return service


RUNTIME: WorkerRuntime | None = None
_CACHE: dict = {}
_SERVICE: dict = {}
_CPU: dict = {}
_MODELS: dict = {}
_LAZY: asyncio.Lock | None = None
_LAZY_LOOP: asyncio.AbstractEventLoop | None = None


def _rt():
    if RUNTIME is None:
        raise RuntimeError("worker runtime не привязан")
    return RUNTIME


def _lock() -> asyncio.Lock:
    """Замок текущего цикла. Следующий цикл тестов получает свой."""

    global _LAZY, _LAZY_LOOP
    loop = asyncio.get_running_loop()
    if _LAZY is None or _LAZY_LOOP is not loop:
        _LAZY = asyncio.Lock()
        _LAZY_LOOP = loop
    return _LAZY


def configure(
    *,
    settings: Any,
    redis: object,
    store: object,
    schedule: object,
    broker: object,
    locks: object,
    service_factory: ServiceFactory,
) -> WorkerRuntime:
    """Собирает runtime воркера. Фабрика сервиса обязательна и не бывает None."""

    if service_factory is None:
        raise TypeError("service_factory is required")
    return WorkerRuntime(
        settings=settings,
        redis=redis,
        store=store,
        schedule=schedule,
        broker=broker,
        locks=locks,
        service_factory=service_factory,
    )


def _shared_cpu(settings, key: int | None = None):
    """Один ограничитель на процесс воркера. Второй с тем же числом — уже не потолок."""

    if key is None:
        rt = RUNTIME
        key = id(rt) if rt is not None else id(settings)
    found = _CPU.get(key)
    if found is None:
        found = anyio.CapacityLimiter(settings.cpu_threads)
        _CPU[key] = found
    return found


def _take_models(settings, key: int | None = None):
    """Один Models на процесс. Вызывающий уже держит _lock()."""

    if key is None:
        key = id(RUNTIME)
    found = _MODELS.get(key)
    if found is not None:
        return found, False
    found = build_models(settings)
    _MODELS[key] = found
    return found, True


async def current_worker_service() -> FasService:
    """Сервис фасада, собранный на хранилище текущего процесса worker-а."""

    return await _rt().worker_service()


CACHE = _CACHE
CPU = _CPU
MODELS = _MODELS
SERVICE = _SERVICE
lock = _lock
rt = _rt
shared_cpu = _shared_cpu
take_models = _take_models
