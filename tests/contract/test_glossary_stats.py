"""GET /v1/glossary/stats считает открытые вопросы и отвергает кривую дату."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.metrics import GLOSSARY_REVIEW_OPEN

pytestmark = pytest.mark.asyncio
HEADERS = {"X-User-Id": "alex", "X-Client-Id": "desk"}


async def test_glossary_stats_on_signals(app, local_service):
    catalog = load_catalog()
    rows = {
        "k": {
            "binding_key": "k",
            "row_key": "k",
            "label": "Lender cash",
            "label_path_text": "Lender cash",
        }
    }
    record = {
        "seq": 1,
        "type": "concept.confirmed",
        "binding_key": "k",
        "value": "cfads",
        "actor": {"user_id": "u1"},
    }
    await local_service.learning.record_decisions(
        "job",
        [record],
        rows=rows,
        bindings={},
        events=[record],
        profile="acme",
        glossary_version="g",
        package=catalog,
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://fas"
    ) as client:
        bad = await client.get(
            "/v1/glossary/stats", headers=HEADERS, params={"from": "yesterday"}
        )
        assert bad.status_code == 400
        ok = await client.get(
            "/v1/glossary/stats", headers=HEADERS, params={"profile_id": "acme"}
        )
        assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["auto"]["rollback_rate"] is None
    assert body["review"]["open"] >= 1
    assert "unknown_by_month" in body and "lf_accuracy" in body
    assert GLOSSARY_REVIEW_OPEN._value.get() >= 1
