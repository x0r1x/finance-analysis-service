"""Отмена не открывается снова поздним прогрессом или успехом."""

import pytest

from finance_analysis.adapters.storage.store import LocalStore
from finance_analysis.application.analyses import Analyses
from finance_analysis.application.operations import (
    Operations,
    append_event,
    create_op,
    read_op,
)
from finance_analysis.domain.book import Actor


@pytest.mark.asyncio
async def test_progress_after_cancel_does_not_reopen_the_operation(
    settings, redis_runtime, tmp_path
):
    store = LocalStore(tmp_path / "ops")
    operation = await create_op(store, "analysis", None, Actor(), {"type": "full"})
    ops = Operations(settings, store, redis_runtime)
    await ops.progress_op(operation["id"], "loading")
    await ops.cancel_op(operation["id"], Actor())
    await ops.progress_op(operation["id"], "evaluating")
    await ops.finish_op(operation["id"], "succeeded", result={"analysis_id": "x"})

    async def stale_running(op_id):
        body = await read_op(store, op_id)
        return {**body, "status": "running"}

    ops.get_op = stale_running
    await ops.progress_op(operation["id"], "rendering")
    assert (await read_op(store, operation["id"]))["status"] == "cancelled"


@pytest.mark.asyncio
async def test_later_success_does_not_replace_cancel(settings, redis_runtime, tmp_path):
    store = LocalStore(tmp_path / "ops")
    operation = await create_op(store, "analysis", None, Actor(), {"type": "full"})
    await append_event(
        store, operation["id"], {"status": "cancelled", "result": {"actor": "a"}}
    )
    await append_event(
        store, operation["id"], {"status": "succeeded", "result": {"analysis_id": "x"}}
    )
    body = await read_op(store, operation["id"])
    assert body["status"] == "cancelled"
    assert body["result"] == {"actor": "a"}

    fresh = await create_op(store, "analysis", None, Actor(), {"type": "full"})
    await redis_runtime.cache_set(f"fas:op:{fresh['id']}:cancel", b"1", 60)
    ops = Operations(settings, store, redis_runtime)
    await ops.finish_op(fresh["id"], "succeeded", result={"analysis_id": "x"})
    assert (await read_op(store, fresh["id"]))["status"] == "running"


@pytest.mark.asyncio
async def test_full_does_not_save_after_cancel():
    saved: list[str] = []

    class Support:
        async def cache_get(self, key):
            return b"1"

    class Svc:
        support = Support()
        finished: tuple | None = None

        async def get_op(self, op_id):
            return {"status": "running"}

        async def finish_op(self, op_id, status, **fields):
            self.finished = (op_id, status)

        async def progress_op(self, op_id, stage):
            saved.append(stage)

    svc = Svc()
    analyses = Analyses(svc, svc)

    async def unused(*args, **kwargs):
        saved.append("work")

    analyses.input = unused
    analyses._save_tables = unused
    await analyses.execute_full(
        "job", None, "analysis", ["dscr"], None, {}, Actor(), "op"
    )
    assert saved == []
    assert svc.finished == ("op", "cancelled")
