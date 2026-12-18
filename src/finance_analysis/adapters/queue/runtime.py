"""Состояние процесса worker-а. Задаёт worker перед listen."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass

import anyio

from finance_analysis.adapters.ml import build_models
from finance_analysis.application.service import FasService


@dataclass
class WorkerRuntime:
    settings: object
    redis: object
    store: object
    schedule: object
    broker: object
    locks: object
    service_factory: object = None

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
            rt = RUNTIME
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
                factory = self.service_factory
                if factory is None:
                    raise RuntimeError("worker service factory is not ready")
                service = factory(settings, rt.store, rt.locks, cpu=cpu, models=models)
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


def _shared_cpu(settings):
    """Один ограничитель на процесс воркера. Второй с тем же числом — уже не потолок."""

    rt = RUNTIME
    key = id(rt) if rt is not None else id(settings)
    found = _CPU.get(key)
    if found is None:
        found = anyio.CapacityLimiter(settings.cpu_threads)
        _CPU[key] = found
    return found


def _take_models(settings):
    """Один Models на процесс. Вызывающий уже держит _lock()."""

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
