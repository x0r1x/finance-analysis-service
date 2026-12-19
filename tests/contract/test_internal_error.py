# ruff: noqa: F811
import asyncio
import logging
import traceback

import pytest
from fastapi.testclient import TestClient

from finance_analysis.adapters.api.app import create_app
from finance_analysis.domain.kernel import DependencyUnavailable, NotFound
from finance_analysis.settings import Settings
from tests.conftest import JOB
from tests.contract.test_decisions_deadline import (
    HEADERS,
    URL,
    decision,
    http,  # noqa: F401
    loaded,  # noqa: F401
)


@pytest.mark.parametrize(
    "use_guard", [True, False], ids=["middleware", "fastapi-fallback"]
)
def test_unexpected_error_has_safe_response_and_one_traceback(caplog, use_guard):
    app = create_app(Settings(_env_file=None), service=object(), support=object())
    if not use_guard:
        # Exercise FastAPI's server error handler with a matched route.
        app.fastapi.user_middleware.clear()

    @app.fastapi.get("/v1/_probe_unexpected/{item}")
    async def probe(item: str):
        raise TypeError("probe-unexpected-code-error")

    headers = {"X-User-Id": "probe"}
    if use_guard:
        headers["X-Request-Id"] = "probe-request-id"
    with (
        caplog.at_level(logging.ERROR),
        TestClient(app) as client,
    ):
        response = client.get("/v1/_probe_unexpected/example", headers=headers)

    assert response.status_code == 500, response.text
    assert response.headers["content-type"] == "application/problem+json"
    assert "Retry-After" not in response.headers
    request_id = response.headers["X-Request-Id"]
    assert request_id and request_id != "unknown"
    if use_guard:
        assert request_id == headers["X-Request-Id"]
    body = response.json()
    assert body["status"] == 500
    assert body["type"] == "urn:fas:problem:internal_error"
    assert body["code"] == "internal_error"
    assert body["retryable"] is False
    assert body["detail"] == "внутренняя ошибка"
    assert body["instance"] == request_id
    assert "probe-unexpected-code-error" not in response.text

    [record] = [item for item in caplog.records if item.levelno >= logging.ERROR]
    assert request_id in record.getMessage()
    assert "GET" in record.getMessage()
    assert "/v1/_probe_unexpected/{item}" in record.getMessage()
    assert "/v1/_probe_unexpected/example" not in record.getMessage()
    formatted = "".join(traceback.format_exception(*record.exc_info))
    assert "Traceback" in formatted
    assert "TypeError: probe-unexpected-code-error" in formatted


def test_expected_errors_keep_their_contract(caplog):
    app = create_app(Settings(_env_file=None), service=object(), support=object())

    @app.fastapi.get("/v1/_probe_dependency")
    async def dependency():
        raise DependencyUnavailable("dependency probe", extra={"retry_after": 3})

    @app.fastapi.get("/v1/_probe_not_found")
    async def not_found():
        raise NotFound("not found probe")

    @app.fastapi.get("/v1/_probe_deadline")
    async def deadline():
        await asyncio.Event().wait()

    with TestClient(app) as client:
        dependency_response = client.get("/v1/_probe_dependency")
        typed_response = client.get("/v1/_probe_not_found")
        deadline_response = client.get(
            "/v1/_probe_deadline", headers={"X-Fas-Deadline-Ms": "30"}
        )

    for response, status, code, retryable, retry_after in (
        (dependency_response, 503, "dependency_unavailable", True, "3"),
        (typed_response, 404, "not_found", False, None),
        (deadline_response, 504, "deadline_exceeded", True, "1"),
    ):
        assert response.status_code == status
        assert response.json()["code"] == code
        assert response.json()["retryable"] is retryable
        assert response.json()["instance"] == response.headers["X-Request-Id"]
        assert response.headers.get("Retry-After") == retry_after
    assert dependency_response.json()["detail"] == "dependency probe"
    assert dependency_response.json()["retry_after"] == 3
    assert typed_response.json()["detail"] == "not found probe"
    assert not [item for item in caplog.records if item.levelno >= logging.ERROR]


async def test_client_disconnect_cancels_without_an_error_response(caplog):
    app = create_app(Settings(_env_file=None))
    started = asyncio.Event()
    cancelled = asyncio.Event()
    sent = []

    @app.fastapi.get("/v1/_probe_disconnect")
    async def disconnect():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    incoming = asyncio.Queue()
    incoming.put_nowait({"type": "http.request", "body": b"", "more_body": False})

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/v1/_probe_disconnect",
        "headers": [],
        "query_string": b"",
    }
    task = asyncio.create_task(app(scope, incoming.get, send))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        incoming.put_nowait({"type": "http.disconnect"})
        await asyncio.wait_for(task, timeout=2)
    finally:
        if not task.done():
            task.cancel()
    assert cancelled.is_set()
    assert sent == []
    assert not [item for item in caplog.records if item.levelno >= logging.ERROR]


def test_openapi_describes_internal_error():
    app = create_app(Settings(_env_file=None))
    schemas = app.fastapi.openapi()
    response = schemas["paths"]["/v1/metrics"]["get"]["responses"]["500"]
    assert "internal_error" in response["description"]
    assert "application/problem+json" in response["content"]


@pytest.mark.parametrize(
    ("status", "code", "retry_after"),
    [
        (503, "dependency_unavailable", "3"),
        (504, "deadline_exceeded", "1"),
        (500, "internal_error", None),
    ],
)
async def test_decisions_keep_http_problem_contract(
    http,
    loaded,
    local_service,
    redis_runtime,
    monkeypatch,
    caplog,
    status,
    code,
    retry_after,
):
    _, target = loaded
    request_id = f"decisions-problem-{status}"
    headers = {**HEADERS, "X-Request-Id": request_id}
    private_detail = "synthetic decision write exception"

    async def fail_write(*_args):
        if status == 503:
            raise DependencyUnavailable(
                "decision store unavailable", extra={"retry_after": 3}
            )
        raise RuntimeError(private_detail)

    async def slow_rate_limit(*_args):
        await asyncio.Event().wait()

    if status == 504:
        monkeypatch.setattr(redis_runtime, "rate_limit", slow_rate_limit)
        headers["X-FAS-Deadline-Ms"] = "100"
    else:
        monkeypatch.setattr(local_service, "_apply_decisions", fail_write)

    with caplog.at_level(logging.ERROR):
        response = await http.post(URL, headers=headers, json=decision(target))
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers.get("retry-after") == retry_after
    body = response.json()
    assert body["code"] == code
    assert body["retryable"] is (status != 500)
    assert body["instance"] == response.headers["x-request-id"] == request_id
    assert private_detail not in response.text
    failures = [record for record in caplog.records if record.levelno >= logging.ERROR]
    if status == 500:
        [record] = failures
        assert request_id in record.getMessage()
        assert "/v1/books/{job_id}/decisions" in record.getMessage()
        assert record.exc_info is not None and str(record.exc_info[1]) == private_detail
    else:
        assert failures == []
    print(
        {
            "http": status,
            "code": code,
            "retryable": body["retryable"],
            "retry_after": retry_after,
            "error_logs": len(failures),
        }
    )
    assert await local_service.list_decisions(JOB) == {
        "items": [],
        "next_page_token": None,
    }
