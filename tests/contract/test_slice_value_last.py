"""Срез по оси книги через настоящий Wren и локальный Parquet."""

import json
from decimal import Decimal

import pytest

from tests.conftest import JOB
from tests.contract.conftest import _client

_AXIS = "План!r1"


def _book(builder, tmp_path):
    book = tmp_path / JOB
    book.mkdir()
    periods = [
        {"col": i + 3, "period_key": y, "text": y, "index": i}
        for i, y in enumerate(["2024", "2025", "2026"])
    ]
    rows = []
    for row, (label, end, status) in enumerate(
        [
            ("Остаток долга", "80", "cached"),
            ("Closing balance", None, "empty"),
            ("Погашено", "0", "zero_explicit"),
            ("Cash flow", "-10", "cached"),
            ("Остаток на конец периода", "0", "empty"),
            ("Undrawn balance", "0", "not_applicable"),
            ("Выплачено за год", None, "zero_explicit"),
            ("Прочие платежи", "0", "error"),
            ("Interest expense", "77", "missing"),
        ],
        2,
    ):
        rows.append(
            {
                "sheet": "План",
                "row": row,
                "row_key": f"План|{row}|{_AXIS}",
                "kind": "fact",
                "label": label,
                "unit": "money",
                "cells": [],
                "series": [
                    {
                        "axis_id": _AXIS,
                        "values": ["110", "100", end],
                        "value_statuses": ["cached", "cached", status],
                    }
                ],
            }
        )
    context = {
        "schema_version": "1.15.0",
        "axes": [
            {
                "id": _AXIS,
                "timeline_id": _AXIS,
                "sheet": "План",
                "grain": "year",
                "periods": periods,
            }
        ],
        "blocks": [
            {
                "block_id": _AXIS,
                "sheet": "План",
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


@pytest.mark.asyncio
async def test_last_is_the_final_selected_slot_including_empty_and_zero(
    app, builder, tmp_path, settings
):
    _book(builder, tmp_path)
    # The first call also builds the Parquet snapshot and starts Wren.
    settings.sync_deadline_ms = 120_000
    headers = {"X-User-Id": "alex", "X-Client-Id": "desk"}
    async with _client(app) as http:

        async def sliced(**kwargs):
            result = await http.post(
                f"/v1/books/{JOB}/slice",
                headers=headers,
                json={
                    "measures": ["value_last", "cells"],
                    "dimensions": ["row_key"],
                    **kwargs,
                },
            )
            assert result.status_code == 200, result.text
            table = result.json()["result_data"]["tables"][0]
            return {
                key: (None if value is None else Decimal(str(value)), int(count))
                for key, value, count in table["rows"]
            }

        assert await sliced() == {
            f"План|2|{_AXIS}": (80, 3),
            f"План|3|{_AXIS}": (None, 3),
            f"План|4|{_AXIS}": (0, 3),
            f"План|5|{_AXIS}": (-10, 3),
            f"План|6|{_AXIS}": (None, 3),
            f"План|7|{_AXIS}": (None, 3),
            f"План|8|{_AXIS}": (0, 3),
            f"План|9|{_AXIS}": (None, 3),
            f"План|10|{_AXIS}": (None, 3),
        }
        earlier = await sliced(
            filters=[
                {"dimension": "period_id", "operator": "in", "value": ["2024", "2025"]}
            ]
        )
        assert len(earlier) == 9
        assert set(earlier.values()) == {(100, 2)}
        assert await sliced(dimensions=["sheet"]) == {"План": (None, 27)}
