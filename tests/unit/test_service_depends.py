"""Depends на служебных маршрутах не попадает в OpenAPI и побеждает app.state."""

from __future__ import annotations

import json

from httpx import ASGITransport, AsyncClient

from finance_analysis.adapters.api.app import create_app
from finance_analysis.adapters.api.deps import get_service
from finance_analysis.domain.errors import DependencyUnavailable
from finance_analysis.settings import Settings

# Растёт вместе с переводом маршрутов. В конце это все пути, кроме служебных без сервиса.
_SERVICE_PATHS = frozenset({"/health/ready", "/v1/capabilities"})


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
        if path not in _SERVICE_PATHS or dependant is None:
            continue
        calls = [item.call for item in dependant.dependencies]
        assert get_service in calls, path
        seen.add(path)
    assert seen == _SERVICE_PATHS


async def test_ready_override_beats_state_and_metrics_keep_the_closure(
    settings, local_service, redis_runtime,
) -> None:
    app = create_app(settings, service=local_service, support=redis_runtime)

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
    assert metrics.status_code == 200, metrics.text
    assert metrics.json() == local_service.financial_catalog.as_dict()
    assert app.fastapi.dependency_overrides == {}
