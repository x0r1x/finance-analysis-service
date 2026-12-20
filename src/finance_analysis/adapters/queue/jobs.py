"""Сборка брокера и постановка задач за JobQueuePort."""

from __future__ import annotations

import logging
import warnings

import redis.asyncio as redis_async
from taskiq_redis import RedisScheduleSource
from ulid import ULID

from finance_analysis.adapters.logging.context import get_request_id, get_traceparent
from finance_analysis.adapters.queue.broker import FasStreamBroker, fairness
from finance_analysis.adapters.queue.execution.runner import (
    fail_exhausted,
    run_operation,
)
from finance_analysis.adapters.queue.maintenance.housekeeping import (
    gc_builds,
    sweep_traces,
)
from finance_analysis.adapters.queue.maintenance.learning import register_learning
from finance_analysis.adapters.queue.names import (
    BATCH,
    GC_TASK,
    INTERACTIVE,
    MAINTENANCE,
    QUEUES,
    RECONCILE_TASK,
    RUN_TASK,
    SWEEP_TRACES_TASK,
)
from finance_analysis.adapters.queue.reconcile.operations import reconcile_operations
from finance_analysis.adapters.queue.retry import FasRetryMiddleware
from finance_analysis.adapters.redis import open_redis
from finance_analysis.adapters.storage import open_storage
from finance_analysis.application.operations import create_op
from finance_analysis.domain.book import Actor
from finance_analysis.domain.kernel import DependencyUnavailable, InvalidArgument
from finance_analysis.settings import Settings

LOG = logging.getLogger(__name__)


def open_schedule(url: str) -> RedisScheduleSource:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return RedisScheduleSource(url, prefix="fas:schedule")


def build_broker(
    url: str,
    settings: Settings,
    queue_name: str,
    schedule,
    *,
    schedules: bool,
    exhausted=None,
) -> FasStreamBroker:
    broker = FasStreamBroker(url, settings=settings, queue_name=queue_name)
    broker.add_middlewares(
        FasRetryMiddleware(
            settings=settings, schedule_source=schedule, on_exhausted=exhausted
        )
    )
    register_tasks(
        broker, schedules=schedules, cron=settings.gc_cron, settings=settings
    )
    return broker


class TaskiqJobs:
    """JobQueuePort на FasStreamBroker."""

    def __init__(
        self,
        settings: Settings,
        store,
        redis,
        schedule,
        brokers: dict[str, FasStreamBroker],
    ) -> None:
        self.settings = settings
        self.store = store
        self.redis = redis
        self.schedule = schedule
        self.brokers = brokers

    @classmethod
    async def open(cls, settings: Settings) -> TaskiqJobs:
        if not settings.fas_redis_url:
            raise DependencyUnavailable("FAS_REDIS_URL не задан")
        store = await open_storage(settings)
        redis = open_redis(settings.fas_redis_url, settings)
        schedule = open_schedule(settings.fas_redis_url)
        brokers = {
            queue: build_broker(
                settings.fas_redis_url,
                settings,
                queue,
                schedule,
                schedules=False,
                exhausted=fail_exhausted,
            )
            for queue in QUEUES
        }
        return cls(settings, store, redis, schedule, brokers)

    async def startup(self) -> None:
        for broker in self.brokers.values():
            await broker.startup()

    async def shutdown(self) -> None:
        errors: list[Exception] = []

        async def step(label: str, call) -> None:
            try:
                await call()
            except Exception as exc:
                LOG.exception("остановка %s", label)
                errors.append(exc)

        for name, broker in self.brokers.items():
            await step(name, broker.shutdown)
        await step("redis", self.redis.aclose)
        await step("schedule", self.schedule.shutdown)
        if errors:
            raise errors[0]

    async def submit(
        self, kind: str, payload: dict, *, queue: str, actor: Actor
    ) -> dict:
        if queue not in QUEUES:
            raise InvalidArgument(f"неизвестная очередь {queue}")
        body = dict(payload)
        body["kind"] = kind
        body["queue"] = queue
        body["user_id"] = actor.user_id
        request_id = get_request_id()
        traceparent = get_traceparent()
        if request_id:
            body["request_id"] = request_id
        if traceparent:
            body["traceparent"] = traceparent
        admitted = 1
        op_id = str(ULID())
        if queue == INTERACTIVE:
            admitted = await fairness.admit(
                self.redis, queue, actor.user_id, self.settings.user_max_queued, op_id
            )
        try:
            operation = await create_op(
                self.store, kind, body.get("job_id"), actor, body, op_id=op_id
            )
        except Exception:
            if queue == INTERACTIVE:
                await fairness.rollback(self.redis, queue, actor.user_id, op_id)
            raise
        body["op_id"] = operation["id"]
        try:
            await self.redis.publish(f"fas:op:{operation['id']}", "running")
        except redis_async.RedisError as exc:
            if queue == INTERACTIVE:
                try:
                    await fairness.settle_open(
                        self.redis, queue, actor.user_id, operation["id"]
                    )
                except Exception:
                    LOG.exception(
                        "не удалось снять открытый слот после сбоя публикации"
                    )
            raise DependencyUnavailable("Redis недоступен") from exc
        if queue == INTERACTIVE:
            try:
                if admitted > 1:
                    await fairness.push_waiting(self.redis, queue, actor.user_id, body)
                else:
                    await self.kick(body)
            finally:
                await fairness.settle_open(
                    self.redis, queue, actor.user_id, operation["id"]
                )
            return operation
        await self.kick(body)
        return operation

    async def kick(self, payload: dict) -> None:
        queue = payload.get("queue") or INTERACTIVE
        user = payload.get("user_id")
        op_id = payload.get("op_id")
        if queue == INTERACTIVE and user and op_id:
            await fairness.deliver_once(
                self.redis, queue, user, op_id, lambda: self._enqueue(payload)
            )
            return
        await self._enqueue(payload)

    async def _enqueue(self, payload: dict) -> None:
        queue = payload.get("queue") or INTERACTIVE
        broker = self.brokers[queue]
        task = broker.find_task(RUN_TASK)
        if task is None:
            raise RuntimeError("задача очереди не зарегистрирована")
        await task.kicker().with_labels(queue_name=queue).kiq(payload)
        LOG.info(
            "task_enqueued",
            extra={
                "op_id": payload.get("op_id"),
                "job_id": payload.get("job_id"),
                "queue": queue,
                "stage": payload.get("stage"),
            },
        )


def register_tasks(broker, *, schedules: bool, cron: str, settings=None) -> None:
    broker.register_task(run_operation, task_name=RUN_TASK)
    labels = {"queue_name": MAINTENANCE}
    register_learning(
        broker,
        schedules=schedules,
        settings=settings,
        batch=BATCH,
        maintenance=MAINTENANCE,
    )
    sweep_cron = getattr(settings, "trace_sweep_cron", None) or "15 3 * * *"
    if schedules:
        broker.register_task(
            gc_builds, task_name=GC_TASK, schedule=[{"cron": cron}], **labels
        )
        broker.register_task(
            reconcile_operations,
            task_name=RECONCILE_TASK,
            schedule=[{"cron": "* * * * *"}],
            **labels,
        )
        broker.register_task(
            sweep_traces,
            task_name=SWEEP_TRACES_TASK,
            schedule=[{"cron": sweep_cron}],
            **labels,
        )
    else:
        broker.register_task(gc_builds, task_name=GC_TASK, **labels)
        broker.register_task(reconcile_operations, task_name=RECONCILE_TASK, **labels)
        broker.register_task(sweep_traces, task_name=SWEEP_TRACES_TASK, **labels)
