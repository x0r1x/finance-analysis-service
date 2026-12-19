"""Планировщик FAS и жизненный цикл источников Taskiq."""

import asyncio
import json
import signal
from unittest.mock import AsyncMock, Mock

import pytest

from finance_analysis.adapters.queue.names import BATCH, MAINTENANCE
from finance_analysis.adapters.queue.processes import scheduler
from tests.chaos.harness import SchedulerProc


@pytest.mark.parametrize("custom_cron", [False, True])
async def test_serve_loads_cron_before_loop(
    settings, monkeypatch, tmp_path, custom_cron
):
    if custom_cron:
        settings.gc_cron = "20 6 * * *"
        settings.trace_sweep_cron = "45 6 * * *"
        settings.unmapped_cluster_cron = "30 7 * * *"
        settings.glossary_mine_cron = "15 8 * * *"
        settings.compact_cron = "0 9 * * *"
    ready = tmp_path / "scheduler.ready"
    observed = []

    async def inspect_loop(loop, **kwargs):
        labels, _redis = loop.scheduler.sources
        observed.extend(
            (task.task_name, task.cron, task.labels["queue_name"])
            for task in await labels.get_schedules()
        )

    monkeypatch.setattr(scheduler.SchedulerLoop, "run", inspect_loop)
    monkeypatch.setattr(
        asyncio.get_running_loop(), "add_signal_handler", lambda *_: None
    )
    monkeypatch.setattr(
        asyncio.get_running_loop(), "remove_signal_handler", lambda *_: None
    )
    await scheduler.serve(
        settings, update_interval=1, loop_interval=1, ready_path=str(ready)
    )
    assert sorted(observed) == [
        ("fas.cluster_unmapped", settings.unmapped_cluster_cron, BATCH),
        ("fas.compact_learning", settings.compact_cron, MAINTENANCE),
        ("fas.gc_builds", settings.gc_cron, MAINTENANCE),
        ("fas.glossary_mine", settings.glossary_mine_cron, BATCH),
        ("fas.reconcile_operations", "* * * * *", MAINTENANCE),
        ("fas.sweep_traces", settings.trace_sweep_cron, MAINTENANCE),
    ]


@pytest.mark.parametrize(
    "failure, expected",
    [
        ("version", []),
        ("labels", ["+labels"]),
        ("redis", ["+labels", "+redis", "-labels"]),
        ("broker", ["+labels", "+redis", "+broker", "-broker", "-redis", "-labels"]),
        (
            "loop",
            ["+labels", "+redis", "+broker", "run", "-broker", "-redis", "-labels"],
        ),
        (
            None,
            [
                "+labels",
                "+redis",
                "+broker",
                "run",
                "stopped",
                "-broker",
                "-redis",
                "-labels",
            ],
        ),
    ],
)
async def test_serve_lifecycle(monkeypatch, tmp_path, failure, expected):
    ready = tmp_path / "scheduler.ready"
    ready.write_text("stale")
    calls = []
    signals = {}
    current = asyncio.get_running_loop()
    monkeypatch.setattr(current, "add_signal_handler", signals.__setitem__)
    monkeypatch.setattr(current, "remove_signal_handler", signals.pop)
    original = RuntimeError("primary failure")

    async def version():
        assert not ready.exists()
        if failure == "version":
            raise original
        return "8.6.8"

    class Component:
        def __init__(self, name):
            self.name = name

        async def startup(self):
            assert not ready.exists()
            calls.append("+" + self.name)
            if self.name == failure:
                raise original

        async def shutdown(self):
            calls.append("-" + self.name)
            if self.name == "labels" and failure:
                raise ValueError("secondary failure")

    async def run(loop, **kwargs):
        assert loop.scheduler.broker.is_scheduler_process
        assert ready.read_text() == "1"
        calls.append("run")
        if failure == "loop":
            raise original
        signals[signal.SIGTERM]()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            calls.append("stopped")

    locks = Mock()
    locks.server_version = version

    async def close():
        assert calls == []

    locks.close = close
    locks.redis.connection_pool.disconnect = AsyncMock()
    monkeypatch.setattr(scheduler.RedisRuntime, "connect", lambda _: locks)
    instance = scheduler.TaskiqScheduler(
        Component("broker"), [Component("labels"), Component("redis")]
    )
    monkeypatch.setattr(scheduler, "build_scheduler", lambda _: instance)
    monkeypatch.setattr(scheduler.SchedulerLoop, "run", run)
    before = asyncio.all_tasks()
    async with asyncio.timeout(3):
        serving = scheduler.serve(
            Mock(), update_interval=1, loop_interval=1, ready_path=str(ready)
        )
        if failure:
            with pytest.raises(RuntimeError) as exc:
                await serving
            assert exc.value is original
        else:
            await serving
    assert calls == expected
    assert not ready.exists()
    assert not signals
    locks.redis.connection_pool.disconnect.assert_not_awaited()
    assert not asyncio.all_tasks() - before


async def test_process_enqueues_reconciliation(settings, redis_runtime, tmp_path):
    process = SchedulerProc(settings, tmp_path, "scheduler")
    try:
        await asyncio.to_thread(process.wait_ready, 40)
        cursor = "0-0"
        received = []
        async with asyncio.timeout(75):
            while "fas.reconcile_operations" not in received:
                assert process.proc.poll() is None, process.tail()
                rows = await redis_runtime.redis.xread(
                    {MAINTENANCE: cursor}, block=1000
                )
                for _, messages in rows:
                    for message_id, fields in messages:
                        cursor = message_id
                        received.append(json.loads(fields[b"data"])["task_name"])
    finally:
        await asyncio.to_thread(process.stop)
    assert process.proc.returncode == 0, process.tail()
    assert not process.ready.exists()


async def test_stop_waits_for_inflight_send(settings, monkeypatch):
    signals = {}
    current = asyncio.get_running_loop()
    monkeypatch.setattr(current, "add_signal_handler", signals.__setitem__)
    monkeypatch.setattr(current, "remove_signal_handler", signals.pop)
    finished = asyncio.Event()

    async def send(self, source, task):
        if task.task_name == "fas.reconcile_operations":
            signals[signal.SIGTERM]()
            try:
                await asyncio.Event().wait()
            finally:
                finished.set()

    monkeypatch.setattr(scheduler.TaskiqScheduler, "on_ready", send)
    async with asyncio.timeout(8):
        await scheduler.serve(
            settings, update_interval=1, loop_interval=1, ready_path=None
        )
    assert finished.is_set()
