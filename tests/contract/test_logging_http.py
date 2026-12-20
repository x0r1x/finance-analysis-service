"""Канонический access-лог, health silence, traceback и корреляция."""

import logging

from fastapi.testclient import TestClient

from finance_analysis.adapters.api.app import create_app
from finance_analysis.adapters.logging.config import configure_logging
from finance_analysis.domain.kernel import NotFound
from finance_analysis.settings import Settings


def _app():
    configure_logging(service="fas-api", version="0.23.0", level="DEBUG", fmt="json")
    return create_app(Settings(_env_file=None), service=object(), support=object())


def _events(caplog, name: str):
    found = []
    for record in caplog.records:
        event = getattr(record, "event", None) or record.getMessage()
        if event == name or name in record.getMessage():
            found.append(record)
    return found


def test_canonical_access_log_for_2xx_4xx_500_504(caplog):
    app = _app()

    @app.fastapi.get("/v1/_probe_ok")
    async def ok():
        return {"ok": True}

    @app.fastapi.get("/v1/_probe_missing")
    async def missing():
        raise NotFound("gone")

    @app.fastapi.get("/v1/_probe_boom")
    async def boom():
        raise TypeError("probe-boom")

    @app.fastapi.get("/v1/_probe_slow")
    async def slow():
        import asyncio

        await asyncio.Event().wait()

    with caplog.at_level(logging.DEBUG), TestClient(app) as client:
        ok_response = client.get("/v1/_probe_ok", headers={"X-Request-Id": "rid-ok"})
        missing_response = client.get("/v1/_probe_missing")
        boom_response = client.get(
            "/v1/_probe_boom", headers={"X-Request-Id": "rid-boom"}
        )
        slow_response = client.get(
            "/v1/_probe_slow", headers={"X-Fas-Deadline-Ms": "30"}
        )

    assert ok_response.status_code == 200
    assert ok_response.headers["X-Request-Id"] == "rid-ok"
    assert missing_response.status_code == 404
    assert boom_response.status_code == 500
    assert slow_response.status_code == 504

    access = [
        record
        for record in caplog.records
        if record.name == "fas.http" and record.getMessage() == "http_request"
    ]
    statuses = {getattr(record, "status", None) for record in access}
    assert {200, 404, 500, 504} <= statuses
    by_status = {getattr(record, "status", None): record for record in access}
    assert by_status[200].levelno == logging.INFO
    assert by_status[404].levelno == logging.WARNING
    assert by_status[500].levelno == logging.ERROR
    assert by_status[504].levelno == logging.ERROR
    assert getattr(by_status[200], "request_id", None) == "rid-ok"
    assert getattr(by_status[200], "route", None) == "/v1/_probe_ok"
    assert getattr(by_status[504], "deadline_ms", None) is not None
    assert getattr(by_status[404], "error_code", None) == "not_found"


def test_health_and_metrics_are_silent_at_info(caplog):
    app = _app()
    with caplog.at_level(logging.INFO), TestClient(app) as client:
        client.get("/health/live")
        client.get("/metrics")
    access = [
        record
        for record in caplog.records
        if record.levelno >= logging.INFO
        and record.name == "fas.http"
        and record.getMessage() == "http_request"
    ]
    assert access == []


def test_unexpected_error_still_has_one_traceback(caplog):
    app = _app()

    @app.fastapi.get("/v1/_probe_unexpected/{item}")
    async def probe(item: str):
        raise TypeError("probe-unexpected-code-error")

    with caplog.at_level(logging.ERROR), TestClient(app) as client:
        response = client.get(
            "/v1/_probe_unexpected/example",
            headers={"X-Request-Id": "probe-request-id"},
        )
    assert response.status_code == 500
    traces = [item for item in caplog.records if item.exc_info]
    assert len(traces) == 1
    assert (
        "probe-request-id" in traces[0].getMessage()
        or getattr(traces[0], "request_id", None) == "probe-request-id"
    )


def test_invalid_request_id_is_replaced_on_response():
    app = _app()
    with TestClient(app) as client:
        response = client.get("/health/live", headers={"X-Request-Id": "bad id"})
    assert response.headers["X-Request-Id"] != "bad id"
    assert len(response.headers["X-Request-Id"]) == 32
