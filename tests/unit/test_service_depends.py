"""Depends на служебных маршрутах не попадает в OpenAPI и побеждает app.state."""

from __future__ import annotations

import json

from httpx import ASGITransport, AsyncClient

from finance_analysis.adapters.api.app import create_app
from finance_analysis.adapters.api.deps import get_service
from finance_analysis.domain.errors import DependencyUnavailable
from finance_analysis.settings import Settings

# Растёт вместе с переводом маршрутов. Метод нужен: GET и POST делят часть путей.
_SERVICE_ROUTES = frozenset({
    ("GET", "/health/ready"),
    ("GET", "/v1/capabilities"),
    ("GET", "/v1/metrics"),
    ("GET", "/v1/metrics/{metric_id}"),
    ("GET", "/v1/books/{job_id}/semantics"),
    ("GET", "/v1/books/{job_id}/mapping"),
    ("GET", "/v1/books/{job_id}/cash-balance-profile"),
    ("GET", "/v1/books/{job_id}/questions"),
    ("GET", "/v1/books/{job_id}/coverage"),
    ("GET", "/v1/books/{job_id}/metrics/{metric_id}/trace"),
    ("GET", "/v1/books/{job_id}/decisions"),
    ("POST", "/v1/books/{job_id}/mapping:infer"),
    ("GET", "/v1/operations/{op_id}"),
    ("GET", "/v1/operations/{op_id}/events"),
    ("GET", "/v1/operations"),
    ("POST", "/v1/operations/{op_id}:cancel"),
    ("POST", "/v1/books/{job_id}/analyses"),
    ("POST", "/v1/books/{job_id}:compare"),
    ("GET", "/v1/books/{job_id}/analyses"),
    ("DELETE", "/v1/books/{job_id}/analyses/{analysis_id}"),
    ("GET", "/v1/books/{job_id}/analyses/{analysis_id}"),
    ("GET", "/v1/books/{job_id}/analyses/{analysis_id}/report"),
    ("GET", "/v1/books/{job_id}/analyses/{analysis_id}/traces"),
    ("GET", "/v1/books/{job_id}/analyses/{analysis_id}/traces/{execution_id}"),
    ("GET", "/v1/books/{job_id}/findings"),
    ("GET", "/v1/books/{job_id}/findings/{fingerprint}"),
    ("POST", "/v1/books/{job_id}:load"),
    ("GET", "/v1/books/{job_id}/builds"),
    ("GET", "/v1/books/{job_id}/builds/{build_key}"),
    ("GET", "/v1/books/{job_id}"),
    ("POST", "/v1/books/{job_id}/series"),
    ("POST", "/v1/books/{job_id}/slice"),
    ("POST", "/v1/books/{job_id}/expression"),
    ("POST", "/v1/books/{job_id}/periods:resolve"),
    ("POST", "/v1/books/{job_id}/decisions"),
})


def _fastapi():
    return create_app(Settings(_env_file=None)).fastapi


def test_openapi_has_no_service_parameter_and_selected_routes_depend() -> None:
    app = _fastapi()
    schema = app.openapi()
    assert "FasService" not in json.dumps(schema.get("components") or {})
    for path, operations in schema["paths"].items():
        for method, operation in operations.items():
            if method.startswith("x-"):
                continue
            names = {item.get("name") for item in operation.get("parameters") or []}
            assert "service" not in names, (method, path)
            assert "request" not in names, (method, path)
    seen = set()
    for route in app.routes:
        path = getattr(route, "path", None)
        dependant = getattr(route, "dependant", None)
        if dependant is None:
            continue
        for method in getattr(route, "methods", None) or ():
            if method in {"HEAD", "OPTIONS"}:
                continue
            key = (method, path)
            if key not in _SERVICE_ROUTES:
                continue
            calls = [item.call for item in dependant.dependencies]
            assert get_service in calls, key
            seen.add(key)
    assert seen == _SERVICE_ROUTES


async def test_ready_and_metrics_see_the_override() -> None:
    class _Ready:
        async def ready(self):
            return {"status": "ok"}

    app = create_app(Settings(_env_file=None), service=_Ready(), support=object())

    def boom():
        raise DependencyUnavailable("override")

    app.fastapi.dependency_overrides[get_service] = boom
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fas") as client:
            ready = await client.get("/health/ready")
            metrics = await client.get("/v1/metrics")
    finally:
        app.fastapi.dependency_overrides.clear()
    assert ready.status_code == 503, ready.text
    assert ready.json()["detail"] == "override"
    assert metrics.status_code == 503, metrics.text
    assert metrics.json()["detail"] == "override"
    assert app.fastapi.dependency_overrides == {}
