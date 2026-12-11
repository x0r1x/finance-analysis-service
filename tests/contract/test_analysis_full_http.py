"""HTTP-проверка одного поведения анализа. Один тест — один исход."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from finance_analysis.adapters.api.app import create_app
from tests.books import job_id

pytestmark = pytest.mark.asyncio

RVI = job_id("rvi")
HEADERS = {"X-User-Id": "alex", "X-Client-Id": "desk"}


@pytest.fixture
def app(settings, local_service, redis_runtime):
    return create_app(settings, service=local_service, support=redis_runtime)


def _client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://fas", timeout=120)


async def test_full_analysis_operation_succeeds(app, task_workers):
    async with _client(app) as client:
        full = await client.post(f"/v1/books/{RVI}/analyses", headers=HEADERS, json={"type": "full", "metrics": ["dscr"]})
        assert full.status_code == 202, full.text
        op_id = full.json()["id"]
        done = await client.get(f"/v1/operations/{op_id}", headers=HEADERS, params={"wait_ms": 30000})
        assert done.json()["status"] == "succeeded", done.text
        assert done.json()["result"]["analysis_id"]
        assert done.json()["result"]["resource"].endswith(done.json()["result"]["analysis_id"])
        stored_full = await client.get(
            f"/v1/books/{RVI}/analyses/{done.json()['result']['analysis_id']}",
            headers=HEADERS,
        )
        assert stored_full.status_code == 200, stored_full.text
        assert stored_full.json()["versions"]["rules"]["hardcoded_formula"] == "1"
