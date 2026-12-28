"""Один ключ не должен переносить ответ между книгами одного аналитика."""

import pytest

from finance_analysis.application.acceptance import Accepted
from tests.books import job_id
from tests.contract.conftest import _client

pytestmark = pytest.mark.asyncio

_HEADERS = {"X-User-Id": "alex", "X-Client-Id": "desk", "Idempotency-Key": "same"}
_A = job_id("packt")
_B = job_id("rvi")


@pytest.mark.parametrize(
    "path", [":load", "/analyses", "/decisions", "/series", "/expression"]
)
async def test_key_is_bound_to_book_for_sync_and_accepted_requests(
    app, local_service, monkeypatch, path
):
    calls = []

    async def respond(book, *args, **kwargs):
        calls.append(book)
        if path not in {":load", "/decisions"}:
            return {"job_id": book, "citations": [{"cell_id": f"{book}!B2"}]}
        return Accepted({"id": book[:16], "job_id": book})

    if path == ":load":
        monkeypatch.setattr(local_service, "ensure", respond)
    elif path == "/analyses":
        monkeypatch.setattr(local_service.analyses, "run", respond)
    elif path in {"/series", "/expression"}:
        monkeypatch.setattr(local_service.queries, path[1:], respond)
    else:
        monkeypatch.setattr(local_service, "submit_decisions", respond)

    async with _client(app) as http:

        async def submit(book, headers=_HEADERS):
            return await http.post(f"/v1/books/{book}{path}", headers=headers, json={})

        first = await submit(_A)
        expected = 202 if path in {":load", "/decisions"} else 200
        assert first.status_code == expected, first.text
        assert (await submit(_A)).json() == first.json()
        other = await submit(_B)
        assert other.status_code == 422, other.text
        assert other.json()["code"] == "idempotency_key_reused"
        assert _A not in other.text
        replay = await submit(_A)
        assert replay.status_code == first.status_code
        assert replay.json() == first.json()
        fresh = await submit(_B, {**_HEADERS, "Idempotency-Key": "fresh"})
        assert fresh.status_code == first.status_code
        assert fresh.json()["job_id"] == _B
        assert calls == [_A, _B]
