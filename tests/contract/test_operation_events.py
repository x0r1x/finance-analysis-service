"""HTTP-проверка одного поведения анализа. Один тест — один исход."""

from __future__ import annotations

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

from finance_analysis.adapters.api.app import create_app
from finance_analysis.domain.book import Actor
from tests.books import job_id

pytestmark = pytest.mark.asyncio

RVI = job_id("rvi")
HEADERS = {"X-User-Id": "alex", "X-Client-Id": "desk"}


@pytest.fixture
def app(settings, local_service, redis_runtime):
    return create_app(settings, service=local_service, support=redis_runtime)


def _client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://fas", timeout=120)


def _sse(body: str) -> list[tuple[str, str]]:
    found = []
    for block in body.split("\n\n"):
        if not block.strip() or block.lstrip().startswith(":"):
            continue
        seq, kind = "", ""
        for line in block.splitlines():
            if line.startswith("id: "):
                seq = line[4:]
            elif line.startswith("event: "):
                kind = line[7:]
        if kind:
            found.append((seq, kind))
    return found


async def test_event_stream_is_not_acceptable_on_json_routes(app):
    async with _client(app) as client:
        denied = await client.get("/v1/capabilities", headers={**HEADERS, "Accept": "text/event-stream"})
        assert denied.status_code == 406, denied.text
        glossary = await client.get("/v1/glossary/events", headers={**HEADERS, "Accept": "text/event-stream"})
        assert glossary.status_code == 406, glossary.text


async def _ready_analysis(client, local_service) -> str:
    """Книга уже загружена, поэтому 202 — операция анализа, а не book.load."""

    await local_service.perform_load(RVI, actor=Actor(), fence=1)
    await local_service.settle()
    full = await client.post(
        f"/v1/books/{RVI}/analyses", headers=HEADERS, json={"type": "full", "metrics": ["dscr"]},
    )
    assert full.status_code == 202, full.text
    assert full.json()["kind"] == "analysis"
    op_id = full.json()["id"]
    done = await client.get(f"/v1/operations/{op_id}", headers=HEADERS, params={"wait_ms": 30000})
    body = done.json()
    assert body["status"] == "succeeded", done.text
    assert body["kind"] == "analysis"
    assert body["result"]["analysis_id"]
    return op_id


async def test_operation_events_resume_after_the_first_id(app, local_service, task_workers):
    async with _client(app) as client:
        op_id = await _ready_analysis(client, local_service)
        stream = await client.get(
            f"/v1/operations/{op_id}/events",
            headers={**HEADERS, "Accept": "text/event-stream"},
        )
        assert stream.status_code == 200, stream.text
        events = _sse(stream.text)
        assert any(kind == "progress" for _seq, kind in events)
        assert events[-1][1] == "done"
        resumed = await client.get(
            f"/v1/operations/{op_id}/events",
            headers={**HEADERS, "Accept": "text/event-stream", "Last-Event-ID": events[0][0]},
        )
        tail = _sse(resumed.text)
        assert tail
        assert all(int(seq) > int(events[0][0]) for seq, _kind in tail)
        assert tail[-1][1] == "done"


async def test_sse_disabled_hides_the_stream_and_keeps_the_operation(
    app, local_service, settings, task_workers,
):
    async with _client(app) as client:
        op_id = await _ready_analysis(client, local_service)
        settings.sse_enabled = False
        try:
            off = await client.get(
                f"/v1/operations/{op_id}/events",
                headers={**HEADERS, "Accept": "text/event-stream"},
            )
            assert off.status_code == 404, off.text
            still = await client.get(f"/v1/operations/{op_id}", headers=HEADERS)
            assert still.status_code == 200, still.text
        finally:
            settings.sse_enabled = True


async def test_sse_reads_the_store_when_pubsub_is_quiet(app, local_service, redis_runtime, settings):
    settings.sse_heartbeat_sec = 1
    real = redis_runtime.messages
    entered = asyncio.Event()

    async def quiet(channel):
        if str(channel).startswith("fas:op:"):
            entered.set()
            while True:
                await asyncio.sleep(30)
                yield "no"
        async for item in real(channel):
            yield item

    redis_runtime.messages = quiet
    task: asyncio.Task | None = None
    try:
        op = await local_service.create_op("analysis", None, Actor(), {"type": "full"})
        async with _client(app) as client:
            task = asyncio.create_task(
                client.get(
                    f"/v1/operations/{op['id']}/events",
                    headers={**HEADERS, "Accept": "text/event-stream"},
                )
            )
            await asyncio.wait_for(entered.wait(), timeout=5)
            await local_service.finish_op(
                op["id"], "succeeded", result={"analysis_id": "01ARZ3NDEKTSV4RRFFQ69G5FAV"}
            )
            response = await asyncio.wait_for(task, timeout=5)
        assert response.status_code == 200, response.text
        assert "event: done" in response.text
    finally:
        redis_runtime.messages = real
        if task is not None and not task.done():
            task.cancel()
