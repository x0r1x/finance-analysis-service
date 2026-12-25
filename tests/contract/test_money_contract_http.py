"""Синтетическая публикация FCB → проекция → Wren и денежные расчёты FAS."""

import json

import pyarrow.parquet as pq
import pytest

from finance_analysis.adapters.wren.query import WrenQuery
from finance_analysis.domain.book import Actor
from tests.contract.conftest import _client

pytestmark = pytest.mark.asyncio
JOB = "6d" * 32
ALT = "9b" * 32
HEADERS = {"X-User-Id": "alex", "X-Client-Id": "desk"}
SHEET = "ОДДС"
AXIS = f"{SHEET}!r1"


@pytest.fixture
def settings(settings):
    return settings.model_copy(update={"sync_deadline_ms": 60_000})


def _key(i):
    return f"{SHEET}|{i}|{AXIS}"


def _row(
    i,
    label,
    value,
    currency="RUB",
    *,
    factor=1,
    normalized=None,
    unit="money",
    status="cached",
):
    return {
        "row_key": _key(i),
        "sheet": SHEET,
        "row": i,
        "kind": "fact",
        "label": label,
        "unit": unit,
        "scale_factor": factor,
        "hints": {
            "unit": unit,
            "currency": currency,
            "scale": "тыс." if factor == 1000 else None,
        },
        "series": [
            {
                "axis_id": AXIS,
                "values": [value],
                "normalized_values": [normalized],
                "value_statuses": [status],
            }
        ],
    }


def _book(builder, tmp_path, job, rows):
    root = tmp_path / job
    root.mkdir(parents=True)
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
    (root / "context.json").write_text(json.dumps(context), encoding="utf-8")
    (root / "graph.json").write_text(
        '{"schema_version":"1.7.0","links":[]}', encoding="utf-8"
    )
    builder.root = tmp_path


async def _post(client, job, route, body=None):
    res = await client.post(f"/v1/books/{job}{route}", headers=HEADERS, json=body)
    assert res.status_code == 200, res.text
    return res.json()


async def _expression(client, a, b, text="a+b"):
    body = await _post(
        client,
        JOB,
        "/expression",
        {
            "expression": text,
            "bindings": {
                name: {"row_key": _key(i), "period_id": "2025"}
                for name, i in (("a", a), ("b", b))
            },
        },
    )
    assert {r["cell_id"] for r in body["citations"]} == {
        f"{SHEET}!C{a}",
        f"{SHEET}!C{b}",
    }
    return body["result_data"]["expression"]


async def test_expression_currency_provenance_and_scales(app, builder, tmp_path):
    _book(
        builder,
        tmp_path,
        JOB,
        [
            _row(2, "Оплата, руб.", "200"),
            _row(3, "Revenue, USD", "30", "USD"),
            _row(4, "Поступления", "30"),
            _row(5, "Оплата в тыс. руб.", "7", factor=1000),
            _row(6, "Выплаты в тыс. руб.", "7", factor=1000, normalized="7000"),
            _row(7, "Ноль", "0", status="zero_explicit"),
            _row(8, "Нет данных", "#N/A"),
            _row(9, "Валюта неизвестна", "7", None),
            _row(10, "Число договоров", "2", None, unit="count"),
            _row(11, "Count", "3", None, unit="count"),
            _row(12, "Неподтверждённая шкала", "7", factor=None),
            _row(13, "Противоречие", "7", factor=1000, normalized="70"),
            _row(14, "Прочерк", None, status="not_applicable"),
        ],
    )
    async with _client(app) as client:
        await _post(client, JOB, ":load")
        for text in ("a+b", "b-a", "(b-a)/a", "a/b"):
            mixed = await _expression(client, 2, 3, text)
            assert mixed["result"] is None
            assert (mixed["status"], mixed["reason"]) == (
                "unit_mismatch",
                "currency_conflict",
            )
            assert set(mixed["currencies"]) == {"RUB", "USD"}
        for i, reason in [
            (9, "currency_unconfirmed"),
            (10, "unit_mismatch"),
            (12, "scale_unconfirmed"),
            (13, "scale_conflict"),
        ]:
            rejected = await _expression(client, i, 4)
            assert rejected["result"] is None
            assert rejected["reason"] == reason
        for i in (5, 6):
            scaled = await _expression(client, i, 4)
            assert (scaled["result"], scaled["currency"], scaled["scale_factor"]) == (
                "7030",
                "RUB",
                1,
            )
            assert scaled["inputs"][0]["normalized_value_supplied"] is (i == 6)
        common = await _expression(client, 5, 6)
        assert (common["result"], common["scale_factor"]) == ("14", 1000)
        ratio = await _expression(client, 6, 5, "a/b")
        assert ratio["result"] == "1" and ratio["currency"] is None
        assert (await _expression(client, 7, 4))["result"] == "30"
        assert (await _expression(client, 10, 11))["result"] == "5"
        for empty in (8, 14):
            for other in (4, 5):
                absent = await _expression(client, empty, other)
                assert (absent["result"], absent["status"]) == (None, "empty_input")


async def test_older_parquet_without_provenance_column(
    app, builder, tmp_path, local_service, settings
):
    _book(
        builder,
        tmp_path,
        JOB,
        [_row(2, "Число", "7", factor=1000), _row(3, "Платёж", "30", None)],
    )
    async with _client(app) as client:
        await _post(client, JOB, ":load")
        assert (await _expression(client, 2, 3))["result"] == "7030"
        head = (await local_service.books.read_head(JOB))[0]
        pin = await local_service.books.pin(JOB, head)
        facts = pq.read_table(pin["paths"]["fact_observation"])
        legacy = tmp_path / JOB / "legacy.parquet"
        pq.write_table(facts.drop(["normalized_value_supplied"]), legacy)
        pin["paths"]["fact_observation"] = str(legacy)
        table = await WrenQuery(settings).sql(
            JOB, "SELECT normalized_value_supplied, currency FROM series", pin=pin
        )
        assert (
            table.to_pylist()
            == [{"normalized_value_supplied": None, "currency": "RUB"}] * 2
        )


async def _bind(client, job, concepts):
    response = await client.get(f"/v1/books/{job}/mapping", headers=HEADERS)
    keys = {row["row_key"]: row["binding_key"] for row in response.json()["rows"]}
    decided = await _post(
        client,
        job,
        "/decisions",
        {
            "decisions": [
                {
                    "kind": "concept.set",
                    "target": keys[_key(i)],
                    "value": name,
                    "expected_seq": None,
                }
                for i, name in enumerate(concepts, 2)
            ]
        },
    )
    assert all(item["status"] == "accepted" for item in decided["results"])


async def test_http_compare_and_ncf_use_projected_row_currency(
    app, builder, tmp_path, local_service
):
    _book(
        builder,
        tmp_path,
        JOB,
        [
            _row(2, "Выручка", "300"),
            _row(3, "Операц. поток", "110"),
            _row(4, "Инвестиционные платежи", "-20", "USD"),
            _row(5, "Финансовый поток", "5"),
        ],
    )
    _book(builder, tmp_path, ALT, [_row(2, "Revenue", "350", "USD")])
    async with _client(app) as client:
        for job in (JOB, ALT):
            await _post(client, job, ":load")
        await _bind(
            client,
            JOB,
            [
                "revenue",
                "operating_cash_flow",
                "investing_cash_flow",
                "financing_cash_flow",
            ],
        )
        await _bind(client, ALT, ["revenue"])
        compared = await _post(
            client, JOB, ":compare", {"metrics": [], "other": {"job_id": ALT}}
        )
        row = next(r for r in compared["concepts"] if r["concept"] == "revenue")
        assert row["delta_pct"] is row["delta_abs"] is None
        assert row["reason"] == "currency_conflict"
        analyses = local_service.analyses
        target = await analyses.target(JOB, Actor(), None, wait_sec=60)
        for metrics in (["ncf"], ["ncf", "dscr"]):
            analysis = await analyses.compute_metrics(JOB, target, metrics)
            ncf = next(r for r in analysis["rows"] if r["metric"] == "ncf")
            assert ncf["value"] is None
            assert ncf["reason"] == "currency_conflict"
