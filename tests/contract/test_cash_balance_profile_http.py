import json
from datetime import date
from importlib.resources import files
from types import SimpleNamespace

from httpx import ASGITransport, AsyncClient
from jsonschema import Draft202012Validator

from finance_analysis.adapters.api.app import create_app
from finance_analysis.application.service import FasService

JOB = "a" * 64


async def test_read_cash_profile_uses_published_projection_and_returns_exact_citation(
    settings, redis_runtime, monkeypatch,
):
    service = object.__new__(FasService)
    expected = {
        "dim_row": [{
            "row_key": "report-closing", "kind": "fact", "sheet": "Model",
            "unit": "money", "currency": "RUB", "scale_factor": 1000,
            "label": "Closing cash balance", "block_id": "cash-report",
        }],
        "dim_period": [{
            "axis_id": "axis", "axis_kind": "time", "grain": "quarter",
            "period_id": "2028Q3", "period_index": 3,
            "period_start": date(2028, 7, 1), "period_end": date(2028, 9, 30),
        }],
        "fact_observation": [{
            "row_key": "report-closing", "axis_id": "axis", "period_id": "2028Q3",
            "cell_id": "Model!Q45", "value_raw": "-8.125", "value_status": "cached",
        }],
    }
    schema = json.loads(
        files("finance_analysis.domain.contracts").joinpath("cash_balance_profile.json")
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

    monkeypatch.setattr(service, "_head_ready", read_head)
    monkeypatch.setattr(service, "_dataset_rows", read_dataset)
    app = create_app(settings, service=service, support=redis_runtime)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fas") as client:
        response = await client.get(
            f"/v1/books/{JOB}/cash-balance-profile",
            params={"start_period": "2028Q3", "axis_id": "axis"},
            headers={"X-User-Id": "reviewer"},
        )
        unavailable = await client.get(
            f"/v1/books/{JOB}/cash-balance-profile",
            params={"row_key": "unknown-row"}, headers={"X-User-Id": "reviewer"},
        )
    assert response.status_code == 200, response.text
    assert unavailable.status_code == 200, unavailable.text
    validator.validate(unavailable.json())
    assert unavailable.json() == {
        "build_key": "b0", "status": "insufficient_data",
        "profiles": [], "reason": "closing_cash_row_not_found",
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
    assert p["citations"] == [{
        "period_id": "2028Q3", "cell_id": "Model!Q45", "value": "-8.125",
        "value_status": "cached",
    }]
