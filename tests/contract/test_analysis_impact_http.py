"""HTTP-проверка одного поведения анализа. Один тест — один исход."""

from __future__ import annotations

import pytest

from finance_analysis.domain.book import Actor
from tests.books import job_id
from tests.contract.conftest import _client

pytestmark = pytest.mark.asyncio

RVI = job_id("rvi")
HEADERS = {"X-User-Id": "alex", "X-Client-Id": "desk"}


async def test_impact_returns_the_cell_and_unknown_cell_is_404(
    app, local_service, settings, task_workers
):
    await local_service.perform_load(RVI, actor=Actor(), fence=1)
    await local_service.settle()
    async with _client(app, timeout=120) as client:
        head = (await local_service.books.read_head(RVI))[0]
        periods = await local_service.books.dataset_rows(RVI, head, "dim_period")
        impact = await client.post(
            f"/v1/books/{RVI}/analyses",
            headers=HEADERS,
            json={"type": "impact", "target": "PF Model!M537", "depth": 2},
        )
        expect = 200 if len(periods) <= settings.sync_max_periods else 202
        assert impact.status_code == expect, impact.text
        if impact.status_code == 202:
            waited = await client.get(
                f"/v1/operations/{impact.json()['id']}",
                headers=HEADERS,
                params={"wait_ms": 30000},
            )
            assert waited.json()["status"] == "succeeded", waited.text
            stored = await client.get(
                f"/v1/books/{RVI}/analyses/{waited.json()['result']['analysis_id']}",
                headers=HEADERS,
            )
            view = stored.json()
        else:
            view = impact.json()
        assert view["result_data"]["impact"]["origin"] == "PF Model!M537"
        assert view["result_data"]["impact"]["external"] == []
        assert any(item["code"] == "external_not_in_trace" for item in view["warnings"])
        missing_cell = await client.post(
            f"/v1/books/{RVI}/analyses",
            headers=HEADERS,
            json={"type": "impact", "target": "NotACell!A1"},
        )
        assert missing_cell.status_code == 404, missing_cell.text
