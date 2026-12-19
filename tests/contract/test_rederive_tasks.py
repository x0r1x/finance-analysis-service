"""Фоновый пересчёт возвращает операцию до дедлайна HTTP-запроса."""

from __future__ import annotations

import asyncio
import gc
import logging
from dataclasses import replace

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
        record.exc_info is not None and isinstance(record.exc_info[1], RuntimeError)
        for record in caplog.records
    )
    assert not any("never retrieved" in str(item.get("message", "")) for item in seen)


@pytest.mark.parametrize("fails", [False, True], ids=["published", "failed"])
async def test_slow_rederive_answers_202_and_finishes_operation(
    settings,
    local_service,
    redis_runtime,
    monkeypatch,
    caplog,
    fails,
):
    first = await local_service.ensure(JOB, Actor(), wait_sec=60)
    await local_service.settle()
    version = "0" * 16
    local_service.model_types = replace(local_service.model_types, version=version)
    problem = RuntimeError("rederive test failure")

    if fails:

        async def fail_derive(*_args):
            raise problem

        monkeypatch.setattr(local_service, "_fold_derived", fail_derive)

    app = create_app(settings, service=local_service, support=redis_runtime)
    book_url = f"/v1/books/{JOB}"
    try:
        with caplog.at_level(logging.ERROR, logger="fas.service"):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://fas"
            ) as client:
                async with redis_runtime.lock(f"book:{JOB}", settings.lock_ttl_ms):
                    accepted = await client.get(
                        book_url, headers={"X-FAS-Deadline-Ms": "1500"}
                    )
                    assert accepted.status_code == 202, accepted.text
                    op_id = accepted.json()["id"]
                    op_url = accepted.headers["operation-location"]
                    assert op_url == f"/v1/operations/{op_id}"
                    pending = await client.get(op_url)
                    assert pending.status_code == 200, pending.text
                    assert pending.json()["status"] in {"queued", "running"}

                finished = await client.get(op_url, params={"wait_ms": 10000})
                assert finished.status_code == 200, finished.text
                outcome = finished.json()
                assert outcome["id"] == op_id

                if fails:
                    assert outcome["status"] == "failed", outcome
                    assert outcome["error"]["detail"] == str(problem)
                    assert any(
                        record.exc_info and record.exc_info[1] is problem
                        for record in caplog.records
                    )
                    current, _ = await local_service.books.read_head(JOB)
                    assert current.derive_key == first.derive_key
                else:
                    assert outcome["status"] == "succeeded", outcome
                    assert local_service.fold_runs == 1
                    refreshed = await client.get(book_url)
                    assert refreshed.status_code == 200, refreshed.text
                    assert refreshed.json()["build_key"] == first.build_key
                    assert refreshed.json()["derive_key"] != first.derive_key
                    assert refreshed.json()["versions"]["model_types"] == version
                    assert local_service.fold_runs == 1
    finally:
        await local_service.settle()
