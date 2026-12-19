import json
from datetime import date
from importlib.resources import files
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from jsonschema import Draft202012Validator

from finance_analysis.adapters.api.app import create_app
from finance_analysis.application.service import FasService

JOB = "a" * 64


async def test_read_cash_profile_uses_published_projection_and_returns_exact_citation(
    settings,
    redis_runtime,
):
    service = object.__new__(FasService)
    expected = {
        "dim_row": [
            {
                "row_key": "report-closing",
                "kind": "fact",
                "sheet": "Model",
                "unit": "money",
                "currency": "RUB",
                "scale_factor": 1000,
                "label": "Closing cash balance",
                "block_id": "cash-report",
            }
        ],
        "dim_period": [
            {
                "axis_id": "axis",
                "axis_kind": "time",
                "grain": "quarter",
                "period_id": "2028Q3",
                "period_index": 3,
                "period_start": date(2028, 7, 1),
                "period_end": date(2028, 9, 30),
            }
        ],
        "fact_observation": [
            {
                "row_key": "report-closing",
                "axis_id": "axis",
                "period_id": "2028Q3",
                "cell_id": "Model!Q45",
                "value_raw": "-8.125",
                "value_status": "cached",
            }
        ],
    }
    schema = json.loads(
        files("finance_analysis.domain.catalog.contracts")
        .joinpath("cash_balance_profile.json")
        .read_text(encoding="utf-8")
    )
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    selected = SimpleNamespace(build_key="b0")
    calls = []

    async def read_head(job_id, actor, wait_sec):
        assert job_id == JOB and actor.user_id == "reviewer"
        assert wait_sec > 0
        return selected

    async def read_dataset(job_id, head, dataset):
        assert job_id == JOB and head is selected
        calls.append(dataset)
        return expected[dataset]

    service.books = SimpleNamespace(head_ready=read_head, dataset_rows=read_dataset)
    app = create_app(settings, service=service, support=redis_runtime)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://fas"
    ) as client:
        response = await client.get(
            f"/v1/books/{JOB}/cash-balance-profile",
            params={"start_period": "2028Q3", "axis_id": "axis"},
            headers={"X-User-Id": "reviewer"},
        )
        unavailable = await client.get(
            f"/v1/books/{JOB}/cash-balance-profile",
            params={"row_key": "unknown-row"},
            headers={"X-User-Id": "reviewer"},
        )
    assert response.status_code == 200, response.text
    assert unavailable.status_code == 200, unavailable.text
    validator.validate(unavailable.json())
    assert unavailable.json() == {
        "build_key": "b0",
        "status": "insufficient_data",
        "profiles": [],
        "reason": "closing_cash_row_not_found",
    }
    assert calls == ["dim_row", "dim_period", "fact_observation"] * 2
    result = response.json()
    validator.validate(result)
    assert not validator.is_valid({**result, "profiles": [{"role": "reported"}]})
    assert not validator.is_valid({**result, "unexpected": True})
    assert result["build_key"] == "b0"
    assert result["status"] == "computed"
    assert result["currency"] == "RUB"
    assert result["scale_factor"] == "1000"
    [p] = result["profiles"]
    assert p["role"] == "reported"
    assert p["minimum"] == "-8.125"
    assert p["shortfall_depth"] == "8.125"
    assert p["citations"] == [
        {
            "period_id": "2028Q3",
            "cell_id": "Model!Q45",
            "value": "-8.125",
            "value_status": "cached",
        }
    ]


@pytest.mark.parametrize("reverse", [False, True])
async def test_cash_profile_filters_calendar_before_axis_selection(
    settings,
    redis_runtime,
    reverse,
):
    def period(axis, quarter, start, end):
        return {
            "axis_id": axis,
            "axis_kind": "time",
            "grain": "quarter",
            "period_id": f"2028Q{quarter}",
            "period_index": quarter,
            "period_start": start,
            "period_end": end,
        }

    def row(key, label):
        return {
            "row_key": key,
            "kind": "fact",
            "sheet": "Бюджет",
            "unit": "money",
            "currency": "RUB",
            "scale_factor": 1000,
            "label": label,
            "block_id": "cash-report",
        }

    def fact(row_key, axis, quarter, addr, raw):
        return {
            "row_key": row_key,
            "axis_id": axis,
            "period_id": f"2028Q{quarter}",
            "cell_id": f"Бюджет!{addr}",
            "value_raw": raw,
            "value_status": "cached",
        }

    good = [
        period("good", 1, date(2028, 1, 1), date(2028, 3, 31)),
        period("good", 2, date(2028, 4, 1), date(2028, 6, 30)),
        period("good", 3, date(2028, 7, 1), date(2028, 9, 30)),
    ]
    broken = [{**p, "axis_id": "gap"} for p in (good[0], good[2])]
    dim_rows = [row("before", "Остаток денежных средств на конец периода")]
    facts = [
        fact("before", "good", 1, "F31", "10"),
        fact("before", "good", 2, "G31", "-4"),
        fact("before", "good", 3, "H31", "3"),
        fact("before", "gap", 1, "Q31", "-99"),
        fact("before", "gap", 3, "S31", "-100"),
    ]
    expected = {
        "dim_row": dim_rows,
        "dim_period": broken + good if reverse else good + broken,
        "fact_observation": facts[::-1] if reverse else facts,
        "fact_link": [],
    }
    service = object.__new__(FasService)
    head = SimpleNamespace(build_key="b0")

    async def read_head(job_id, actor, wait_sec):
        return head

    async def read_dataset(job_id, selected_head, dataset):
        return expected.get(dataset, [])

    service.books = SimpleNamespace(head_ready=read_head, dataset_rows=read_dataset)
    app = create_app(settings, service=service, support=redis_runtime)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://fas"
    ) as client:

        async def get(params=None):
            response = await client.get(
                f"/v1/books/{JOB}/cash-balance-profile",
                params=params,
                headers={"X-User-Id": "reviewer"},
            )
            assert response.status_code == 200, response.text
            return response.json()

        result = await get()
        assert (result["status"], result.get("axis_id")) == ("computed", "good")
        [profile] = result["profiles"]
        assert profile["minimum"] == "-4"
        assert profile["citations"] == [
            {
                "period_id": "2028Q2",
                "cell_id": "Бюджет!G31",
                "value": "-4",
                "value_status": "cached",
            }
        ]
        assert (await get({"axis_id": "gap"}))["reason"] == "incomparable_window"
        assert (await get({"row_key": "before", "axis_id": "gap"}))[
            "reason"
        ] == "incomparable_window"
        assert await get({"row_key": "before"}) == result

        expected["fact_observation"] = [
            f for f in expected["fact_observation"] if f["cell_id"] != "Бюджет!G31"
        ]
        result = await get()
        assert (result["status"], result.get("axis_id")) == ("partial", "good")
        [profile] = result["profiles"]
        assert profile["minimum"] == "3"
        assert profile["missing_periods"] == [
            {"period_id": "2028Q2", "reason": "value_unavailable"}
        ]

        dim_rows.append(row("after", "Closing cash balance"))
        expected["fact_observation"].extend(
            [
                fact("after", "good", 1, "F42", "20"),
                fact("after", "good", 2, "G42", "5"),
                fact("after", "good", 3, "H42", "8"),
                fact("after", "gap", 1, "Q42", "-150"),
                fact("after", "gap", 3, "S42", "-200"),
            ]
        )
        pair = {"before_row_key": "before", "after_row_key": "after"}
        result = await get(pair)
        assert (result["status"], result.get("axis_id")) == ("partial", "good")
        before, after = result["profiles"]
        assert before["role"] == "before_adjustment_financing"
        assert (before["minimum"], before["citations"][0]["cell_id"]) == (
            "3",
            "Бюджет!H31",
        )
        assert after["role"] == "after_adjustment_financing"
        assert (after["minimum"], after["citations"][0]["cell_id"]) == (
            "5",
            "Бюджет!G42",
        )
        assert (await get({**pair, "axis_id": "gap"}))[
            "reason"
        ] == "incomparable_window"

        expected["dim_period"] = [{**p, "axis_id": "gap"} for p in good] + good
        result = await get()
        assert result["status"] == "selection_required"
        assert {c["axis_id"] for c in result["candidates"]} == {"good", "gap"}
        assert (await get(pair))["reason"] == "ambiguous_axis"
