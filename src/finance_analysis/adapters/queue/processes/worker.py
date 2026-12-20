"""Процесс worker-а одной очереди (§4.13.5)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
from contextlib import AsyncExitStack, suppress
from pathlib import Path

from taskiq.acks import AcknowledgeType
from taskiq.receiver import Receiver

from finance_analysis.adapters.logging.config import configure_logging
from finance_analysis.adapters.queue import runtime as runtime_mod
from finance_analysis.adapters.queue.execution.runner import fail_exhausted
from finance_analysis.adapters.queue.jobs import (
    build_broker,
    open_schedule,
    register_tasks,
)
from finance_analysis.adapters.queue.maintenance.learning import shutdown_cached
from finance_analysis.adapters.queue.retry import FasRetryMiddleware
from finance_analysis.adapters.queue.runtime import configure
from finance_analysis.adapters.redis import RedisRuntime, version_at_least
from finance_analysis.adapters.storage import open_storage
from finance_analysis.bootstrap import compose_service
from finance_analysis.domain.book import FAS_VERSION
from finance_analysis.settings import Settings, load_settings

LOG = logging.getLogger("fas.worker")


async def serve(
    settings: Settings,
    *,
    queue: str,
    max_async_tasks: int,
    ready_path: str | None,
    broker_cls=None,
) -> None:
    if not settings.fas_redis_url:
        LOG.error("startup_failed", extra={"reason": "FAS_REDIS_URL не задан"})
        raise SystemExit("FAS_REDIS_URL не задан")
    async with AsyncExitStack() as stack:
        locks = RedisRuntime.connect(settings)
        stack.push_async_callback(locks.close)
        version = await locks.server_version()
        if not version_at_least(version):
            LOG.error(
                "startup_failed",
                extra={"reason": f"нужен Redis 8.6.5 или новее, сейчас {version}"},
            )
            raise SystemExit(f"нужен Redis 8.6.5 или новее, сейчас {version}")
        schedule = open_schedule(settings.fas_redis_url)
        stack.push_async_callback(schedule.shutdown)
        if broker_cls is None:
            broker = build_broker(
                settings.fas_redis_url,
                settings,
                queue,
                schedule,
                schedules=False,
                exhausted=fail_exhausted,
            )
        else:
            broker = broker_cls(
                settings.fas_redis_url, settings=settings, queue_name=queue
            )
            broker.add_middlewares(
                FasRetryMiddleware(
                    settings=settings,
                    schedule_source=schedule,
                    on_exhausted=fail_exhausted,
                )
            )
            register_tasks(
                broker, schedules=False, cron=settings.gc_cron, settings=settings
            )
        stack.push_async_callback(broker.shutdown)
        store = await open_storage(settings)
        runtime_mod.RUNTIME = configure(
            settings=settings,
            redis=locks.redis,
            store=store,
            schedule=schedule,
            broker=broker,
            locks=locks,
            service_factory=compose_service,
        )

        async def clear_runtime() -> None:
            runtime_mod.RUNTIME = None

        stack.push_async_callback(clear_runtime)
        stack.push_async_callback(shutdown_cached)
        await broker.startup()
        LOG.info(
            "service_started",
            extra={
                "fas_version": FAS_VERSION,
                "queue": queue,
                "storage": "s3" if settings.s3_enabled else "local",
                "redis": "ok",
            },
        )
        if ready_path:
            Path(ready_path).write_text(broker.consumer_name)
        receiver = Receiver(
            broker,
            max_async_tasks=max_async_tasks,
            max_prefetch=0,
            ack_type=AcknowledgeType.WHEN_EXECUTED,
            run_startup=False,
        )
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            with suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop.set)
        try:
            await receiver.listen(stop)
        finally:
            LOG.info("service_stopping", extra={"queue": queue})


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="fas-worker")
    parser.add_argument("--queue", required=True)
    parser.add_argument("--max-async-tasks", type=int, default=8)
    parser.add_argument("--ready-file", default=os.environ.get("FAS_WORKER_READY"))
    args = parser.parse_args(argv)
    from finance_analysis.adapters.queue.processes.embedded import arm_parent_death

    arm_parent_death()
    settings = load_settings()
    configure_logging(
        service="fas-worker",
        version=FAS_VERSION,
        level=settings.log_level,
        fmt=settings.log_format,
    )
    asyncio.run(
        serve(
            settings,
            queue=args.queue,
            max_async_tasks=args.max_async_tasks,
            ready_path=args.ready_file,
        )
    )


if __name__ == "__main__":
    main()
