"""Фоновый пересчёт не теряет ошибку и успевает ответить 202 до 504."""

from __future__ import annotations

import asyncio
import gc
import logging

import pytest
from httpx import ASGITransport, AsyncClient

from finance_analysis.adapters.api.app import create_app
from finance_analysis.domain.book import Actor
from tests.conftest import JOB

pytestmark = pytest.mark.asyncio


async def test_background_failure_is_logged_and_retrieved(local_service, caplog):
    seen: list[dict] = []
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()

    def handler(loop, context):
        seen.append(context)
        if previous is not None:
            previous(loop, context)

    async def boom():
        raise RuntimeError("book rederive failed")

    loop.set_exception_handler(handler)
    try:
        with caplog.at_level(logging.ERROR, logger="fas.service"):
            task = local_service.spawn(boom())
            await asyncio.wait({task})
            del task
            gc.collect()
            await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(previous)
    assert any(
        record.exc_info is not None and isinstance(record.exc_info[1], RuntimeError) for record in caplog.records
    )
    assert not any("never retrieved" in str(item.get("message", "")) for item in seen)


async def test_slow_rederive_answers_202_inside_the_sync_deadline(settings, local_service, redis_runtime):
    await local_service.ensure(JOB, Actor(), wait_sec=60)
    settings.sync_deadline_ms = 500

    async def stale(job_id, head):
        return "stale-derive"

    async def slow(job_id):
        await asyncio.sleep(1.5)
        head, _token = await local_service._read_head(job_id)
        assert head is not None
        return head

    local_service._current_derive = stale
    local_service._rederive_under_lock = slow
    app = create_app(settings, service=local_service, support=redis_runtime)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fas") as client:
        book = await client.get(f"/v1/books/{JOB}")
    assert book.status_code == 202, book.text
    assert book.json()["id"]
    await local_service.settle()
