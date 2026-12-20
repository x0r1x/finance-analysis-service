"""TaskiqScheduler: cron и отложенные повторы (§4.13.5)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

from taskiq import TaskiqScheduler
from taskiq.cli.scheduler.run import SchedulerLoop
from taskiq.schedule_sources import LabelScheduleSource

from finance_analysis.adapters.logging.config import configure_logging
from finance_analysis.adapters.queue.jobs import build_broker, open_schedule
from finance_analysis.adapters.queue.names import MAINTENANCE
from finance_analysis.adapters.redis import RedisRuntime, version_at_least
from finance_analysis.domain.book import FAS_VERSION
from finance_analysis.settings import Settings, load_settings

LOG = logging.getLogger("fas.scheduler")


def build_scheduler(settings: Settings) -> TaskiqScheduler:
    if not settings.fas_redis_url:
        LOG.error("startup_failed", extra={"reason": "FAS_REDIS_URL не задан"})
        raise SystemExit("FAS_REDIS_URL не задан")
    schedule = open_schedule(settings.fas_redis_url)
    broker = build_broker(
        settings.fas_redis_url,
        settings,
        MAINTENANCE,
        schedule,
        schedules=True,
        exhausted=None,
    )
    return TaskiqScheduler(broker, sources=[LabelScheduleSource(broker), schedule])


class _SchedulerTasks:
    """Taskiq 0.13 создаёт отправки и обновления через event_loop.create_task.

    Отмена SchedulerLoop.run не ждёт их. Закроем их до пулов Redis.
    """

    def __init__(self) -> None:
        self.pending: set[asyncio.Task] = set()

    def create_task(self, coro, **kwargs) -> asyncio.Task:
        task = asyncio.create_task(coro, **kwargs)
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)
        return task

    async def close(self) -> None:
        if self.pending:
            # Даём уже начатым отправкам закончить post_send.
            _, pending = await asyncio.wait(self.pending, timeout=1)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)


@asynccontextmanager
async def _resources():
    stack = AsyncExitStack()
    try:
        yield stack
    except BaseException:
        # Закрываем всё, но не подменяем причину отказа ошибкой очистки.
        try:
            await stack.aclose()
        except (Exception, asyncio.CancelledError):
            logging.getLogger(__name__).exception("Ошибка остановки планировщика")
        raise
    else:
        await stack.aclose()


async def serve(
    settings: Settings,
    *,
    update_interval: float,
    loop_interval: float,
    ready_path: str | None,
) -> None:
    ready = Path(ready_path) if ready_path else None
    if ready:
        ready.unlink(missing_ok=True)
    async with _resources() as stack:
        locks = RedisRuntime.connect(settings)
        try:
            version = await locks.server_version()
        finally:
            await locks.close()
        if not version_at_least(version):
            LOG.error(
                "startup_failed",
                extra={"reason": f"нужен Redis 8.6.5 или новее, сейчас {version}"},
            )
            raise SystemExit(f"нужен Redis 8.6.5 или новее, сейчас {version}")

        scheduler = build_scheduler(settings)
        scheduler.broker.is_scheduler_process = True
        # Как в CLI Taskiq, источники запускаются до брокера.
        for source in scheduler.sources:
            await source.startup()
            stack.push_async_callback(source.shutdown)
        # Брокер может открыть соединение до ошибки создания группы.
        stack.push_async_callback(scheduler.shutdown)
        await scheduler.startup()
        LOG.info(
            "service_started",
            extra={
                "fas_version": FAS_VERSION,
                "queue": MAINTENANCE,
                "redis": "ok",
            },
        )

        tasks = _SchedulerTasks()
        stack.push_async_callback(tasks.close)
        loop = SchedulerLoop(scheduler, event_loop=cast(Any, tasks))
        stop = asyncio.Event()
        current = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                current.add_signal_handler(sig, stop.set)
            except NotImplementedError:
                continue
            stack.callback(current.remove_signal_handler, sig)
        if ready:
            stack.callback(ready.unlink, missing_ok=True)
            ready.write_text("1")

        runner = asyncio.create_task(
            loop.run(
                update_interval=timedelta(seconds=update_interval),
                loop_interval=timedelta(seconds=loop_interval),
                skip_first_run=False,
            )
        )
        stopper = asyncio.create_task(stop.wait())
        try:
            done, _ = await asyncio.wait(
                {runner, stopper}, return_when=asyncio.FIRST_COMPLETED
            )
            if runner in done:
                await runner
        finally:
            LOG.info("service_stopping")
            runner.cancel()
            stopper.cancel()
            await asyncio.gather(runner, stopper, return_exceptions=True)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="fas-scheduler")
    parser.add_argument("--update-interval", type=float, default=1)
    parser.add_argument("--loop-interval", type=float, default=1)
    parser.add_argument("--ready-file", default=os.environ.get("FAS_SCHEDULER_READY"))
    args = parser.parse_args(argv)
    from finance_analysis.adapters.queue.processes.embedded import arm_parent_death

    arm_parent_death()
    settings = load_settings()
    configure_logging(
        service="fas-scheduler",
        version=FAS_VERSION,
        level=settings.log_level,
        fmt=settings.log_format,
    )
    asyncio.run(
        serve(
            settings,
            update_interval=args.update_interval,
            loop_interval=args.loop_interval,
            ready_path=args.ready_file,
        )
    )


if __name__ == "__main__":
    main()
