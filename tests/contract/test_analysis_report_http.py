"""HTTP-проверка одного поведения анализа. Один тест — один исход."""

from __future__ import annotations

import pytest

from tests.books import job_id
from tests.contract.conftest import _client

pytestmark = pytest.mark.asyncio

RVI = job_id("rvi")
HEADERS = {"X-User-Id": "alex", "X-Client-Id": "desk"}


async def test_audit_report_markdown_is_stable(app, task_workers):
    async with _client(app, timeout=120) as client:
        audit = await client.post(
            f"/v1/books/{RVI}/analyses", headers=HEADERS, json={"type": "audit"}
        )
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
