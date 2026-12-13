"""Depends на служебных маршрутах не попадает в OpenAPI и побеждает app.state."""

from __future__ import annotations

import json

from httpx import ASGITransport, AsyncClient

from finance_analysis.adapters.api.app import create_app
from finance_analysis.adapters.api.deps import get_service
from finance_analysis.domain.errors import DependencyUnavailable
from finance_analysis.settings import Settings

# Служебные маршруты без сервиса: живость, метрики процесса и страницы документации.
_WITHOUT_SERVICE = frozenset({
    "/openapi.json",
    "/docs",
    "/docs/oauth2-redirect",
    "/redoc",
    "/health/live",
    "/metrics",
})
# 55 обработчиков route/ плюс ready и capabilities.
_SERVICE_ROUTE_COUNT = 57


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
        if dependant is None or path in _WITHOUT_SERVICE:
            continue
        for method in getattr(route, "methods", None) or ():
            if method in {"HEAD", "OPTIONS"}:
                continue
            calls = [item.call for item in dependant.dependencies]
            assert get_service in calls, (method, path)
            seen.add((method, path))
    assert len(seen) == _SERVICE_ROUTE_COUNT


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
