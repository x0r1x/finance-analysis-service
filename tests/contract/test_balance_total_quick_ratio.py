"""Итоги баланса без слова «Итого» и quick_ratio на явно заданном corporate.

Три строки одной оси и одного периода. Тип модели задаётся решением,
чтобы пропуск коэффициента не смешивался с неразобранным типом.
"""

from __future__ import annotations

import json

import pytest

from tests.conftest import JOB
from tests.contract.conftest import _client

pytestmark = pytest.mark.asyncio
HEADERS = {"X-User-Id": "alex", "X-Client-Id": "desk"}
_CONCEPTS = ("current_assets_total", "inventory", "current_liabilities_total")


@pytest.fixture
def balance_book(builder, tmp_path):
    book = tmp_path / JOB
    book.mkdir()
    sheet = "Баланс"
    axis = f"{sheet}!r1"
    rows = []
    for index, (label, amount) in enumerate(
        (
            ("Оборотные активы", "60"),
            ("Запасы", "30"),
            ("Обязательства краткосрочные", "25"),
        ),
        start=2,
    ):
        rows.append(
            {
                "row_key": f"{sheet}|{index}|{axis}",
                "sheet": sheet,
                "row": index,
                "kind": "fact",
                "label": label,
                "unit": "money",
                "cells": [],
                "series": [
                    {
                        "axis_id": axis,
                        "values": [amount],
                        "value_statuses": ["cached"],
                    }
                ],
            }
        )
    context = {
        "schema_version": "1.15.0",
        "axes": [
            {
                "id": axis,
                "timeline_id": axis,
                "sheet": sheet,
                "grain": "year",
                "periods": [
                    {"col": 3, "period_key": "2017", "text": "2017", "index": 0}
                ],
            }
        ],
        "blocks": [
            {
                "block_id": axis,
                "sheet": sheet,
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
    return JOB, axis


async def test_quick_ratio_uses_numbered_balance_totals(
    balance_book, app, task_workers
):
    book, axis = balance_book
    async with _client(app) as client:
        loaded = await client.post(f"/v1/books/{book}:load", headers=HEADERS)
        assert loaded.status_code == 200, loaded.text
        mapping = await client.get(f"/v1/books/{book}/mapping", headers=HEADERS)
        assert mapping.status_code == 200, mapping.text
        primaries = {
            row.get("effective_concept")
            for row in mapping.json()["rows"]
            if row.get("is_primary")
            and row.get("status") in {"bound", "bound_with_warning"}
        }
        assert set(_CONCEPTS) <= primaries

        classified = await client.post(
            f"/v1/books/{book}/decisions",
            headers=HEADERS,
            json={
                "decisions": [
                    {
                        "kind": "model_type.set",
                        "target": "book",
                        "value": {"labels": ["corporate"], "primary": "corporate"},
                        "expected_seq": None,
                    }
                ]
            },
        )
        assert classified.status_code == 200, classified.text
        assert classified.json()["results"][0]["status"] == "accepted", classified.text

        accepted = await client.post(
            f"/v1/books/{book}/analyses",
            headers={**HEADERS, "Prefer": "respond-async"},
            json={"type": "ratios", "metrics": ["quick_ratio"]},
        )
        assert accepted.status_code == 202, accepted.text
        operation = await client.get(
            accepted.headers["Operation-Location"], params={"wait_ms": 20_000}
        )
        assert operation.status_code == 200, operation.text
        assert operation.json()["status"] == "succeeded", operation.text
        result = operation.json()["result"]
        fetched = await client.get(result["resource"], headers=HEADERS)
        assert fetched.status_code == 200, fetched.text
        body = fetched.json()

    assert body["model_type"]["primary"] == "corporate"
    assert all(note["code"] != "model_type_unresolved" for note in body["warnings"])
    use = next(
        item
        for item in body["result_data"]["metrics"]
        if item["metric"] == "quick_ratio"
    )
    assert use["applicability"] == "optional"
    assert "skipped" not in use
    ratio = next(
        row for row in body["result_data"]["ratios"] if row["metric"] == "quick_ratio"
    )
    assert (ratio["axis_id"], ratio["period_id"], ratio["status"], ratio["value"]) == (
        axis,
        "2017",
        "computed",
        "1.2",
    )
    assert ratio["cell_ids"] == ["Баланс!C2", "Баланс!C3", "Баланс!C4"]
