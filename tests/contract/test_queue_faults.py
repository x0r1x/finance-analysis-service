"""Сбои постановки audit, ratios и impact: операция живёт, результат один.

Фикстуры — тестовый брокер контрактов (Redis 8.6 фикстуры, локальное хранилище).
Живой Redis стека и MinIO не используются.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal

import pytest
import redis.asyncio as redis_async

from finance_analysis.adapters.queue import runtime as runtime_mod
from finance_analysis.adapters.queue.execution.runner import run_operation
from finance_analysis.adapters.queue.jobs import TaskiqJobs
from finance_analysis.adapters.queue.maintenance import learning as learning_tasks
from finance_analysis.adapters.queue.names import INTERACTIVE
from finance_analysis.adapters.queue.reconcile.operations import (
    _resumable,
    reconcile_operations,
)
from finance_analysis.adapters.queue.runtime import WorkerRuntime
from finance_analysis.application import keys
from finance_analysis.application.acceptance import Accepted
from finance_analysis.application.analyses import Analyses
from finance_analysis.application.analyses.target import stamp
from finance_analysis.application.operations import create_op
from finance_analysis.bootstrap import compose_service
from finance_analysis.domain.book import Actor, sha256_bytes
from finance_analysis.domain.kernel import DependencyUnavailable, NotFound
from tests.books import job_id
from tests.chaos.harness import WorkerProc
from tests.conftest import BUILDER_ROOT

pytestmark = pytest.mark.asyncio

RVI = job_id("rvi")
ACTOR = Actor(user_id="alex", client_id="desk")


def _backdate(store, op_id: str):
    async def _write() -> None:
        key = keys.operation_key(op_id)
        body = json.loads(await store.get(key))
        body["created_at"] = "2020-01-01T00:00:00Z"
        await store.put(key, json.dumps(body).encode())

    return _write()


async def test_operation_survives_crash_after_create_op_before_kick(
    local_service, settings, redis_runtime, tmp_path
):
    """После create_op и до Redis операция остаётся running и ставится снова с тем же analysis_id."""

    jobs = await TaskiqJobs.open(settings)
    await jobs.startup()
    local_service.jobs = jobs
    worker = None
    real_publish = jobs.redis.publish

    async def _crash_before_redis(channel, message):
        text = channel.decode() if isinstance(channel, bytes) else str(channel)
        if text.startswith("fas:op:"):
            raise redis_async.RedisError("crash after create_op before redis")
        return await real_publish(channel, message)

    jobs.redis.publish = _crash_before_redis
    try:
        await local_service.perform_load(RVI, actor=Actor(), fence=1)
        head, _token = await local_service.books.read_head(RVI)
        assert head is not None
        with pytest.raises(DependencyUnavailable):
            await local_service.analyses.run(
                RVI,
                {"type": "ratios", "metrics": ["dscr"]},
                ACTOR,
                wait_sec=30,
                queue=INTERACTIVE,
            )
        running = await local_service.ops.list_ops(
            kind="analysis", job_id=RVI, status="running"
        )
        assert len(running) == 1
        operation = running[0]
        assert operation["status"] == "running"
        payload = operation["payload"]
        assert payload["stage"] == "analysis.ratios"
        assert payload["type"] == "ratios"
        assert payload["queue"] == INTERACTIVE
        analysis_id = payload["analysis_id"]
        assert analysis_id
        args = payload["stage_args"]
        assert args["job_id"] == RVI
        assert args["analysis_id"] == analysis_id
        assert args["metrics"] == ["dscr"]
        assert args["build_key"] == head.build_key
        assert args["state_seq"] == head.state_seq
        assert args["derive_key"] == head.derive_key
        assert args["analysis_semantic_model"]
        assert args["body"]["type"] == "ratios"
        assert args["body"]["metrics"] == ["dscr"]
        assert "user_id" not in args
        assert "verified_actor" not in args
        assert "actor" not in args
        assert (
            _resumable({"kind": "analysis", "payload": {"stage": "analysis.full"}})
            is False
        )
        assert _resumable(operation) is True

        jobs.redis.publish = real_publish
        await _backdate(local_service.store, operation["id"])
        runtime_mod.RUNTIME = WorkerRuntime(
            settings=settings,
            redis=redis_runtime.redis,
            store=local_service.store,
            schedule=jobs.schedule,
            broker=jobs.brokers[INTERACTIVE],
            locks=redis_runtime,
            service_factory=compose_service,
        )
        resumed = await reconcile_operations()
        assert resumed == {"resent": 1, "closed": 0}
        assert (await local_service.ops.get_op(operation["id"]))["status"] == "running"

        worker = WorkerProc(
            settings,
            tmp_path,
            "ratios-after-create",
            queue=INTERACTIVE,
            extra={"FAS_FIXTURE_DIR": str(BUILDER_ROOT)},
        )
        worker.wait_ready(40)
        done = await local_service.ops.wait_op(operation["id"], 120_000)
        assert done["status"] == "succeeded", done
        assert done["result"]["analysis_id"] == analysis_id
        stored = await local_service.analyses.result(RVI, analysis_id)
        assert stored["analysis_id"] == analysis_id
        assert stored["build_key"] == head.build_key
        reports = await local_service.analyses._reports(RVI)
        assert [item["analysis_id"] for item in reports] == [analysis_id]
        marker = keys.result_key(RVI, head.build_key, analysis_id, "result.json")
        assert await local_service.store.stat(marker) is not None
    finally:
        jobs.redis.publish = real_publish
        runtime_mod.RUNTIME = None
        if worker is not None:
            worker.stop()
        local_service.jobs = None
        await jobs.shutdown()


class _WorkerDied(BaseException):
    """Падение процесса воркера: очередь не успевает закрыть операцию."""


def _task(operation: dict) -> dict:
    payload = dict(operation["payload"])
    payload["op_id"] = operation["id"]
    return payload


async def _load(local_service):
    await local_service.perform_load(RVI, actor=Actor(), fence=1)
    head, token = await local_service.books.read_head(RVI)
    assert head is not None and token
    return head, token


@asynccontextmanager
async def _runtime(local_service, settings, redis_runtime, monkeypatch):
    monkeypatch.setenv("FAS_FIXTURE_DIR", str(BUILDER_ROOT))
    jobs = await TaskiqJobs.open(settings)
    await jobs.startup()
    local_service.jobs = jobs
    runtime_mod.RUNTIME = WorkerRuntime(
        settings=settings,
        redis=redis_runtime.redis,
        store=local_service.store,
        schedule=jobs.schedule,
        broker=jobs.brokers[INTERACTIVE],
        locks=redis_runtime,
        service_factory=compose_service,
    )
    try:
        yield jobs
    finally:
        learning_tasks.SERVICE.clear()
        runtime_mod.RUNTIME = None
        local_service.jobs = None
        await jobs.shutdown()


async def _enqueue(local_service, body: dict) -> dict:
    accepted = await local_service.analyses.run(
        RVI, body, ACTOR, wait_sec=30, queue=INTERACTIVE
    )
    assert isinstance(accepted, Accepted)
    operation = accepted.operation
    assert operation["status"] == "running"
    assert operation["status"] != "queued"
    return operation


async def test_operation_survives_crash_after_redis_before_kick(
    local_service, settings, redis_runtime, tmp_path
):
    """Redis уже получил running, kick не случился: сверка ставит ту же задачу."""

    jobs = await TaskiqJobs.open(settings)
    await jobs.startup()
    local_service.jobs = jobs
    worker = None
    published: list[str] = []
    real_publish = jobs.redis.publish
    real_kick = jobs.kick

    async def _watch(channel, message):
        text = channel.decode() if isinstance(channel, bytes) else str(channel)
        published.append(text)
        return await real_publish(channel, message)

    async def _crash_before_kick(_payload):
        raise redis_async.RedisError("crash after redis before kick")

    jobs.redis.publish = _watch
    jobs.kick = _crash_before_kick
    try:
        head, _token = await _load(local_service)
        with pytest.raises(redis_async.RedisError):
            await local_service.analyses.run(
                RVI,
                {"type": "audit"},
                ACTOR,
                wait_sec=30,
                queue=INTERACTIVE,
            )
        running = await local_service.ops.list_ops(
            kind="analysis", job_id=RVI, status="running"
        )
        assert len(running) == 1
        operation = running[0]
        assert operation["status"] == "running"
        assert any(item.startswith("fas:op:") for item in published)
        payload = operation["payload"]
        assert payload["stage"] == "analysis.audit"
        assert payload["type"] == "audit"
        analysis_id = payload["analysis_id"]
        args = payload["stage_args"]
        assert args["job_id"] == RVI
        assert args["analysis_id"] == analysis_id
        assert args["build_key"] == head.build_key
        assert args["state_seq"] == head.state_seq
        assert args["derive_key"] == head.derive_key
        assert args["analysis_semantic_model"]
        assert args["body"]["type"] == "audit"
        assert "metrics" not in args
        assert "user_id" not in args
        assert "verified_actor" not in args
        assert _resumable(operation) is True

        jobs.redis.publish = real_publish
        jobs.kick = real_kick
        await _backdate(local_service.store, operation["id"])
        runtime_mod.RUNTIME = WorkerRuntime(
            settings=settings,
            redis=redis_runtime.redis,
            store=local_service.store,
            schedule=jobs.schedule,
            broker=jobs.brokers[INTERACTIVE],
            locks=redis_runtime,
            service_factory=compose_service,
        )
        resumed = await reconcile_operations()
        assert resumed == {"resent": 1, "closed": 0}
        worker = WorkerProc(
            settings,
            tmp_path,
            "audit-after-redis",
            queue=INTERACTIVE,
            extra={"FAS_FIXTURE_DIR": str(BUILDER_ROOT)},
        )
        worker.wait_ready(40)
        done = await local_service.ops.wait_op(operation["id"], 120_000)
        assert done["status"] == "succeeded", done
        assert done["result"]["analysis_id"] == analysis_id
        reports = await local_service.analyses._reports(RVI)
        assert [item["analysis_id"] for item in reports] == [analysis_id]
    finally:
        jobs.redis.publish = real_publish
        jobs.kick = real_kick
        runtime_mod.RUNTIME = None
        if worker is not None:
            worker.stop()
        local_service.jobs = None
        await jobs.shutdown()


async def test_crash_during_worker_keeps_one_analysis(
    local_service, settings, redis_runtime, monkeypatch
):
    async with _runtime(local_service, settings, redis_runtime, monkeypatch):
        await _load(local_service)
        operation = await _enqueue(
            local_service, {"type": "ratios", "metrics": ["dscr"], "async": True}
        )
        analysis_id = operation["payload"]["analysis_id"]
        real = Analyses.execute_ratios

        async def _die(self, *args, **kwargs):
            Analyses.execute_ratios = real
            raise _WorkerDied()

        Analyses.execute_ratios = _die
        try:
            with pytest.raises(_WorkerDied):
                await run_operation(_task(operation))
        finally:
            Analyses.execute_ratios = real
        assert (await local_service.ops.get_op(operation["id"]))["status"] == "running"
        with pytest.raises(NotFound):
            await local_service.analyses.result(RVI, analysis_id)
        done = await run_operation(_task(operation))
        assert done["status"] == "succeeded"
        stored = await local_service.analyses.result(RVI, analysis_id)
        assert stored["analysis_id"] == analysis_id
        reports = await local_service.analyses._reports(RVI)
        assert [item["analysis_id"] for item in reports] == [analysis_id]


async def test_crash_after_result_object_before_pointer(
    local_service, settings, redis_runtime, monkeypatch
):
    async with _runtime(local_service, settings, redis_runtime, monkeypatch):
        head, _token = await _load(local_service)
        operation = await _enqueue(
            local_service, {"type": "ratios", "metrics": ["dscr"], "async": True}
        )
        analysis_id = operation["payload"]["analysis_id"]
        marker_key = keys.result_key(RVI, head.build_key, analysis_id, "result.json")
        index_key = keys.report_index_key(RVI, analysis_id)
        real_put = local_service.store.put_if_absent

        async def _die_after_object(key, data):
            await real_put(key, data)
            if key == marker_key:
                raise _WorkerDied()

        local_service.store.put_if_absent = _die_after_object
        try:
            with pytest.raises(_WorkerDied):
                await run_operation(_task(operation))
        finally:
            local_service.store.put_if_absent = real_put
        assert (await local_service.ops.get_op(operation["id"]))["status"] == "running"
        first = await local_service.store.get(marker_key)
        assert await local_service.store.stat(index_key) is None
        done = await run_operation(_task(operation))
        assert done["status"] == "succeeded"
        assert await local_service.store.get(marker_key) == first
        assert await local_service.store.stat(index_key) is not None
        stored = await local_service.analyses.result(RVI, analysis_id)
        assert stored["analysis_id"] == analysis_id
        reports = await local_service.analyses._reports(RVI)
        assert [item["analysis_id"] for item in reports] == [analysis_id]


async def test_redelivery_does_not_create_a_second_result(
    local_service, settings, redis_runtime, monkeypatch
):
    async with _runtime(local_service, settings, redis_runtime, monkeypatch):
        head, _token = await _load(local_service)
        operation = await _enqueue(
            local_service, {"type": "ratios", "metrics": ["dscr"], "async": True}
        )
        analysis_id = operation["payload"]["analysis_id"]
        first = await run_operation(_task(operation))
        assert first["status"] == "succeeded"
        marker_key = keys.result_key(RVI, head.build_key, analysis_id, "result.json")
        body = await local_service.store.get(marker_key)
        again = await run_operation(_task(operation))
        assert again["status"] == "skipped"
        assert await local_service.store.get(marker_key) == body
        assert (await local_service.ops.get_op(operation["id"]))[
            "status"
        ] == "succeeded"
        reports = await local_service.analyses._reports(RVI)
        assert [item["analysis_id"] for item in reports] == [analysis_id]


async def test_cancel_after_last_check_publishes_nothing(
    local_service, settings, redis_runtime, monkeypatch
):
    """Отмена после последней проверки _cancelled не оставляет result.json и индекс."""

    import asyncio

    async with _runtime(local_service, settings, redis_runtime, monkeypatch):
        head, _token = await _load(local_service)
        operation = await _enqueue(local_service, {"type": "audit", "async": True})
        analysis_id = operation["payload"]["analysis_id"]
        gate = asyncio.Event()
        release = asyncio.Event()
        real = Analyses._cancelled
        held = {"done": False}

        async def _hold(self, op_id):
            verdict = await real(self, op_id)
            if verdict is False and not held["done"]:
                held["done"] = True
                gate.set()
                await release.wait()
            return verdict

        Analyses._cancelled = _hold
        task = asyncio.create_task(run_operation(_task(operation)))
        try:
            await asyncio.wait_for(gate.wait(), timeout=60)
            cancelled = await local_service.ops.cancel_op(operation["id"], ACTOR)
            assert cancelled["status"] == "cancelled"
            release.set()
            await task
        finally:
            release.set()
            Analyses._cancelled = real
        closed = await local_service.ops.get_op(operation["id"])
        assert closed["status"] == "cancelled"
        assert "outcome" not in closed
        assert "queued" not in closed.values()
        marker_key = keys.result_key(RVI, head.build_key, analysis_id, "result.json")
        index_key = keys.report_index_key(RVI, analysis_id)
        assert await local_service.store.stat(marker_key) is None
        assert await local_service.store.stat(index_key) is None


async def test_cancel_during_publish_does_not_override_commit(
    local_service, settings, redis_runtime, monkeypatch
):
    """Когда фиксация уже началась, cancel_op не ставит cancelled."""

    import asyncio

    async with _runtime(local_service, settings, redis_runtime, monkeypatch):
        head, _token = await _load(local_service)
        operation = await _enqueue(
            local_service, {"type": "ratios", "metrics": ["dscr"], "async": True}
        )
        analysis_id = operation["payload"]["analysis_id"]
        marker_key = keys.result_key(RVI, head.build_key, analysis_id, "result.json")
        gate = asyncio.Event()
        release = asyncio.Event()
        real_put = local_service.store.put_if_absent
        held = {"done": False}

        async def _hold_result(key, data):
            if key == marker_key and not held["done"]:
                held["done"] = True
                gate.set()
                await release.wait()
            return await real_put(key, data)

        local_service.store.put_if_absent = _hold_result
        task = asyncio.create_task(run_operation(_task(operation)))
        try:
            await asyncio.wait_for(gate.wait(), timeout=60)
            answer = await local_service.ops.cancel_op(operation["id"], ACTOR)
            assert answer["status"] != "cancelled"
            release.set()
            done = await task
        finally:
            release.set()
            local_service.store.put_if_absent = real_put
        assert done["status"] == "succeeded"
        assert (await local_service.ops.get_op(operation["id"]))[
            "status"
        ] == "succeeded"
        assert await local_service.store.stat(marker_key) is not None


async def test_cancel_after_compute_publishes_no_traces(
    local_service, settings, redis_runtime, monkeypatch
):
    """Отмена после расчёта и до следов не оставляет committed trace, result и индекс."""

    import asyncio

    async with _runtime(local_service, settings, redis_runtime, monkeypatch):
        head, _token = await _load(local_service)
        operation = await _enqueue(
            local_service, {"type": "ratios", "metrics": ["dscr"], "async": True}
        )
        analysis_id = operation["payload"]["analysis_id"]
        gate = asyncio.Event()
        release = asyncio.Event()
        real = Analyses.compute_metrics

        async def _hold(self, job_id, target, metrics):
            got = await real(self, job_id, target, metrics)
            gate.set()
            await release.wait()
            return got

        Analyses.compute_metrics = _hold
        task = asyncio.create_task(run_operation(_task(operation)))
        try:
            await asyncio.wait_for(gate.wait(), timeout=60)
            cancelled = await local_service.ops.cancel_op(operation["id"], ACTOR)
            assert cancelled["status"] == "cancelled"
            release.set()
            await task
        finally:
            release.set()
            Analyses.compute_metrics = real
        assert (await local_service.ops.get_op(operation["id"]))[
            "status"
        ] == "cancelled"
        marker_key = keys.result_key(RVI, head.build_key, analysis_id, "result.json")
        index_key = keys.report_index_key(RVI, analysis_id)
        assert await local_service.store.stat(marker_key) is None
        assert await local_service.store.stat(index_key) is None
        committed = [
            row
            for row in local_service.trace_pointer.list_analysis(analysis_id)
            if row.get("state") == "committed"
        ]
        assert committed == []


async def test_retry_after_partial_parquet_keeps_one_execution(
    local_service, settings, redis_runtime, monkeypatch
):
    """Обрыв после ratios.parquet: повтор с другим расчётом не смешивает набор."""

    async with _runtime(local_service, settings, redis_runtime, monkeypatch):
        head, _token = await _load(local_service)
        operation = await _enqueue(
            local_service, {"type": "ratios", "metrics": ["dscr"], "async": True}
        )
        analysis_id = operation["payload"]["analysis_id"]
        calls = {"n": 0}
        real = Analyses.compute_metrics

        async def _tagged(self, job_id, target, metrics):
            got = await real(self, job_id, target, metrics)
            calls["n"] += 1
            tag = f"exec-{calls['n']}"
            got = {
                **got,
                "rows": [
                    {**row, "reason": tag, "value": Decimal(calls["n"])}
                    for row in got["rows"]
                ],
            }
            return got

        Analyses.compute_metrics = _tagged
        real_put = local_service.store.put_if_absent
        died = {"ratios": False}

        async def _die_after_ratios(key, data):
            meta = await real_put(key, data)
            if str(key).endswith("/ratios.parquet") and not died["ratios"]:
                died["ratios"] = True
                raise _WorkerDied()
            return meta

        local_service.store.put_if_absent = _die_after_ratios
        try:
            with pytest.raises(_WorkerDied):
                await run_operation(_task(operation))
        finally:
            local_service.store.put_if_absent = real_put
            Analyses.compute_metrics = real
        Analyses.compute_metrics = _tagged
        try:
            done = await run_operation(_task(operation))
        finally:
            Analyses.compute_metrics = real
        assert done["status"] == "succeeded"
        assert calls["n"] == 2
        ratios_key = keys.result_key(RVI, head.build_key, analysis_id, "ratios.parquet")
        marker_key = keys.result_key(RVI, head.build_key, analysis_id, "result.json")
        stored_rows = await local_service.parquet.read(
            await local_service.store.get(ratios_key)
        )
        marker = json.loads(await local_service.store.get(marker_key))
        parquet_tags = {row.get("reason") for row in stored_rows}
        result_tags = {
            row.get("reason") for row in marker["result"]["result_data"]["ratios"]
        }
        assert stored_rows
        assert parquet_tags == result_tags
        assert len(parquet_tags) == 1


async def test_retry_keeps_timestamps_of_the_stored_run(
    local_service, settings, redis_runtime, monkeypatch
):
    """Обрыв после run.parquet: повтор берёт время и описание файла из сохранённых байтов."""

    from finance_analysis.application.analyses import execution, history, publication

    async with _runtime(local_service, settings, redis_runtime, monkeypatch):
        head, _token = await _load(local_service)
        operation = await _enqueue(
            local_service, {"type": "ratios", "metrics": ["dscr"], "async": True}
        )
        analysis_id = operation["payload"]["analysis_id"]
        first = datetime(2020, 1, 2, 3, 4, 5, tzinfo=UTC)
        second = datetime(2024, 6, 7, 8, 9, 10, tzinfo=UTC)
        clock = {"at": first}

        def _frozen():
            return clock["at"]

        monkeypatch.setattr(execution, "now", _frozen)
        monkeypatch.setattr(publication, "now", _frozen)
        monkeypatch.setattr(history, "now", _frozen)
        run_key = keys.result_key(RVI, head.build_key, analysis_id, "run.parquet")
        marker_key = keys.result_key(RVI, head.build_key, analysis_id, "result.json")
        index_key = keys.report_index_key(RVI, analysis_id)
        real_put = local_service.store.put_if_absent
        died = {"run": False}

        async def _die_after_run(key, data):
            meta = await real_put(key, data)
            if key == run_key and not died["run"]:
                died["run"] = True
                raise _WorkerDied()
            return meta

        local_service.store.put_if_absent = _die_after_run
        try:
            with pytest.raises(_WorkerDied):
                await run_operation(_task(operation))
        finally:
            local_service.store.put_if_absent = real_put
        assert await local_service.store.stat(run_key) is not None
        assert await local_service.store.stat(marker_key) is None
        clock["at"] = second
        done = await run_operation(_task(operation))
        assert done["status"] == "succeeded"
        run_blob = await local_service.store.get(run_key)
        run_row = (await local_service.parquet.read(run_blob))[0]
        marker = json.loads(await local_service.store.get(marker_key))
        index = json.loads(await local_service.store.get(index_key))
        created = stamp(run_row["created_at_utc"])
        finished = stamp(run_row["finished_at_utc"])
        assert created == stamp(first)
        assert finished == stamp(first)
        assert marker["created_at_utc"] == created
        assert marker["finished_at_utc"] == finished
        assert index["created_at_utc"] == created
        assert index["issued_at"] == finished
        for rel, meta in marker["files"].items():
            name = rel.rsplit("/", 1)[-1]
            blob = await local_service.store.get(
                keys.result_key(RVI, head.build_key, analysis_id, name)
            )
            assert meta["sha256"] == sha256_bytes(blob)
            assert meta["bytes"] == len(blob)
            assert meta["rows"] == len(await local_service.parquet.read(blob))


async def test_cancelled_operation_is_not_rewritten(
    local_service, settings, redis_runtime, monkeypatch
):
    async with _runtime(local_service, settings, redis_runtime, monkeypatch):
        head, _token = await _load(local_service)
        operation = await _enqueue(
            local_service, {"type": "impact", "target": "PF Model!M537", "async": True}
        )
        analysis_id = operation["payload"]["analysis_id"]
        args = operation["payload"]["stage_args"]
        assert operation["payload"]["stage"] == "analysis.impact"
        assert args["body"]["target"] == "PF Model!M537"
        assert args["build_key"] == head.build_key
        assert "verified_actor" not in args
        assert "user_id" not in args
        assert _resumable(operation) is True
        cancelled = await local_service.ops.cancel_op(operation["id"], ACTOR)
        assert cancelled["status"] == "cancelled"
        delivered = await run_operation(_task(operation))
        assert delivered["status"] == "cancelled"
        assert (await local_service.ops.get_op(operation["id"]))[
            "status"
        ] == "cancelled"
        marker_key = keys.result_key(RVI, head.build_key, analysis_id, "result.json")
        assert await local_service.store.stat(marker_key) is None


async def test_ratios_worker_reads_the_enqueue_snapshot(
    local_service, settings, redis_runtime, monkeypatch
):
    async with _runtime(local_service, settings, redis_runtime, monkeypatch):
        head, token = await _load(local_service)
        operation = await _enqueue(
            local_service, {"type": "ratios", "metrics": ["dscr"], "async": True}
        )
        args = operation["payload"]["stage_args"]
        assert args["state_seq"] == head.state_seq
        assert args["derive_key"] == head.derive_key
        advanced = {
            **head.as_dict(),
            "state_seq": head.state_seq + 999,
            "derive_key": "advanced-derive-not-used-by-ratios",
        }
        await local_service.store.put_if_match(
            keys.head_key(RVI), json.dumps(advanced).encode(), token
        )
        done = await run_operation(_task(operation))
        assert done["status"] == "succeeded", done
        stored = await local_service.analyses.result(RVI, args["analysis_id"])
        assert stored["build_key"] == head.build_key
        assert stored["versions"]["state_seq"] == head.state_seq
        assert stored["versions"]["derive_key"] == head.derive_key
        assert stored["is_latest"] is False


async def test_analysis_full_is_not_resumed_as_the_same_analysis(
    local_service, settings, redis_runtime, monkeypatch
):
    async with _runtime(local_service, settings, redis_runtime, monkeypatch):
        stuck = await create_op(
            local_service.store,
            "analysis",
            RVI,
            ACTOR,
            {
                "stage": "analysis.full",
                "queue": INTERACTIVE,
                "type": "full",
                "analysis_id": "01ARZ3NDEKTSV4RRFFQ69G5FAV",
            },
        )
        await _backdate(local_service.store, stuck["id"])
        resumed = await reconcile_operations()
        assert resumed == {"resent": 0, "closed": 1}
        failed = await local_service.ops.get_op(stuck["id"])
        assert failed["status"] == "failed"
        assert failed["error"]["code"] == "dependency_unavailable"
        assert _resumable(stuck) is False
