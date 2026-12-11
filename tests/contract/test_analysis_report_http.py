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


async def test_audit_report_markdown_is_stable(app, task_workers):
    async with _client(app) as client:
        audit = await client.post(f"/v1/books/{RVI}/analyses", headers=HEADERS, json={"type": "audit"})
        assert audit.status_code == 200, audit.text
        analysis_id = audit.json()["analysis_id"]
        assert isinstance(audit.json()["summary"]["text"], str)
        report = await client.get(
            f"/v1/books/{RVI}/analyses/{analysis_id}/report",
            headers={**HEADERS, "Accept": "text/markdown"},
            params={"format": "md"},
        )
        again = await client.get(
            f"/v1/books/{RVI}/analyses/{analysis_id}/report",
            headers=HEADERS,
            params={"format": "md"},
        )
        assert report.status_code == 200, report.text
        assert report.content == again.content
        assert analysis_id in report.text
        assert "builder_ref" in report.text
        assert audit.json()["versions"]["fas"] in report.text
