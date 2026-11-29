"""Проекция stage и progress в read_op.

Числа 0.2, 0.4, 0.6, 0.8, 0.9 — позиция стадии в конвейере
(loading, semantics, mapping, evaluating, rendering), не доля сделанной работы.
"""

from __future__ import annotations

from finance_analysis.adapters.storage.store import LocalStore
from finance_analysis.application.operations import append_event, create_op, read_op
from finance_analysis.domain.book import Actor


async def _running(tmp_path):
    store = LocalStore(tmp_path / "ops")
    operation = await create_op(store, "analysis", None, Actor(), {"type": "full"})
    return store, operation["id"]


async def test_late_progress_after_succeeded_does_not_rewind(tmp_path):
    store, op_id = await _running(tmp_path)
    await append_event(store, op_id, {"type": "progress", "stage": "rendering"})
    await append_event(store, op_id, {"status": "succeeded"})
    await append_event(store, op_id, {"type": "progress", "stage": "evaluating"})
    body = await read_op(store, op_id)
    assert body["status"] == "succeeded"
    assert body["progress"] == 1
    assert body["stage"] == "rendering"


async def test_late_progress_after_cancelled_does_not_move(tmp_path):
    store, op_id = await _running(tmp_path)
    await append_event(store, op_id, {"type": "progress", "stage": "evaluating"})
    await append_event(store, op_id, {"status": "cancelled"})
    await append_event(store, op_id, {"type": "progress", "stage": "rendering"})
    body = await read_op(store, op_id)
    assert body["status"] == "cancelled"
    assert body["progress"] == 0.8
    assert body["stage"] == "evaluating"


async def test_new_run_attempt_drops_the_stage_of_the_crashed_worker(tmp_path):
    store, op_id = await _running(tmp_path)
    await append_event(store, op_id, {"type": "progress", "stage": "evaluating"})
    await append_event(
        store,
        op_id,
        {"type": "run.started", "status": "running", "run_attempt": 2},
    )
    body = await read_op(store, op_id)
    assert body["status"] == "running"
    assert body["progress"] == 0
    assert "stage" not in body


async def test_requeue_running_does_not_keep_the_failed_attempt_progress(tmp_path):
    store, op_id = await _running(tmp_path)
    await append_event(store, op_id, {"type": "progress", "stage": "evaluating"})
    await append_event(store, op_id, {"status": "failed"})
    await append_event(store, op_id, {"status": "running", "type": "requeue"})
    body = await read_op(store, op_id)
    assert body["status"] == "running"
    assert body["progress"] == 0
    assert "stage" not in body
