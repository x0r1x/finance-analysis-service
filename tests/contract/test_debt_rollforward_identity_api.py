"""Синтетическая книга: сверка долга проходит через POST /analyses type audit."""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

pytestmark = pytest.mark.asyncio

BOOK = "d3b7a11e0c4f4a9b8e2d6c0f1a3b5d79" * 2
HEADERS = {"X-User-Id": "alex", "X-Client-Id": "desk"}
AXIS = "Debt!r4"
SHEET = "Debt"


@pytest.fixture
def debt_book(builder, tmp_path):
    book = tmp_path / BOOK
    book.mkdir()
    rows = []
    for number, label, value in (
        (5, "Начало транша", "100"),
        (6, "Выборка", "50"),
        (7, "Возврат тела", "20"),
        (8, "Конец транша", "140"),
    ):
        rows.append(
            {
                "row_key": f"{SHEET}|{number}|{AXIS}",
                "sheet": SHEET,
                "row": number,
                "kind": "fact",
                "label": label,
                "parent_label": "Транш 1",
                "label_path": ["Транш 1"],
                "unit": "money",
                "scale_factor": 1,
                "hints": {"currency": "RUB", "unit": "money"},
                "series": [
                    {
                        "axis_id": AXIS,
                        "values": [value],
                        "value_statuses": ["cached"],
                    }
                ],
            }
        )
    context = {
        "schema_version": "1.15.0",
        "axes": [
            {
                "id": AXIS,
                "timeline_id": AXIS,
                "sheet": SHEET,
                "grain": "year",
                "periods": [
                    {"col": 3, "period_key": "2025", "text": "2025", "index": 0}
                ],
            }
        ],
        "blocks": [
            {
                "block_id": AXIS,
                "sheet": SHEET,
                "kind": "timeline",
                "label_col": 1,
                "rows": rows,
            }
        ],
    }
    (book / "context.json").write_text(json.dumps(context), encoding="utf-8")
    (book / "graph.json").write_text(
        '{"schema_version":"1.7.0","links":[]}', encoding="utf-8"
    )
    builder.root = tmp_path
    return BOOK


async def test_debt_rollforward_identity_runs_through_the_audit_api(
    debt_book, app, task_workers, local_service
):
    """100 + 50 − 20 против опубликованных 140: дельта −10, адреса четырёх ячеек."""

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://fas"
    ) as client:
        loaded = await client.post(f"/v1/books/{debt_book}:load", headers=HEADERS)
        assert loaded.status_code == 200, loaded.text
        head = (await local_service.books.read_head(debt_book))[0]
        rows = await local_service.books.dataset_rows(debt_book, head, "dim_row")
        by_label = {row["label"]: row for row in rows}
        concepts = {
            "Начало транша": "opening_balance",
            "Выборка": "financing_inflows",
            "Возврат тела": "principal",
            "Конец транша": "closing_balance",
        }
        decided = await client.post(
            f"/v1/books/{debt_book}/decisions",
            headers=HEADERS,
            json={
                "decisions": [
                    {
                        "kind": "concept.set",
                        "target": by_label[label]["binding_key"],
                        "value": concept,
                        "expected_seq": None,
                    }
                    for label, concept in concepts.items()
                ]
            },
        )
        assert decided.status_code == 200, decided.text
        assert [item["status"] for item in decided.json()["results"]] == [
            "accepted"
        ] * 4
        audited = await client.post(
            f"/v1/books/{debt_book}/analyses",
            headers=HEADERS,
            json={
                "type": "audit",
                "rules": [
                    "debt_rollforward_identity_break",
                    "debt_rollforward_carry_break",
                    "debt_rollforward_identity_unchecked",
                ],
            },
        )
        assert audited.status_code == 200, audited.text
    body = audited.json()
    assert set(body["versions"]["rules"]) == {
        "debt_rollforward_identity_break",
        "debt_rollforward_carry_break",
        "debt_rollforward_identity_unchecked",
    }
    [finding] = body["result_data"]["findings"]
    assert finding["code"] == "debt_rollforward_identity_break"
    assert finding["params"]["gap"] == "within_period"
    assert finding["params"]["expected"] == "130"
    assert finding["params"]["published"] == "140"
    assert finding["params"]["delta"] == "-10"
    assert finding["params"]["inputs"] == {
        "opening": "Debt!C5",
        "draw": "Debt!C6",
        "repayment": "Debt!C7",
        "closing": "Debt!C8",
    }
    assert {item["cell_id"] for item in finding["locations"]} == {
        "Debt!C5",
        "Debt!C6",
        "Debt!C7",
        "Debt!C8",
    }
    assert finding["evidence_complete"] is True
