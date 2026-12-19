"""Фаза 1: `…/analyses` (audit), история, `…/findings`, `results/` (§3.2, §6.1, §12)."""

from __future__ import annotations

import json
import re
import shutil
from datetime import UTC, datetime, timedelta

import pyarrow.parquet as pq
import pytest

import finance_analysis.domain.book.keys as book_keys
from finance_analysis.adapters.api.app import create_app
from finance_analysis.adapters.builder.fixture import FixtureBuilder
from finance_analysis.adapters.storage.parquet_io import PyarrowParquet, load_schema
from finance_analysis.adapters.storage.store import open_storage
from finance_analysis.adapters.wren.query import WrenQuery
from finance_analysis.application import keys
from finance_analysis.application.analyses import RATIO_METRICS
from finance_analysis.application.model_types import load_metric_inputs
from finance_analysis.application.service import FasService
from finance_analysis.application.service.loads import ingestion as ingestion_module
from finance_analysis.domain.book import Actor
from tests.books import BUILDER_ROOT, job_id
from tests.conftest import JOB
from tests.contract.conftest import _client

pytestmark = pytest.mark.asyncio

RVI = job_id("rvi")
HEADERS = {"X-User-Id": "alex", "X-Client-Id": "desk"}


@pytest.fixture
def total_debt_book(builder, tmp_path):
    book = tmp_path / JOB
    book.mkdir()
    sheet = "Баланс"
    axis = f"{sheet}!r1"
    axes = [
        {
            "id": axis,
            "timeline_id": axis,
            "sheet": sheet,
            "grain": "year",
            "periods": [
                {"col": 3, "period_key": "2025", "text": "2025", "index": 0},
                {"col": 4, "period_key": "2026", "text": "2026", "index": 1},
            ],
        }
    ]
    rows = []
    for index, (label, code, first, second, section) in enumerate(
        [
            ("Заемные средства", "1410", "10", "10", "Долгосрочные обязательства"),
            ("Заемные средства", "1510", "5", "5", "Краткосрочные обязательства"),
            ("в том числе обязательства по аренде", None, "7", None, None),
            ("Операционный денежный поток", None, "40", None, None),
            ("Капитальные затраты", None, "-10", None, None),
            ("Проценты", None, "-3", None, "Финансовая деятельность"),
        ],
        start=2,
    ):
        rows.append(
            {
                "row_key": f"{sheet}|{index}|{axis}",
                "sheet": sheet,
                "row": index,
                "kind": "fact",
                "label": label,
                "parent_label": section,
                "label_path": [section] if section else [],
                "unit": "money",
                "cells": [{"col": 2, "cached_value": code}] if code else [],
                "series": [
                    {
                        "axis_id": axis,
                        "values": [first, second],
                        "value_statuses": [
                            "cached",
                            "cached" if second is not None else "empty",
                        ],
                    }
                ],
            }
        )
    context = {
        "schema_version": "1.15.0",
        "axes": axes,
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


@pytest.mark.parametrize("analysis_type", ["ratios", "full"])
async def test_published_debt_and_fcff_keep_their_own_citations(
    total_debt_book, app, task_workers, analysis_type
):
    book, axis = total_debt_book
    async with _client(app) as client:
        loaded = await client.post(f"/v1/books/{book}:load", headers=HEADERS)
        assert loaded.status_code == 200, loaded.text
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

        async def run(*metrics):
            accepted = await client.post(
                f"/v1/books/{book}/analyses",
                headers={**HEADERS, "Prefer": "respond-async"},
                json={"type": analysis_type, "metrics": list(metrics)},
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
            assert body["analysis_id"] == result["analysis_id"]
            assert body["status"] == "succeeded"
            assert body["model_type"]["primary"] == "corporate"
            return body

        combined = await run("total_debt", "fcff")
        separate = {metric: await run(metric) for metric in ("total_debt", "fcff")}

    ratios = combined["result_data"]["ratios"]
    by_key = {(row["metric"], row["axis_id"], row["period_id"]): row for row in ratios}
    assert len(by_key) == len(ratios)
    debt = by_key["total_debt", axis, "2025"]
    fcff = by_key["fcff", axis, "2025"]
    assert (debt["status"], debt["value"], debt["value_f"]) == ("computed", "22", 22.0)
    assert (fcff["status"], fcff["value"], fcff["value_f"]) == (
        "computed",
        "30",
        30.0,
    ), fcff
    assert [part["role"] for part in debt["components"]] == [
        "borrowings_lt",
        "borrowings_st",
        "lease_liability",
    ]
    assert debt["cell_ids"] == ["Баланс!C2", "Баланс!C3", "Баланс!C4"]
    assert fcff["cell_ids"] == ["Баланс!C5", "Баланс!C6"]
    assert any(
        note["code"] == "fcff_interest_excluded" for note in combined["warnings"]
    )
    refused = by_key["total_debt", axis, "2026"]
    assert (refused["status"], refused["reason"]) == (
        "not_computed",
        "missing_component",
    )
    assert refused["missing_inputs"] == ["lease_liability"]
    assert refused["value"] is None and refused["value_f"] is None
    assert refused["cell_ids"] == []
    assert [part["role"] for part in refused["components"]] == [
        "borrowings_lt",
        "borrowings_st",
    ]

    citations = combined["citations"]
    ids = [item["cell_id"] for item in citations]
    assert ids == sorted(debt["cell_ids"] + fcff["cell_ids"])
    assert {
        (item["axis_id"], item["period_id"], item["value_status"]) for item in citations
    } == {
        (axis, "2025", "cached"),
    }
    for metric, body in separate.items():
        rows = [row for row in ratios if row["metric"] == metric]
        assert rows == body["result_data"]["ratios"]
        cells = {cell for row in rows for cell in row["cell_ids"]}
        assert [item for item in citations if item["cell_id"] in cells] == body[
            "citations"
        ]


def _ifrs_lease_book(root, job, parent, total, *, extra=(), reverse=False):
    label = "IFRS 16 lease liability"
    portion = "Of which: Current portion of long-term lease debt"
    lines = [
        ("Заемные средства", "1410", "10", "Долгосрочные обязательства"),
        ("Заемные средства", "1510", "5", "Краткосрочные обязательства"),
        (label, None, total, parent),
        *((label, None, value, heading) for heading, value in extra),
        (label, None, "40", portion),
    ]
    return _balance_debt_book(root, job, lines, reverse=reverse)


def _balance_debt_book(root, job, lines, *, reverse=False):
    book = root / job
    book.mkdir()
    sheet = "Баланс"
    axis = f"{sheet}!r1"
    rows = []
    ordered = list(reversed(lines)) if reverse else lines
    for index, (row_label, code, value, heading) in enumerate(ordered, start=2):
        rows.append(
            {
                "row_key": f"{sheet}|{index}|{axis}",
                "sheet": sheet,
                "row": index,
                "kind": "fact",
                "label": row_label,
                "parent_label": heading,
                "label_path": [heading],
                "unit": "money",
                "cells": [{"col": 2, "cached_value": code}] if code else [],
                "series": [
                    {"axis_id": axis, "values": [value], "value_statuses": ["cached"]}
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
                    {"col": 3, "period_key": "2015", "text": "2015", "index": 0}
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
    return axis


@pytest.fixture
def duplicate_ifrs_lease_books(builder, tmp_path):
    including = "a" * 64
    excluding = "b" * 64
    _ifrs_lease_book(
        tmp_path,
        including,
        "Total lease debt (including current portion of long-term lease debt)",
        "100",
    )
    _ifrs_lease_book(
        tmp_path,
        excluding,
        "Total lease debt excluding current portion of long-term lease debt",
        "60",
    )
    builder.root = tmp_path
    return including, excluding


async def _one_total_debt(client, book):
    loaded = await client.post(f"/v1/books/{book}:load", headers=HEADERS)
    assert loaded.status_code == 200, loaded.text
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
    accepted = await client.post(
        f"/v1/books/{book}/analyses",
        headers={**HEADERS, "Prefer": "respond-async"},
        json={"type": "ratios", "metrics": ["total_debt"]},
    )
    assert accepted.status_code == 202, accepted.text
    operation = await client.get(
        accepted.headers["Operation-Location"], params={"wait_ms": 20_000}
    )
    assert operation.status_code == 200, operation.text
    assert operation.json()["status"] == "succeeded", operation.text
    fetched = await client.get(operation.json()["result"]["resource"], headers=HEADERS)
    assert fetched.status_code == 200, fetched.text
    rows = [
        row
        for row in fetched.json()["result_data"]["ratios"]
        if row["period_id"] == "2015" and row["axis_id"] == "Баланс!r1"
    ]
    assert len(rows) == 1
    return rows[0]


async def test_duplicate_ifrs_lease_rows_keep_one_total_or_the_excluded_split(
    duplicate_ifrs_lease_books,
    app,
    task_workers,
):
    including, excluding = duplicate_ifrs_lease_books

    async with _client(app) as client:
        included = await _one_total_debt(client, including)
        excluded = await _one_total_debt(client, excluding)

    assert (included["status"], included["value"]) == ("computed", "115")
    assert set(included["cell_ids"]) == {"Баланс!C2", "Баланс!C3", "Баланс!C4"}
    assert (excluded["status"], excluded["value"]) == ("computed", "115")
    assert set(excluded["cell_ids"]) == {
        "Баланс!C2",
        "Баланс!C3",
        "Баланс!C4",
        "Баланс!C5",
    }


@pytest.fixture
def lease_portion_regression_books(builder, tmp_path):
    label = "IFRS 16 lease liability"
    loans = [
        ("Заемные средства", "1410", "10", "Долгосрочные обязательства"),
        ("Заемные средства", "1510", "5", "Краткосрочные обязательства"),
    ]
    excluded = [
        *loans,
        (
            label,
            None,
            "60",
            "Total lease debt excluding the current portion of long-term lease debt",
        ),
        (label, None, "40", "Of which: Current portion of long-term lease debt"),
    ]
    omitted = [
        *loans,
        (
            label,
            None,
            "60",
            "Total lease debt not including the current portion of long-term lease debt",
        ),
        (label, None, "40", "Of which: Current portion of long-term lease debt"),
    ]
    buildings = [
        *loans,
        (label, None, "60", "Total lease debt for buildings"),
        (label, None, "30", "Current portion of long-term lease debt for equipment"),
        (
            label,
            None,
            "10",
            "Long-term lease debt excluding current portion for equipment",
        ),
    ]
    books = {
        "c" * 64: (excluded, False, 4),
        "d" * 64: (excluded, True, 4),
        "e" * 64: (omitted, False, 4),
        "f" * 64: (omitted, True, 4),
        "1" * 64: (buildings, False, 5),
        "2" * 64: (buildings, True, 5),
    }
    for job, (lines, reverse, _count) in books.items():
        _balance_debt_book(tmp_path, job, lines, reverse=reverse)
    builder.root = tmp_path
    return books


async def test_exclusion_article_and_foreign_lease_total_keep_their_parts(
    lease_portion_regression_books,
    app,
    task_workers,
):
    async with _client(app) as client:
        for job, (_lines, _reverse, count) in lease_portion_regression_books.items():
            row = await _one_total_debt(client, job)
            assert (row["status"], row["value"]) == ("computed", "115"), job
            assert set(row["cell_ids"]) == {
                f"Баланс!C{index}" for index in range(2, 2 + count)
            }, job


async def test_audit_history_and_findings(app, local_service, task_workers):
    async with _client(app) as client:
        before = await client.get(f"/v1/books/{RVI}/findings", headers=HEADERS)
        assert before.status_code == 404, before.text
        assert before.json()["code"] == "no_audit"
        assert before.json()["hint"]["body"] == {"type": "audit"}

        ran = await client.post(
            f"/v1/books/{RVI}/analyses", headers=HEADERS, json={"type": "audit"}
        )
        assert ran.status_code == 200, ran.text
        result = ran.json()
        analysis_id = result["analysis_id"]
        assert result["status"] == "succeeded"
        assert result["is_latest"] is True
        assert result["builder_ref"]["job_id"] == RVI
        assert result["versions"]["rules"]["hardcoded_formula"] == "1"
        findings = result["result_data"]["findings"]
        codes = {item["code"] for item in findings}
        assert {
            "missing_cached_value",
            "formula_pattern_break",
            "offset_indirect_used",
        } <= codes
        assert result["summary"]["params"]["findings"] == len(findings)
        assert len({item["fingerprint"] for item in findings}) == len(findings)
        first = findings[0]
        assert set(first) >= {
            "code",
            "version",
            "error_class",
            "severity",
            "finding_kind",
            "params",
            "locations",
            "fingerprint",
            "truncated",
            "builder_ref",
            "basis",
        }
        assert {item["finding_kind"] for item in findings} <= {
            "error",
            "warning",
            "methodology",
            "insufficient_data",
            "ambiguity",
        }
        cited = {item["cell_id"] for item in result["citations"]}
        assert "PF Model!M537" in cited
        assert all(item["sheet"] == "PF Model" for item in result["citations"])

        history = await client.get(
            f"/v1/books/{RVI}/analyses", headers=HEADERS, params={"type": "audit"}
        )
        assert history.status_code == 200, history.text
        [summary] = history.json()["items"]
        assert summary["analysis_id"] == analysis_id
        assert summary["current"] is True
        assert summary["finding_count"] == len(findings)

        stored = await client.get(
            f"/v1/books/{RVI}/analyses/{analysis_id}", headers=HEADERS
        )
        assert stored.status_code == 200, stored.text
        assert stored.json()["result_data"]["findings"] == findings

        listed = await client.get(
            f"/v1/books/{RVI}/findings", headers=HEADERS, params={"page_size": 1000}
        )
        assert listed.status_code == 200, listed.text
        assert listed.json()["analysis_id"] == analysis_id
        assert [item["fingerprint"] for item in listed.json()["items"]] == [
            item["fingerprint"] for item in findings
        ]
        missing = await client.get(
            f"/v1/books/{RVI}/findings",
            headers=HEADERS,
            params={"rule": "missing_cached_value", "severity": "medium"},
        )
        assert {item["code"] for item in missing.json()["items"]} == {
            "missing_cached_value"
        }
        assert len(missing.json()["items"]) == 20
        assert {item["finding_kind"] for item in missing.json()["items"]} == {
            "insufficient_data"
        }
        by_kind = await client.get(
            f"/v1/books/{RVI}/findings",
            headers=HEADERS,
            params={"finding_kind": "insufficient_data", "page_size": 1000},
        )
        assert by_kind.status_code == 200, by_kind.text
        assert by_kind.json()["items"]
        assert all(
            item["finding_kind"] == "insufficient_data"
            for item in by_kind.json()["items"]
        )
        paged = await client.get(
            f"/v1/books/{RVI}/findings", headers=HEADERS, params={"page_size": 5}
        )
        assert len(paged.json()["items"]) == 5
        assert (
            paged.json()["next_page_token"] == paged.json()["items"][-1]["fingerprint"]
        )

        target = next(
            item for item in findings if item["code"] == "formula_pattern_break"
        )
        detail = await client.get(
            f"/v1/books/{RVI}/findings/{target['fingerprint']}", headers=HEADERS
        )
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert body["finding"] == target
        assert body["rule"]["code"] == "formula_pattern_break"
        trace = body["trace"]
        assert trace["source"] == "builder"
        assert trace["direction"] == "precedents" and trace["depth"] == 8
        first_cell = target["locations"][0]["cell_id"]
        assert trace["items"][0]["origin"] == first_cell
        assert trace["items"][0]["nodes"][0]["node_id"] == first_cell
        assert trace["items"][0]["edges"]
        calls = local_service.builder.calls.count(("GET", "/graph/trace"))
        again = await client.get(
            f"/v1/books/{RVI}/findings/{target['fingerprint']}",
            headers=HEADERS,
            params={"depth": 2},
        )
        assert (
            max(node["depth"] for node in again.json()["trace"]["items"][0]["nodes"])
            <= 2
        )
        cached = await client.get(
            f"/v1/books/{RVI}/findings/{target['fingerprint']}", headers=HEADERS
        )
        assert cached.json()["trace"] == trace
        # Повтор с той же глубиной — из кэша Redis по summary_etag, без нового вызова builder.
        assert local_service.builder.calls.count(
            ("GET", "/graph/trace")
        ) == calls + len(again.json()["trace"]["items"])
        bad_depth = await client.get(
            f"/v1/books/{RVI}/findings/{target['fingerprint']}",
            headers=HEADERS,
            params={"depth": 99},
        )
        assert bad_depth.status_code == 400

        bad_size = await client.get(
            f"/v1/books/{RVI}/findings", headers=HEADERS, params={"page_size": "abc"}
        )
        assert bad_size.status_code == 400, bad_size.text
        assert bad_size.json()["code"] == "invalid_argument"

        unknown = await client.get(
            f"/v1/books/{RVI}/findings/{'0' * 40}", headers=HEADERS
        )
        assert unknown.status_code == 404
        bad = await client.get(f"/v1/books/{RVI}/findings/not-a-print", headers=HEADERS)
        assert bad.status_code == 400 and bad.json()["code"] == "invalid_id"

    report = json.loads(
        await local_service.store.get(f"books/{RVI}/_reports/{analysis_id}.json")
    )
    build = report["build_key"]
    marker = json.loads(
        await local_service.store.get(
            f"books/{RVI}/{build}/results/{analysis_id}/result.json"
        )
    )
    assert set(marker["files"]) == {
        f"results/{analysis_id}/findings.parquet",
        f"results/{analysis_id}/run.parquet",
    }
    for rel, meta in marker["files"].items():
        dataset = rel.rsplit("/", 1)[-1].removesuffix(".parquet")
        doc = load_schema(dataset)
        parquet = pq.ParquetFile(
            local_service.store.physical(f"books/{RVI}/{build}/{rel}")
        )
        assert parquet.metadata.num_row_groups == 1
        assert parquet.metadata.row_group(0).column(0).compression == "ZSTD"
        assert [field.name for field in parquet.schema_arrow] == [
            column["name"] for column in doc["columns"]
        ]
        assert (
            parquet.schema_arrow.metadata[b"fas.schema"]
            == f"{dataset}@{doc['version']}".encode()
        )
        assert parquet.metadata.num_rows == meta["rows"]
    rows = pq.read_table(
        local_service.store.physical(
            f"books/{RVI}/{build}/results/{analysis_id}/findings.parquet"
        )
    ).to_pylist()
    assert {row["fingerprint"] for row in rows} == {
        item["fingerprint"] for item in findings
    }
    assert {row["analysis_id"] for row in rows} == {analysis_id}
    assert {row["finding_kind"] for row in rows} == {
        item["finding_kind"] for item in findings
    }

    # Строка схемы в маркерах совпадает с fas.schema в footer файла.
    manifest = json.loads(
        await local_service.store.get(f"books/{RVI}/{build}/manifest.json")
    )
    done = json.loads(
        await local_service.store.get(
            f"books/{RVI}/{build}/derived/{marker['derive_key']}/_done.json"
        )
    )
    for files in (manifest["files"], done["files"], marker["files"]):
        for rel, meta in files.items():
            footer = pq.ParquetFile(
                local_service.store.physical(f"books/{RVI}/{build}/{rel}")
            ).schema_arrow.metadata
            assert footer[b"fas.schema"].decode() == meta["schema"], rel

    # GC не трогает зафиксированный результат даже при нулевом возрасте.
    swept = await local_service.gc(
        now=datetime.now(UTC) + timedelta(days=1), max_age_s=0
    )
    assert swept["removed"] == 0
    assert await local_service.store.stat(
        f"books/{RVI}/{build}/results/{analysis_id}/findings.parquet"
    )


async def test_audit_arguments_and_async(app, task_workers):
    async with _client(app) as client:
        ratios = await client.post(
            f"/v1/books/{JOB}/analyses", headers=HEADERS, json={"type": "ratios"}
        )
        assert ratios.status_code == 400
        assert (
            ratios.json()["supported"]
            == list(load_metric_inputs())
            == list(RATIO_METRICS)
            == [
                "dscr",
                "icr",
                "icr_ebit",
                "adscr",
                "dscr_min",
                "dscr_avg",
                "llcr",
                "plcr",
                "net_debt_ebitda",
                "total_debt",
                "escrow_coverage",
                "escrow_blended_rate",
                "npv",
                "irr",
                "debt_incl_off_balance",
                "fcff",
                "ncf",
                "icr_lease",
                "total_debt_ebitda",
                "debt_off_balance_ebitda",
                "fcf_identity",
                "ncf_period",
                "current_ratio",
                "quick_ratio",
                "cash_ratio",
                "debt_to_equity",
                "debt_to_assets",
                "gross_margin",
                "operating_margin",
                "net_margin",
                "asset_turnover",
                "inventory_turnover",
                "receivables_turnover",
                "payables_turnover",
                "cfo_margin",
                "working_capital_turnover",
            ]
        )
        unknown = await client.post(
            f"/v1/books/{JOB}/analyses",
            headers=HEADERS,
            json={"type": "audit", "rules": ["nope"]},
        )
        assert unknown.status_code == 400
        assert unknown.json()["rules"] == ["nope"]

        narrow = await client.post(
            f"/v1/books/{JOB}/analyses",
            headers=HEADERS,
            json={
                "type": "audit",
                "rules": ["no_master_check", "long_formula"],
                "scope": {"sheets": ["Debt"]},
            },
        )
        assert narrow.status_code == 200, narrow.text
        body = narrow.json()
        assert set(body["versions"]["rules"]) == {"no_master_check", "long_formula"}
        assert {item["code"] for item in body["result_data"]["findings"]} == {
            "long_formula"
        }
        assert all(
            location["cell_id"].startswith("Debt!")
            for item in body["result_data"]["findings"]
            for location in item["locations"]
        )
        odd = await client.post(
            f"/v1/books/{JOB}/analyses",
            headers=HEADERS,
            json={"type": "audit", "scope": {"phase": "x"}},
        )
        assert odd.status_code == 400
        assert odd.json()["fields"] == ["phase"]

        deferred = await client.post(
            f"/v1/books/{JOB}/analyses",
            headers={**HEADERS, "Prefer": "respond-async"},
            json={"type": "audit"},
        )
        assert deferred.status_code == 202, deferred.text
        op_id = deferred.json()["id"]
        assert deferred.headers["Operation-Location"] == f"/v1/operations/{op_id}"
        done = await client.get(f"/v1/operations/{op_id}", params={"wait_ms": 20_000})
        assert done.json()["status"] == "succeeded", done.text
        assert done.json()["kind"] == "analysis"
        resource = done.json()["result"]["resource"]
        fetched = await client.get(resource, headers=HEADERS)
        assert fetched.status_code == 200
        assert fetched.json()["analysis_id"] == done.json()["result"]["analysis_id"]

        history = await client.get(
            f"/v1/books/{JOB}/analyses", headers=HEADERS, params={"page_size": 1}
        )
        assert len(history.json()["items"]) == 1
        assert (
            history.json()["items"][0]["analysis_id"]
            == done.json()["result"]["analysis_id"]
        )
        assert history.json()["next_page_token"]

        caps = await client.get("/v1/capabilities")
        assert caps.json()["phase"] == "4"
        assert caps.json()["renderers"] == ["json", "md"]
        assert {"run_analysis", "list_findings", "explain_finding"} <= {
            tool["name"] for tool in caps.json()["tools"]
        }
        assert any(
            rule["code"] == "check_failure" and rule["severity"] == "critical"
            for rule in caps.json()["rules"]
        )
        assert any(item["code"] == "no_audit" for item in caps.json()["problems"])


_AXIS = re.compile(r"!r(\d+)$")
_CELL = re.compile(r"(\$?[A-Z]{1,3}\$?)(\d+)")


def _axis(value: str | None) -> str | None:
    return (
        value
        if value is None
        else _AXIS.sub(lambda m: f"!r{int(m.group(1)) + 1}", value)
    )


def _cell(value: str) -> str:
    sheet, _, addr = value.rpartition("!")
    return f"{sheet}!" + _CELL.sub(lambda m: f"{m.group(1)}{int(m.group(2)) + 1}", addr)


def _row_key(value: str | None) -> str | None:
    if value is None:
        return None
    sheet, row, block = value.split("|")
    return f"{sheet}|{int(row) + 1}|{_axis(block)}"


def _insert_row_on_every_sheet(folder) -> None:
    """Пересборка на месте: над каждой шапкой вставлена строка.

    Меняются row_key, axis_id, номера строк и адреса ячеек. Подписи и пути
    подписей те же, поэтому binding_key не меняется.
    """

    context = json.loads((folder / "context.json").read_text())
    for axis in context["axes"]:
        axis["id"] = _axis(axis["id"])
        axis["timeline_id"] = _axis(axis.get("timeline_id"))
    for block in context["blocks"]:
        block["block_id"] = _axis(block["block_id"])
        for row in block["rows"]:
            row["row"] += 1
            row["row_key"] = _row_key(row["row_key"])
            row["formula_exceptions"] = [
                _cell(cell) for cell in row.get("formula_exceptions") or []
            ]
            for series in row.get("series") or []:
                series["axis_id"] = _axis(series["axis_id"])
                series["formula_exceptions"] = [
                    _cell(cell) for cell in series.get("formula_exceptions") or []
                ]
    graph = json.loads((folder / "graph.json").read_text())
    for link in graph["links"]:
        link["cell"] = _cell(link["cell"])
        link["refs"] = [_cell(ref) for ref in link["refs"]]
        link["row_key"] = _row_key(link.get("row_key"))
        # Текст формулы тоже сдвигается: zero_addend читает адреса из формулы, не из refs.
        if link.get("formula"):
            link["formula"] = _CELL.sub(
                lambda m: f"{m.group(1)}{int(m.group(2)) + 1}", link["formula"]
            )
    (folder / "context.json").write_text(json.dumps(context, ensure_ascii=False))
    (folder / "graph.json").write_text(json.dumps(graph, ensure_ascii=False))


async def test_saved_reports_follow_the_derive_key_without_losing_old_results(
    app, local_service, monkeypatch, task_workers
):
    await local_service.perform_load(RVI, actor=Actor(), fence=1)
    store = local_service.store
    async with _client(app) as client:
        root = f"/v1/books/{RVI}"

        async def get(path, **params):
            response = await client.get(root + path, headers=HEADERS, params=params)
            assert response.status_code == 200, response.text
            return response.json()

        async def run(body):
            response = await client.post(
                root + "/analyses",
                headers={**HEADERS, "Prefer": "respond-async"},
                json=body,
            )
            assert response.status_code == 202, response.text
            done = await local_service.ops.wait_op(response.json()["id"], 120_000)
            assert done["status"] == "succeeded", done
            return await get(f"/analyses/{done['result']['analysis_id']}")

        async def strip_derive(result, *, strip_result=False):
            analysis_id = result["analysis_id"]
            index_key = keys.report_index_key(RVI, analysis_id)
            result_key = keys.result_key(
                RVI, result["build_key"], analysis_id, "result.json"
            )
            for key in (index_key, result_key):
                data = json.loads(await store.get(key))
                data.pop("derive_key", None)
                if strip_result and key == result_key:
                    data["result"]["versions"].pop("derive_key")
                await store.put(key, json.dumps(data).encode())

        audit = await run({"type": "audit"})
        old = await run({"type": "ratios", "metrics": ["dscr"]})
        old_id = old["analysis_id"]
        build = old["build_key"]
        old_trace_path = f"/analyses/{old_id}/traces"
        old_traces = await get(old_trace_path)
        execution_id = old_traces["items"][0]["execution_id"]
        trace_path = f"{old_trace_path}/{execution_id}"
        old_trace = await get(trace_path)
        assert (await get("/findings"))["analysis_id"] == audit["analysis_id"]
        await strip_derive(old)
        await strip_derive(audit)
        assert (await get(f"/analyses/{old_id}"))["is_latest"] is True

        monkeypatch.setattr(book_keys, "DERIVE_SCHEMA", "contract-test-changed-derive")
        await local_service._rederive_under_lock(RVI)
        book = await get("")
        assert book["derive_key"] != old["versions"]["derive_key"]
        assert (book["build_key"], book["state_seq"]) == (
            build,
            old["versions"]["state_seq"],
        )

        stale = await get(f"/analyses/{old_id}")
        assert stale["result_data"] == old["result_data"]
        assert stale["versions"] == old["versions"]
        assert await get(old_trace_path) == old_traces
        assert await get(trace_path) == old_trace
        observations = {
            "old_result_is_latest": stale["is_latest"],
            "old_history_current": next(
                item["current"]
                for item in (await get("/analyses"))["items"]
                if item["analysis_id"] == old_id
            ),
        }
        for name, query in (("implicit", {}), ("explicit", {"build_key": build})):
            response = await client.get(
                root + "/findings", headers=HEADERS, params=query
            )
            observations[f"before_audit_{name}"] = (
                response.status_code,
                response.json().get("code"),
            )

        new = await run({"type": "audit"})
        new_id = new["analysis_id"]
        assert new["versions"]["derive_key"] == book["derive_key"]
        await strip_derive(new)
        observations["new_result_is_latest"] = (await get(f"/analyses/{new_id}"))[
            "is_latest"
        ]
        observations["new_history_current"] = next(
            item["current"]
            for item in (await get("/analyses"))["items"]
            if item["analysis_id"] == new_id
        )
        filtered = await client.get(
            root + "/findings", headers=HEADERS, params={"concept": "cfads"}
        )
        observations["new_findings_with_concept"] = (
            filtered.status_code,
            filtered.json().get("analysis_id"),
        )
        assert (await get("/findings", build_key=build))["analysis_id"] == new_id

        await strip_derive(old, strip_result=True)
        unknown = await get(f"/analyses/{old_id}")
        assert unknown["result_data"] == old["result_data"]
        observations["unknown_result_is_latest"] = unknown["is_latest"]
        observations["unknown_history_current"] = next(
            item["current"]
            for item in (await get("/analyses"))["items"]
            if item["analysis_id"] == old_id
        )
        assert observations == {
            "old_result_is_latest": False,
            "old_history_current": False,
            "before_audit_implicit": (404, "no_audit"),
            "before_audit_explicit": (404, "no_audit"),
            "new_result_is_latest": True,
            "new_history_current": True,
            "new_findings_with_concept": (200, new_id),
            "unknown_result_is_latest": False,
            "unknown_history_current": False,
        }


async def test_fingerprint_stable_on_rebuild_in_place(
    tmp_path, settings, redis_runtime, task_workers
):
    root = tmp_path / "builder"
    shutil.copytree(BUILDER_ROOT / RVI, root / RVI)
    store = await open_storage(settings)
    service = FasService(
        settings,
        store,
        PyarrowParquet(),
        FixtureBuilder(root),
        WrenQuery(settings),
        redis_runtime,
    )
    service.jobs = task_workers
    app = create_app(settings, service=service, support=redis_runtime)
    async with _client(app) as client:
        first = await client.post(
            f"/v1/books/{RVI}/analyses", headers=HEADERS, json={"type": "audit"}
        )
        assert first.status_code == 200, first.text
        old_build = first.json()["build_key"]
        old = {
            item["fingerprint"]: item
            for item in first.json()["result_data"]["findings"]
        }

        _insert_row_on_every_sheet(root / RVI)

        stale = await client.get(f"/v1/books/{RVI}/findings", headers=HEADERS)
        assert stale.status_code == 404, stale.text
        assert stale.json()["code"] == "no_audit"
        assert stale.json()["build_key"] != old_build
        second = await client.post(
            f"/v1/books/{RVI}/analyses", headers=HEADERS, json={"type": "audit"}
        )
        assert second.status_code == 200, second.text
        new_build = second.json()["build_key"]
        new = {
            item["fingerprint"]: item
            for item in second.json()["result_data"]["findings"]
        }
        builds = await client.get(f"/v1/books/{RVI}/builds", headers=HEADERS)

    assert new_build != old_build
    assert builds.json()["items"][0]["rebuild_reason"] == "builder_rebuild"
    old_rows = {
        location["row_key"] for item in old.values() for location in item["locations"]
    } - {None}
    new_rows = {
        location["row_key"] for item in new.values() for location in item["locations"]
    } - {None}
    assert old_rows and not old_rows & new_rows
    assert {item["code"] for item in old.values()} >= {
        "hardcoded_formula",
        "missing_cached_value",
    }
    assert set(new) == set(old)
    for print_, item in old.items():
        assert new[print_]["code"] == item["code"]
        assert new[print_]["binding_key"] == item["binding_key"]
        assert [loc["period_id"] for loc in new[print_]["locations"]] == [
            loc["period_id"] for loc in item["locations"]
        ]


async def test_projection_upgrade_rebuilds_with_same_etag(
    app, local_service, monkeypatch, task_workers
):
    """Сборка проекции 1 при неизменном ETag builder перестраивается (§4.10)."""

    monkeypatch.setattr(ingestion_module, "FAS_PROJECTION_VERSION", "1")
    old = await local_service.perform_load(RVI, actor=Actor(), fence=1)
    monkeypatch.undo()
    # Manifest до проекции 2 не знал fas_projection_version и счётчиков R1.
    key = f"books/{RVI}/{old.build_key}/manifest.json"
    manifest = json.loads(await local_service.store.get(key))
    manifest.pop("fas_projection_version")
    manifest.pop("builder_counters")
    await local_service.store.put(key, json.dumps(manifest).encode())

    async with _client(app) as client:
        book = await client.get(f"/v1/books/{RVI}", headers=HEADERS)
        assert book.status_code == 200, book.text
        assert book.json()["build_key"] != old.build_key
        builds = await client.get(f"/v1/books/{RVI}/builds", headers=HEADERS)
        assert builds.json()["items"][0]["rebuild_reason"] == "fas_projection_upgrade"
        audit = await client.post(
            f"/v1/books/{RVI}/analyses", headers=HEADERS, json={"type": "audit"}
        )
        assert all(
            item["code"] != "builder_counters_missing"
            for item in audit.json()["warnings"]
        )
        assert any(
            item["code"] == "formula_pattern_break"
            for item in audit.json()["result_data"]["findings"]
        )

        # Аудит прошлой сборки: concept-фильтр берёт привязки той сборки, а не головы.
        old_audit = await client.post(
            f"/v1/books/{RVI}/analyses",
            headers=HEADERS,
            json={"type": "audit", "build_key": old.build_key},
        )
        assert old_audit.status_code == 200, old_audit.text
        assert old_audit.json()["is_latest"] is False
        assert old_audit.json()["versions"]["derive_key"] == old.derive_key
        filtered = await client.get(
            f"/v1/books/{RVI}/findings",
            headers=HEADERS,
            params={"build_key": old.build_key, "concept": "cfads"},
        )
        assert filtered.status_code == 200, filtered.text
        assert filtered.json()["build_key"] == old.build_key
        old_bindings = await local_service.books.dataset_rows(RVI, old, "bindings")
        cfads = {
            row["binding_key"]
            for row in old_bindings
            if row.get("effective_concept") == "cfads"
        }
        got = {item["binding_key"] for item in filtered.json()["items"]}
        assert got and got <= cfads


async def test_scope_periods_concepts_and_trace_fallback(
    app, local_service, task_workers
):
    async with _client(app) as client:
        full = await client.post(
            f"/v1/books/{RVI}/analyses", headers=HEADERS, json={"type": "audit"}
        )
        findings = full.json()["result_data"]["findings"]
        missing = [
            item
            for item in findings
            if item["code"] == "missing_cached_value" and item["locations"]
        ]
        axis_id = missing[0]["locations"][0]["axis_id"]
        period_id = missing[0]["locations"][0]["period_id"]
        expected = {
            item["fingerprint"]
            for item in missing
            if (item["locations"][0]["axis_id"], item["locations"][0]["period_id"])
            == (axis_id, period_id)
        }
        narrowed = await client.post(
            f"/v1/books/{RVI}/analyses",
            headers=HEADERS,
            json={
                "type": "audit",
                "rules": ["missing_cached_value"],
                "scope": {
                    "axis_id": axis_id,
                    "period_from": period_id,
                    "period_to": period_id,
                },
            },
        )
        assert narrowed.status_code == 200, narrowed.text
        located = {
            item["fingerprint"]
            for item in narrowed.json()["result_data"]["findings"]
            if item["locations"]
        }
        assert located == expected
        marked = await client.post(
            f"/v1/books/{RVI}/analyses",
            headers=HEADERS,
            json={
                "type": "audit",
                "rules": ["missing_cached_value"],
                "scope": {"markers": ["план"]},
            },
        )
        # В RVI нет периодов с маркером: из находок со ссылкой на ячейку не остаётся ни одной.
        assert all(
            not item["locations"] for item in marked.json()["result_data"]["findings"]
        )

        head = (await local_service.books.read_head(RVI))[0]
        facts = {
            row["binding_key"]
            for row in await local_service.books.dataset_rows(RVI, head, "bindings")
        }
        chosen = next(item for item in findings if item["binding_key"] in facts)
        decided = await client.post(
            f"/v1/books/{RVI}/decisions",
            headers=HEADERS,
            json={
                "decisions": [
                    {
                        "kind": "concept.set",
                        "target": chosen["binding_key"],
                        "value": "debt_service",
                    }
                ]
            },
        )
        assert decided.status_code == 200, decided.text
        bound = await client.post(
            f"/v1/books/{RVI}/analyses",
            headers=HEADERS,
            json={"type": "audit", "scope": {"concepts": ["debt_service"]}},
        )
        assert bound.status_code == 200, bound.text
        kept = [
            item
            for item in bound.json()["result_data"]["findings"]
            if item["locations"]
        ]
        head_after = (await local_service.books.read_head(RVI))[0]
        debt_rows = await local_service.books.dataset_rows(RVI, head_after, "bindings")
        debt = {
            row["binding_key"]
            for row in debt_rows
            if row.get("effective_concept") == "debt_service"
        }
        assert kept and chosen["binding_key"] in {item["binding_key"] for item in kept}
        assert {item["binding_key"] for item in kept} <= debt

        # Builder пересобирает публикацию — цепочка на один уровень по graph_links.
        local_service.builder.rebuilding.add(RVI)
        target = kept[0]["fingerprint"]
        detail = await client.get(
            f"/v1/books/{RVI}/findings/{target}", headers=HEADERS, params={"depth": 3}
        )
        local_service.builder.rebuilding.discard(RVI)
        assert detail.status_code == 200, detail.text
        assert detail.json()["trace"]["source"] == "graph_links"
        assert detail.json()["trace"]["warnings"][0]["code"] == "trace_unavailable"


@pytest.fixture
def phased_debt_book(builder, tmp_path):
    book = tmp_path / JOB
    book.mkdir()

    def axis(sheet, period_key):
        axis_id = f"{sheet}!r1"
        return axis_id, {
            "id": axis_id,
            "timeline_id": axis_id,
            "sheet": sheet,
            "grain": "quarter",
            "periods": [
                {"col": 3, "period_key": period_key, "text": period_key, "index": 0}
            ],
        }

    def lines(sheet, axis_id, specs):
        built = []
        for index, (label, code, value, section) in enumerate(specs, start=2):
            built.append(
                {
                    "row_key": f"{sheet}|{index}|{axis_id}",
                    "sheet": sheet,
                    "row": index,
                    "kind": "fact",
                    "label": label,
                    "parent_label": section,
                    "label_path": [section] if section else [],
                    "unit": "money",
                    "cells": [{"col": 2, "cached_value": code}] if code else [],
                    "series": [
                        {
                            "axis_id": axis_id,
                            "values": [value],
                            "value_statuses": ["cached"],
                        }
                    ],
                }
            )
        return built

    fact_axis, fact_def = axis("Факт", "2015Q4@факт")
    plan_axis, plan_def = axis("План", "2015Q4@план")
    context = {
        "schema_version": "1.15.0",
        "axes": [fact_def, plan_def],
        "blocks": [
            {
                "block_id": fact_axis,
                "sheet": "Факт",
                "kind": "timeline",
                "label_col": 1,
                "rows": lines(
                    "Факт",
                    fact_axis,
                    [
                        (
                            "Заемные средства",
                            "1410",
                            "10",
                            "Долгосрочные обязательства",
                        ),
                        ("в том числе обязательства по аренде", None, "4", None),
                    ],
                ),
            },
            {
                "block_id": plan_axis,
                "sheet": "План",
                "kind": "timeline",
                "label_col": 1,
                "rows": lines(
                    "План",
                    plan_axis,
                    [
                        (
                            "Заемные средства",
                            "1510",
                            "5",
                            "Краткосрочные обязательства",
                        ),
                    ],
                ),
            },
        ],
    }
    (book / "context.json").write_text(json.dumps(context), encoding="utf-8")
    (book / "graph.json").write_text(
        '{"schema_version":"1.7.0","links":[]}', encoding="utf-8"
    )
    builder.root = tmp_path
    return JOB, fact_axis, plan_axis


async def test_analyses_keep_actual_and_plan_debt_on_their_own_columns(
    phased_debt_book, app, task_workers
):
    book, fact_axis, plan_axis = phased_debt_book
    async with _client(app) as client:
        loaded = await client.post(f"/v1/books/{book}:load", headers=HEADERS)
        assert loaded.status_code == 200, loaded.text
        semantics = await client.get(f"/v1/books/{book}/semantics", headers=HEADERS)
        assert semantics.status_code == 200, semantics.text
        markers = {
            (row["axis_id"], row["period_id"]): row["marker_class"]
            for row in semantics.json()["periods"]
        }
        assert markers[fact_axis, "2015Q4@факт"] == "actual"
        assert markers[plan_axis, "2015Q4@план"] == "plan"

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
        mapping = await client.get(f"/v1/books/{book}/mapping", headers=HEADERS)
        assert mapping.status_code == 200, mapping.text
        by_key = {row["row_key"]: row for row in mapping.json()["rows"]}
        wanted = {
            f"Факт|2|{fact_axis}": "borrowings_lt",
            f"Факт|3|{fact_axis}": "lease_liability",
            f"План|2|{plan_axis}": "borrowings_st",
        }
        assert set(wanted) <= set(by_key)
        allowed = [
            (by_key[key]["binding_key"], concept) for key, concept in wanted.items()
        ]
        decided = await client.post(
            f"/v1/books/{book}/decisions",
            headers=HEADERS,
            json={
                "decisions": [
                    {
                        "kind": "concept.set",
                        "target": key,
                        "value": concept,
                        "expected_seq": None,
                    }
                    for key, concept in allowed
                ]
            },
        )
        assert decided.status_code == 200, decided.text
        assert [item["status"] for item in decided.json()["results"]] == [
            "accepted"
        ] * 3

        accepted = await client.post(
            f"/v1/books/{book}/analyses",
            headers={**HEADERS, "Prefer": "respond-async"},
            json={"type": "ratios", "metrics": ["total_debt"]},
        )
        assert accepted.status_code == 202, accepted.text
        operation = await client.get(
            accepted.headers["Operation-Location"], params={"wait_ms": 20_000}
        )
        assert operation.status_code == 200, operation.text
        assert operation.json()["status"] == "succeeded", operation.text
        fetched = await client.get(
            operation.json()["result"]["resource"], headers=HEADERS
        )
        assert fetched.status_code == 200, fetched.text
        ratios = fetched.json()["result_data"]["ratios"]

    by_key = {
        (row["axis_id"], row["period_id"]): row
        for row in ratios
        if row["metric"] == "total_debt"
    }
    actual = by_key[fact_axis, "2015Q4@факт"]
    planned = by_key[plan_axis, "2015Q4@план"]
    assert (actual["status"], actual["reason"], actual["value"]) == (
        "not_computed",
        "missing_component",
        None,
    )
    assert "План!C2" not in actual["cell_ids"]
    assert (planned["status"], planned["reason"], planned["value"]) == (
        "not_computed",
        "missing_component",
        None,
    )
    assert "Факт!C2" not in planned["cell_ids"]
    assert "Факт!C3" not in planned["cell_ids"]


@pytest.fixture
def split_alternative_book(builder, tmp_path):
    """База 10+5+4 и альтернатива, у которой ни один периметр не собран."""

    book = tmp_path / JOB
    book.mkdir()
    axis_id = "План!r1"
    group = "Консолидированный отчёт о финансовом положении"
    separate = "Бухгалтерский баланс (отдельный)"
    specs = [
        ("Долгосрочные займы", "1410", "10", ["Базовый сценарий"], 2),
        ("Краткосрочные займы", "1510", "5", ["Базовый сценарий"], 3),
        ("Итого обязательства по аренде", None, "4", ["Базовый сценарий"], 4),
        ("Долгосрочные займы", "1410", "20", ["Оптимистичный сценарий", group], 5),
        ("Краткосрочные займы", "1510", "7", ["Оптимистичный сценарий", separate], 6),
    ]
    rows = []
    for label, code, value, path, index in specs:
        rows.append(
            {
                "row_key": f"План|{index}|{axis_id}",
                "sheet": "План",
                "row": index,
                "kind": "fact",
                "label": label,
                "parent_label": path[-1],
                "label_path": path,
                "unit": "money",
                "cells": [{"col": 2, "cached_value": code}] if code else [],
                "series": [
                    {
                        "axis_id": axis_id,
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
                "id": axis_id,
                "timeline_id": axis_id,
                "sheet": "План",
                "grain": "quarter",
                "periods": [
                    {
                        "col": 3,
                        "period_key": "2015Q4@план",
                        "text": "2015Q4@план",
                        "index": 0,
                    }
                ],
            }
        ],
        "blocks": [
            {
                "block_id": axis_id,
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
    return JOB, axis_id


async def test_analyses_keep_base_debt_when_the_alternative_is_not_a_complete_set(
    split_alternative_book,
    app,
    task_workers,
):
    book, axis_id = split_alternative_book
    concepts = {
        f"План|2|{axis_id}": "borrowings_lt",
        f"План|3|{axis_id}": "borrowings_st",
        f"План|4|{axis_id}": "lease_liability",
        f"План|5|{axis_id}": "borrowings_lt",
        f"План|6|{axis_id}": "borrowings_st",
    }
    async with _client(app) as client:
        loaded = await client.post(f"/v1/books/{book}:load", headers=HEADERS)
        assert loaded.status_code == 200, loaded.text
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
        mapping = await client.get(f"/v1/books/{book}/mapping", headers=HEADERS)
        assert mapping.status_code == 200, mapping.text
        by_key = {row["row_key"]: row for row in mapping.json()["rows"]}
        assert set(concepts) <= set(by_key)
        pending = [
            (key, concept)
            for key, concept in concepts.items()
            if (by_key[key].get("effective_concept") or by_key[key].get("concept"))
            != concept
        ]
        for key, concept in pending:
            decided = await client.post(
                f"/v1/books/{book}/decisions",
                headers=HEADERS,
                json={
                    "decisions": [
                        {
                            "kind": "concept.set",
                            "target": by_key[key]["binding_key"],
                            "value": concept,
                            "expected_seq": None,
                        }
                    ]
                },
            )
            assert decided.status_code == 200, decided.text
            assert decided.json()["results"][0]["status"] == "accepted", decided.text
        accepted = await client.post(
            f"/v1/books/{book}/analyses",
            headers={**HEADERS, "Prefer": "respond-async"},
            json={"type": "ratios", "metrics": ["total_debt"]},
        )
        assert accepted.status_code == 202, accepted.text
        operation = await client.get(
            accepted.headers["Operation-Location"], params={"wait_ms": 20_000}
        )
        assert operation.status_code == 200, operation.text
        assert operation.json()["status"] == "succeeded", operation.text
        fetched = await client.get(
            operation.json()["result"]["resource"], headers=HEADERS
        )
        assert fetched.status_code == 200, fetched.text
        ratios = [
            row
            for row in fetched.json()["result_data"]["ratios"]
            if row["metric"] == "total_debt" and row["axis_id"] == axis_id
        ]
    assert len(ratios) == 1
    row = ratios[0]
    assert (row["status"], row["reason"], row["value"]) == ("computed", None, "19")
    assert set(row["cell_ids"]) == {"План!C2", "План!C3", "План!C4"}
    assert "План!C5" not in row["cell_ids"]
    assert "План!C6" not in row["cell_ids"]


def _timeline_book(builder, tmp_path, specs):
    book = tmp_path / JOB
    book.mkdir()
    axis_id = "План!r1"
    rows = []
    for index, (label, code, value, path) in enumerate(specs, start=2):
        rows.append(
            {
                "row_key": f"План|{index}|{axis_id}",
                "sheet": "План",
                "row": index,
                "kind": "fact",
                "label": label,
                "parent_label": path[-1],
                "label_path": path,
                "unit": "money",
                "cells": [{"col": 2, "cached_value": code}] if code else [],
                "series": [
                    {
                        "axis_id": axis_id,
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
                "id": axis_id,
                "timeline_id": axis_id,
                "sheet": "План",
                "grain": "quarter",
                "periods": [
                    {
                        "col": 3,
                        "period_key": "2015Q4@план",
                        "text": "2015Q4@план",
                        "index": 0,
                    }
                ],
            }
        ],
        "blocks": [
            {
                "block_id": axis_id,
                "sheet": "План",
                "kind": "timeline",
                "label_col": 1,
                "rows": rows,
            }
        ],
    }
    (book / "context.json").write_text(
        json.dumps(context, ensure_ascii=False), encoding="utf-8"
    )
    (book / "graph.json").write_text(
        '{"schema_version":"1.7.0","links":[]}', encoding="utf-8"
    )
    builder.root = tmp_path
    return JOB, axis_id


async def _posted_debt(client, book, axis_id, *, period_id="2015Q4@план"):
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
    accepted = await client.post(
        f"/v1/books/{book}/analyses",
        headers={**HEADERS, "Prefer": "respond-async"},
        json={"type": "ratios", "metrics": ["total_debt"]},
    )
    assert accepted.status_code == 202, accepted.text
    operation = await client.get(
        accepted.headers["Operation-Location"], params={"wait_ms": 20_000}
    )
    assert operation.status_code == 200, operation.text
    assert operation.json()["status"] == "succeeded", operation.text
    fetched = await client.get(operation.json()["result"]["resource"], headers=HEADERS)
    assert fetched.status_code == 200, fetched.text
    rows = [
        row
        for row in fetched.json()["result_data"]["ratios"]
        if row["metric"] == "total_debt"
        and row["axis_id"] == axis_id
        and row["period_id"] == period_id
    ]
    assert len(rows) == 1
    return rows[0]


@pytest.mark.parametrize("reversed_order", [False, True])
async def test_analyses_do_not_merge_two_unproven_mixed_headings(
    builder,
    tmp_path,
    app,
    task_workers,
    reversed_order,
):
    first = "Консолидированная и отдельная финансовая отчётность"
    second = "Отдельная и консолидированная финансовая отчётность"
    specs = [
        ("Долгосрочные займы", "1410", "10", [first]),
        ("Остаток долга по финансовому лизингу", None, "4", [first]),
        ("Краткосрочные займы", "1510", "5", [second]),
    ]
    if reversed_order:
        specs.reverse()
    book, axis_id = _timeline_book(builder, tmp_path, specs)
    async with _client(app) as client:
        loaded = await client.post(f"/v1/books/{book}:load", headers=HEADERS)
        assert loaded.status_code == 200, loaded.text
        row = await _posted_debt(client, book, axis_id)
    assert row["value"] is None
    assert row["status"] == "not_computed"
    assert row.get("reason") == "ambiguous_composition"
    assert row["cell_ids"] == []


async def test_analyses_do_not_add_a_mixed_heading_to_a_marked_report(
    builder,
    tmp_path,
    app,
    task_workers,
):
    heading = "Консолидированная и отдельная финансовая отчётность"
    group = "Консолидированный отчёт о финансовом положении"
    specs = [
        ("Долгосрочные займы", "1410", "10", [heading]),
        ("Краткосрочные займы", "1510", "5", [heading]),
        ("Остаток долга по финансовому лизингу", None, "4", [group]),
    ]
    book, axis_id = _timeline_book(builder, tmp_path, specs)
    async with _client(app) as client:
        loaded = await client.post(f"/v1/books/{book}:load", headers=HEADERS)
        assert loaded.status_code == 200, loaded.text
        row = await _posted_debt(client, book, axis_id)
    assert row["value"] is None
    assert row["status"] == "not_computed"
    assert row["cell_ids"] == []


async def test_analyses_ignore_balance_adjectives_under_a_real_statement(
    builder,
    tmp_path,
    app,
    task_workers,
):
    false_heading = "Отдельный балансовый счёт"
    parent = "Бухгалтерский баланс"
    specs = [
        ("Долгосрочные займы", "1410", "10", [parent, false_heading]),
        ("Краткосрочные займы", "1510", "5", [parent, false_heading]),
        ("Остаток долга по финансовому лизингу", None, "4", [parent, false_heading]),
    ]
    book, axis_id = _timeline_book(builder, tmp_path, specs)
    async with _client(app) as client:
        loaded = await client.post(f"/v1/books/{book}:load", headers=HEADERS)
        assert loaded.status_code == 200, loaded.text
        row = await _posted_debt(client, book, axis_id)
    assert (row["status"], row["value"]) == ("computed", "19")
    assert set(row["cell_ids"]) == {"План!C2", "План!C3", "План!C4"}


@pytest.mark.parametrize("current", [None, "10"])
async def test_analyses_debt_scope_uses_only_rows_with_current_facts(
    builder,
    tmp_path,
    app,
    task_workers,
    current,
):
    report = "Консолидированная финансовая отчётность"
    mixed = "Консолидированная и отдельная финансовая отчётность"
    book, axis_id = _timeline_book(
        builder,
        tmp_path,
        [
            ("Итого заемные средства", None, "100", [report]),
            ("Остаток долга по финансовому лизингу", None, "4", [report]),
            ("Долгосрочные займы", "1410", current, [mixed]),
        ],
    )
    path = tmp_path / book / "context.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    future = "2016Q1@план"
    data["axes"][0]["periods"].append(
        {"col": 4, "period_key": future, "text": future, "index": 1}
    )
    for row in data["blocks"][0]["rows"]:
        series = row["series"][0]
        if row["row"] == 4:
            series["values"].append("10")
            series["value_statuses"] = [
                "blank" if current is None else "cached",
                "cached",
            ]
        else:
            series["values"].append(None)
            series["value_statuses"].append("blank")
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    async with _client(app) as client:
        loaded = await client.post(f"/v1/books/{book}:load", headers=HEADERS)
        assert loaded.status_code == 200, loaded.text
        row = await _posted_debt(client, book, axis_id)
        mapping = await client.get(f"/v1/books/{book}/mapping", headers=HEADERS)
        assert mapping.status_code == 200, mapping.text

    assert any(
        item["row_key"] == f"План|4|{axis_id}"
        and item["effective_concept"] == "borrowings_lt"
        and item["is_primary"]
        for item in mapping.json()["rows"]
    )
    if current is None:
        assert row["status"] == "computed"
        assert row["value"] == "104"
        assert row["cell_ids"] == ["План!C2", "План!C3"]
    else:
        assert row["status"] == "not_computed"
        assert row["reason"] == "ambiguous_composition"
        assert row["value"] is None
        assert row["cell_ids"] == []
