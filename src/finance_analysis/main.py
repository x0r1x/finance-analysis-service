"""Composition root API."""

from __future__ import annotations

import asyncio
import logging
import os
import signal

import anyio
import uvicorn

LOG = logging.getLogger("fas.main")

from finance_analysis.adapters.api.app import create_app
from finance_analysis.adapters.ml.http import close_models
from finance_analysis.adapters.queue.embedded import start_for_serve, stop_for_serve
from finance_analysis.adapters.queue.jobs import TaskiqJobs
from finance_analysis.adapters.redis.runtime import RedisRuntime, version_at_least
from finance_analysis.adapters.storage.store import open_storage
from finance_analysis.application.service import FasService
from finance_analysis.bootstrap import compose_service
from finance_analysis.settings import Settings, load_settings


async def assemble(settings: Settings) -> tuple[FasService, RedisRuntime]:
    if not settings.fas_redis_url:
        from finance_analysis.domain.errors import StartupError

        raise StartupError("FAS_REDIS_URL не задан")
    store = await open_storage(settings)
    support = RedisRuntime.connect(settings)
    if not await support.ping():
        from finance_analysis.domain.errors import StartupError

        raise StartupError("Redis не отвечает")
    version = await support.server_version()
    if not version_at_least(version):
        from finance_analysis.domain.errors import StartupError

        raise StartupError(f"нужен Redis 8.6.5 или новее, сейчас {version}")
    cpu = anyio.CapacityLimiter(settings.cpu_threads)
    service = compose_service(settings, store, support, cpu=cpu)
    service.jobs = await TaskiqJobs.open(settings)
    await service.jobs.startup()
    return service, support


async def _watch_glossary(service, support) -> None:
    cached = await support.cache_get("fas:glossary:version")
    if cached:
        text = cached.decode() if isinstance(cached, bytes) else str(cached)
        await service.catch_glossary(text)
    async for version in support.messages("fas:glossary:changed"):
        await service.catch_glossary(version)


def main() -> None:
    settings = load_settings()
    supervisor = start_for_serve(settings)
    previous_term = signal.getsignal(signal.SIGTERM)
    previous_int = signal.getsignal(signal.SIGINT)

    def _stop_children(signum: int, frame: object) -> None:
        del frame
        stop_for_serve(supervisor)
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)

    signal.signal(signal.SIGTERM, _stop_children)
    signal.signal(signal.SIGINT, _stop_children)
    try:
        asgi = create_app(settings)
        api = asgi.fastapi

        from contextlib import asynccontextmanager

        from fastapi import FastAPI

        @asynccontextmanager
        async def lifespan(_app: FastAPI):
            service, support = await assemble(settings)
            await service.sweep_orphans()
            # Идемпотентно восстановить SMV _head после сбоя on_publish.
            try:
                await service.recover_semantic_model()
            except Exception:
                LOG.exception("recover_semantic_model на старте не удался")
            await service.refresh_owner_lease()
            service.hold_owner()
            _app.state.service = service
            _app.state.support = support
            _app.state.settings = settings
            _app.state.inflight = 0
            watch = asyncio.create_task(_watch_glossary(service, support))
            try:
                yield
            finally:
                watch.cancel()
                try:
                    await watch
                except asyncio.CancelledError:
                    pass
                service.draining = True
                await service.settle()
                await close_models(service.models)
                if service.jobs is not None:
                    await service.jobs.shutdown()
                await support.close()
                await service.builder.aclose()
                stop_for_serve(supervisor)

        api.router.lifespan_context = lifespan
        uvicorn.run(asgi, host=settings.fas_host, port=settings.fas_port)
    finally:
        stop_for_serve(supervisor)
        signal.signal(signal.SIGTERM, previous_term)
        signal.signal(signal.SIGINT, previous_int)


if __name__ == "__main__":
    main()
