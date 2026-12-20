"""Composition root API."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
from contextlib import AsyncExitStack, asynccontextmanager

import anyio
import redis.asyncio as redis_async
import uvicorn

from finance_analysis.adapters.api.app import create_app
from finance_analysis.adapters.logging.config import configure_logging
from finance_analysis.adapters.ml import close_models
from finance_analysis.adapters.queue import (
    TaskiqJobs,
    start_for_serve,
    stop_for_serve,
)
from finance_analysis.adapters.redis import RedisRuntime, version_at_least
from finance_analysis.adapters.storage import open_storage
from finance_analysis.application.service import FasService
from finance_analysis.bootstrap import compose_service
from finance_analysis.domain.book import FAS_VERSION
from finance_analysis.domain.kernel import StartupError
from finance_analysis.settings import Settings, load_settings

LOG = logging.getLogger("fas.main")


async def assemble(settings: Settings) -> tuple[FasService, RedisRuntime]:
    from finance_analysis.domain.kernel import StartupError

    if not settings.fas_redis_url:
        raise StartupError("FAS_REDIS_URL не задан")
    stack = AsyncExitStack()
    try:
        store = await open_storage(settings)
        support = RedisRuntime.connect(settings)
        stack.push_async_callback(support.close)
        if not await support.ping():
            raise StartupError("Redis не отвечает")
        version = await support.server_version()
        if not version_at_least(version):
            raise StartupError(f"нужен Redis 8.6.5 или новее, сейчас {version}")
        cpu = anyio.CapacityLimiter(settings.cpu_threads)
        service = compose_service(settings, store, support, cpu=cpu)
        stack.push_async_callback(service.builder.aclose)
        stack.push_async_callback(close_models, service.models)
        service.jobs = await TaskiqJobs.open(settings)
        stack.push_async_callback(service.jobs.shutdown)
        await service.jobs.startup()
    except BaseException:
        try:
            await stack.aclose()
        except Exception:
            LOG.exception("сборка API не закрыла ресурсы")
        raise
    stack.pop_all()
    return service, support


async def _watch_glossary(service, support) -> None:
    delay = 0.5
    while True:
        try:
            cached = await support.cache_get("fas:glossary:version")
            if cached:
                text = cached.decode() if isinstance(cached, bytes) else str(cached)
                await service.catch_glossary(text)
            async for version in support.messages("fas:glossary:changed"):
                delay = 0.5
                await service.catch_glossary(version)
        except asyncio.CancelledError:
            raise
        except redis_async.RedisError:
            LOG.warning(
                "наблюдение глоссария оборвалось, повтор через %.1f с",
                delay,
                exc_info=True,
            )
        await asyncio.sleep(delay)
        delay = min(delay * 2, 5)


def app_lifespan(settings: Settings, supervisor):
    @asynccontextmanager
    async def lifespan(_app):
        async with AsyncExitStack() as stack:
            try:
                service, support = await assemble(settings)
            except StartupError as exc:
                LOG.error("startup_failed", extra={"reason": str(exc)})
                raise
            stack.callback(stop_for_serve, supervisor)
            stack.push_async_callback(service.builder.aclose)
            stack.push_async_callback(support.close)

            async def shutdown_jobs() -> None:
                if service.jobs is not None:
                    await service.jobs.shutdown()

            stack.push_async_callback(shutdown_jobs)
            stack.push_async_callback(close_models, service.models)

            async def settle() -> None:
                service.draining = True
                await service.settle()

            stack.push_async_callback(settle)
            await service.sweep_orphans()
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
            models = [
                name
                for name, url, model in (
                    ("embed", settings.embed_base_url, settings.embed_model),
                    ("rerank", settings.rerank_base_url, settings.rerank_model),
                    ("clm", settings.clm_base_url, settings.clm_model),
                    ("llm", settings.llm_base_url, settings.llm_model),
                )
                if url and model
            ]
            builder_host = None
            if settings.builder_base_url:
                from urllib.parse import urlparse

                builder_host = urlparse(settings.builder_base_url).hostname
            LOG.info(
                "service_started",
                extra={
                    "fas_version": FAS_VERSION,
                    "host": settings.fas_host,
                    "port": settings.fas_port,
                    "storage": "s3" if settings.s3_enabled else "local",
                    "redis": "ok",
                    "builder_host": builder_host,
                    "models": models,
                    "embedded_workers": settings.fas_embedded_workers,
                },
            )
            ready = await service.ready()
            if ready.get("status") != "ok":
                LOG.warning(
                    "service_ready_degraded", extra={"status": ready.get("status")}
                )
            watch = asyncio.create_task(_watch_glossary(service, support))
            try:
                yield
            finally:
                LOG.info("service_stopping")
                watch.cancel()
                try:
                    await watch
                except asyncio.CancelledError:
                    pass
                except Exception:
                    LOG.exception("остановка наблюдения глоссария")

    return lifespan


def main() -> None:
    settings = load_settings()
    configure_logging(
        service="fas-api",
        version=FAS_VERSION,
        level=settings.log_level,
        fmt=settings.log_format,
    )
    supervisor = start_for_serve(settings)
    previous_term = signal.getsignal(signal.SIGTERM)
    previous_int = signal.getsignal(signal.SIGINT)

    def _stop_children(signum: int, frame: object) -> None:
        del frame
        LOG.info("service_stopping")
        stop_for_serve(supervisor)
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)

    signal.signal(signal.SIGTERM, _stop_children)
    signal.signal(signal.SIGINT, _stop_children)
    try:
        asgi = create_app(settings)
        api = asgi.fastapi
        api.router.lifespan_context = app_lifespan(settings, supervisor)
        uvicorn.run(
            asgi,
            host=settings.fas_host,
            port=settings.fas_port,
            access_log=False,
            log_config=None,
        )
    finally:
        stop_for_serve(supervisor)
        signal.signal(signal.SIGTERM, previous_term)
        signal.signal(signal.SIGINT, previous_int)


if __name__ == "__main__":
    main()
