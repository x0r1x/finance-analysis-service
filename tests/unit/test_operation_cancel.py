"""Отмена не открывается снова поздним прогрессом или успехом."""

import pytest

from finance_analysis.adapters.storage.store import LocalStore
from finance_analysis.application.analyses import Analyses
from finance_analysis.application.operations import append_event, create_op, read_op
from finance_analysis.application.service import FasService
from finance_analysis.domain.book import Actor


@pytest.mark.asyncio
async def test_progress_after_cancel_does_not_reopen_the_operation(redis_runtime, tmp_path):
    store = LocalStore(tmp_path / "ops")
    operation = await create_op(store, "analysis", None, Actor(), {"type": "full"})
    svc = type("Svc", (), {"store": store, "support": redis_runtime})()

    async def get_op(op_id):
        return await read_op(store, op_id)

    svc.get_op = get_op
    svc.finish_op = lambda op_id, status, **fields: FasService.finish_op(svc, op_id, status, **fields)
    await FasService.progress_op(svc, operation["id"], "loading")
    await FasService.cancel_op(svc, operation["id"], Actor())
    await FasService.progress_op(svc, operation["id"], "evaluating")
    await FasService.finish_op(svc, operation["id"], "succeeded", result={"analysis_id": "x"})

    async def stale_running(op_id):
        body = await read_op(store, op_id)
        return {**body, "status": "running"}

    svc.get_op = stale_running
    await FasService.progress_op(svc, operation["id"], "rendering")
    assert (await read_op(store, operation["id"]))["status"] == "cancelled"


@pytest.mark.asyncio
async def test_later_success_does_not_replace_cancel(redis_runtime, tmp_path):
    store = LocalStore(tmp_path / "ops")
    operation = await create_op(store, "analysis", None, Actor(), {"type": "full"})
    await append_event(store, operation["id"], {"status": "cancelled", "result": {"actor": "a"}})
    await append_event(store, operation["id"], {"status": "succeeded", "result": {"analysis_id": "x"}})
    body = await read_op(store, operation["id"])
    assert body["status"] == "cancelled"
    assert body["result"] == {"actor": "a"}

    fresh = await create_op(store, "analysis", None, Actor(), {"type": "full"})
    await redis_runtime.cache_set(f"fas:op:{fresh['id']}:cancel", b"1", 60)
    svc = type("Svc", (), {"store": store, "support": redis_runtime})()

    async def get_op(op_id):
        return await read_op(store, op_id)

    svc.get_op = get_op
    await FasService.finish_op(svc, fresh["id"], "succeeded", result={"analysis_id": "x"})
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

    analyses._input = unused
    analyses._save_tables = unused
    await analyses._execute_full("job", None, "analysis", ["dscr"], None, {}, Actor(), "op")
    assert saved == []
    assert svc.finished == ("op", "cancelled")
