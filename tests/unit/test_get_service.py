"""get_service читает app.state и ничего больше не делает."""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from finance_analysis.adapters.api.deps import get_service
from finance_analysis.domain.kernel import DependencyUnavailable


def _request(service: object) -> SimpleNamespace:
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(service=service)))


def test_get_service_is_async() -> None:
    assert inspect.iscoroutinefunction(get_service)


async def test_get_service_returns_app_state_service() -> None:
    sentinel = object()
    assert await get_service(_request(sentinel)) is sentinel


async def test_get_service_missing_service_is_unavailable() -> None:
    with pytest.raises(DependencyUnavailable, match="сервис не собран"):
        await get_service(_request(None))
