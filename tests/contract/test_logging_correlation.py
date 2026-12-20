"""Корреляция: builder headers, payload очереди, traceback шага воркера."""

import logging

import httpx

from finance_analysis.adapters.builder.http import HttpBuilder
from finance_analysis.adapters.logging.config import configure_logging
from finance_analysis.adapters.logging.context import (
    bind_contextvars,
    clear_contextvars,
)
from finance_analysis.adapters.queue import runner
from finance_analysis.settings import Settings


async def test_builder_forwards_request_id_and_traceparent():
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["x-request-id"] = request.headers.get("x-request-id", "")
        seen["traceparent"] = request.headers.get("traceparent", "")
        return httpx.Response(200, json={"ok": True})

    configure_logging(service="fas-api", version="0.23.0", level="INFO", fmt="json")
    clear_contextvars()
    bind_contextvars(
        request_id="rid-builder",
        traceparent="00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
        trace_id="4bf92f3577b34da6a3ce929d0e0e4736",
        span_id="00f067aa0ba902b7",
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    builder = HttpBuilder(
        Settings(_env_file=None, BUILDER_BASE_URL="http://builder"),
        client=client,
    )
    try:
        await builder._request("GET", "/v1/ping")
    finally:
        await client.aclose()
        clear_contextvars()
    assert seen["x-request-id"] == "rid-builder"
    assert seen["traceparent"].startswith("00-4bf92f3577b34da6a3ce929d0e0e4736-")


async def test_submit_stores_request_id_and_traceparent_in_payload(monkeypatch):
    from finance_analysis.adapters.queue import TaskiqJobs
    from finance_analysis.domain.book import Actor

    captured: dict = {}

    async def fake_create_op(store, kind, job_id, actor, payload, *, op_id=None):
        captured["payload"] = payload
        return {"id": op_id or "op1"}

    jobs = TaskiqJobs.__new__(TaskiqJobs)
    jobs.settings = Settings(_env_file=None)
    jobs.store = object()
    jobs.redis = type(
        "R", (), {"publish": staticmethod(lambda *a, **k: _async_none())}
    )()
    jobs.brokers = {}

    async def kick(payload):
        captured["kicked"] = payload

    jobs.kick = kick  # type: ignore[method-assign]
    monkeypatch.setattr(
        "finance_analysis.adapters.queue.jobs.create_op", fake_create_op
    )
    clear_contextvars()
    bind_contextvars(
        request_id="rid-queue",
        traceparent="00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
    )
    try:
        await jobs.submit(
            "analysis",
            {"job_id": "job-1", "stage": "sleep"},
            queue="fas:batch",
            actor=Actor(),
        )
    finally:
        clear_contextvars()
    assert captured["payload"]["request_id"] == "rid-queue"
    assert captured["payload"]["traceparent"].startswith("00-")
    assert captured["kicked"]["request_id"] == "rid-queue"


async def _async_none():
    return None


async def test_service_stage_logs_exception(caplog, monkeypatch):
    class Boom:
        def __init__(self) -> None:
            self.stages = {"mapping": self.mapping}

        async def mapping(self, **_kwargs):
            raise RuntimeError("stage-boom")

    async def current():
        return Boom()

    monkeypatch.setattr(runner.runtime_mod, "current_worker_service", current)
    configure_logging(service="fas-worker", version="0.23.0", level="INFO", fmt="json")
    with caplog.at_level(logging.ERROR):
        result = await runner._service_stage(
            "mapping", {"job_id": "job-9", "secret_cell": "do-not-log"}, "op-9"
        )
    assert result["status"] == "failed"
    logged = [
        record
        for record in caplog.records
        if record.getMessage() == "task_stage_failed"
        and record.exc_info
        and "stage-boom" in str(record.exc_info[1])
    ]
    assert logged
    text = " ".join(record.getMessage() for record in caplog.records)
    extras = " ".join(str(record.__dict__) for record in caplog.records)
    assert "do-not-log" not in text
    assert "do-not-log" not in extras
    assert "op-9" in text or "op-9" in extras


def test_create_op_source_reads_contextvars():
    from pathlib import Path

    source = Path("src/finance_analysis/application/operations.py").read_text()
    assert "request_id" in source
    assert "traceparent" in source
