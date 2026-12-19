"""Общие фикстуры контрактных тестов.

Клиент открывают внутри теста и передают ему конкретный app: иногда это не
фикстура, а приложение, собранное в самом тесте. Поэтому таймаут — аргумент
вызова, а не вторая фикстура. Без аргумента остаётся пятисекундный таймаут httpx.
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from finance_analysis.adapters.api.app import create_app
from finance_analysis.adapters.storage.parquet_io import PyarrowParquet
from finance_analysis.adapters.storage.store import open_storage
from finance_analysis.adapters.vector.numpy_index import NumpyIndex
from finance_analysis.adapters.wren.query import WrenQuery
from finance_analysis.application.ports import Models
from finance_analysis.application.service import FasService


@pytest.fixture
def app(settings, local_service, redis_runtime):
    return create_app(settings, service=local_service, support=redis_runtime)


def _client(app, *, timeout: float | None = None) -> AsyncClient:
    if timeout is None:
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://fas")
    return AsyncClient(
        transport=ASGITransport(app=app), base_url="http://fas", timeout=timeout
    )


async def _service(settings, redis_runtime, builder, models: Models) -> FasService:
    store = await open_storage(settings)
    return FasService(
        settings,
        store,
        PyarrowParquet(),
        builder,
        WrenQuery(settings),
        redis_runtime,
        models=models,
        vector_index=NumpyIndex(),
    )
