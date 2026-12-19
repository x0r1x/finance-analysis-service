"""Depends на служебных маршрутах не попадает в OpenAPI и побеждает app.state."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager

from httpx import ASGITransport, AsyncClient

from finance_analysis.adapters.api.app import create_app
from finance_analysis.adapters.api.deps import get_service
from finance_analysis.domain.kernel import DependencyUnavailable
from finance_analysis.settings import Settings

# Служебные маршруты без сервиса: живость, метрики процесса и страницы документации.
_WITHOUT_SERVICE = frozenset(
    {
        "/openapi.json",
        "/docs",
        "/docs/oauth2-redirect",
        "/redoc",
        "/health/live",
        "/metrics",
    }
)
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
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://fas"
        ) as client:
            ready = await client.get("/health/ready")
            metrics = await client.get("/v1/metrics")
    finally:
        app.fastapi.dependency_overrides.clear()
    assert ready.status_code == 503, ready.text
    assert ready.json()["detail"] == "override"
    assert metrics.status_code == 503, metrics.text
    assert metrics.json()["detail"] == "override"
    assert app.fastapi.dependency_overrides == {}


class _UnusedState:
    def __getattr__(self, name):
        raise AssertionError(name)


class _Support:
    async def rate_limit(self, _who):
        return None

    @asynccontextmanager
    async def user_inflight(self, _who):
        yield

    async def singleflight(self, _key, factory):
        return await factory()


class _Queries:
    def __init__(self, calls: list) -> None:
        self.calls = calls

    async def series(self, checked, body, who, *, wait_sec):
        del who, wait_sec
        self.calls.append(("calc", checked, body))
        return {"via": "calc"}


class _Stub:
    def __init__(self) -> None:
        self.calls: list = []
        self.queries = _Queries(self.calls)
        self.glossary = object()

    async def resolve_concept(self, body):
        self.calls.append(("write", body))
        return {"via": "write"}


async def test_calc_and_write_use_the_override() -> None:
    stub = _Stub()
    built = create_app(
        Settings(_env_file=None), service=_UnusedState(), support=_Support()
    )
    app = built.fastapi
    app.dependency_overrides[get_service] = lambda: stub
    job = "a" * 64
    try:
        async with AsyncClient(
            transport=ASGITransport(app=built), base_url="http://fas"
        ) as client:
            series = await client.post(f"/v1/books/{job}/series", json={})
            resolve = await client.post("/v1/glossary:resolve", json={"q": "cash"})
    finally:
        app.dependency_overrides.clear()
    assert series.status_code == 200, series.text
    assert series.json() == {"via": "calc"}
    assert resolve.status_code == 200, resolve.text
    assert resolve.json() == {"via": "write"}
    assert ("calc", job, {}) in stub.calls
    assert ("write", {"q": "cash"}) in stub.calls
    assert app.dependency_overrides == {}
