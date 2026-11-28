"""Публикация книги LLCR как согласованного представления того же следа анализа.

Старое тело GET остаётся заглушкой evidence_not_supported. Полная книга — только
явный запрос этого представления. Число коэффициента статус улики не везёт.
Фикстура — ответ analysis-trace, не книга Packt.

Согласование содержимого одного ресурса:
https://www.rfc-editor.org/rfc/rfc9110#name-content-negotiation
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal

from httpx import ASGITransport, AsyncClient

from finance_analysis.adapters.api.app import create_app
from finance_analysis.adapters.storage.store import LocalStore
from finance_analysis.adapters.storage.trace_pointer import DuckDBTracePointer
from finance_analysis.application.analyses import Analyses, Target, evidence_matrix
from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.keys import report_index_key
from finance_analysis.application.model_types import load_model_types
from finance_analysis.domain.actor import trace_actor_fields
from finance_analysis.domain.book import Head
from finance_analysis.domain.errors import NotFound
from finance_analysis.domain.model_type import Effective
from finance_analysis.domain.trace_limit import fit_object, view_from_evidence
from finance_analysis.settings import Settings

# Явный media type этого представления. */* и application/json его не выбирают.
LLCR_TRACE = "application/vnd.fas.analysis-trace.llcr+json"
_ANALYSIS = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
_JOB = "ab" * 32


async def test_llcr_trace_publication_matches_the_chosen_contract(tmp_path):
    """Accept с предпочтением книги отдаёт её как тело того же analysis-trace."""

    app, url, got, book = await _published(tmp_path)
    execution_id = url.rsplit("/", 1)[-1]
    expected = _envelope(_ANALYSIS, execution_id, book, got)
    async with _http(app) as client:
        negotiated = await client.get(url, headers={"Accept": LLCR_TRACE})
        also = await client.get(
            url,
            headers={"Accept": f"{LLCR_TRACE}, application/json;q=0.1"},
        )
    assert negotiated.status_code == 200, negotiated.text
    assert negotiated.headers["content-type"].startswith(LLCR_TRACE)
    assert negotiated.headers.get("vary") == "Accept"
    assert negotiated.json() == expected
    assert also.json() == expected
    trace = expected["trace"]
    assert trace["evidence_status"] == "evidence_available"
    assert trace["metric"] == "llcr"
    assert trace["evidence_id"] == book.evidence_id
    assert "debt_service" in trace["actual_inputs"]
    counted = next(item for item in trace["periods"] if item["status"] == "computed")
    assert counted["numerator"] and counted["denominator"]
    assert counted["steps"][0]["operation"] == "npv"
    assert any(
        item["concept"] == "debt_service" and item["operand"] == "horizon_boundary"
        for item in trace["fact_uses"]
    )
    ratio = next(row for row in got["rows"] if row["metric"] == "llcr" and row["status"] == "computed")
    assert isinstance(ratio["value"], Decimal)
    assert "evidence_status" not in ratio
    assert trace["evidence_status"] != str(ratio["value"])
    assert ("llcr", "llcr@1", "evidence_not_supported") in evidence_matrix()
    assert ("llcr", "llcr@1", "evidence_available") not in evidence_matrix()


async def test_llcr_trace_without_the_new_contract_keeps_the_stub(tmp_path):
    """Без предпочтения новой книги тело прежнее: заглушка evidence_not_supported."""

    app, url, got, book = await _published(tmp_path)
    execution_id = url.rsplit("/", 1)[-1]
    stub = next(item for item in got["evidences"] if getattr(item, "metric", None) == "llcr")
    expected = _envelope(_ANALYSIS, execution_id, stub, got)
    async with _http(app) as client:
        plain = await client.get(url)
        json_accept = await client.get(url, headers={"Accept": "application/json"})
        wildcard = await client.get(url, headers={"Accept": "*/*"})
        tied = await client.get(
            url,
            headers={"Accept": f"application/json, {LLCR_TRACE}"},
        )
        listed = await client.get(url.rsplit("/", 1)[0])
    assert plain.status_code == 200, plain.text
    assert plain.headers["content-type"].startswith("application/json")
    body = plain.json()
    assert body == expected
    assert json_accept.json() == body
    assert wildcard.json() == body
    assert tied.json() == body
    assert body["trace"]["evidence_status"] == "evidence_not_supported"
    assert body["trace"]["execution_status"] == "not_run"
    assert body["trace"]["fact_uses"] == []
    assert body["trace"]["periods"] == []
    assert body["trace"]["evidence_id"] != book.evidence_id
    ratio = next(row for row in got["rows"] if row["metric"] == "llcr" and row["status"] == "computed")
    assert isinstance(ratio["value"], Decimal)
    assert "evidence_status" not in ratio
    item = next(row for row in listed.json()["items"] if row["execution_id"] == execution_id)
    assert item["branch_trace"] == body["branch_trace"]
    assert item["evidence_id"] == body["trace"]["evidence_id"]
    assert ("llcr", "llcr@1", "evidence_not_supported") in evidence_matrix()


def _envelope(analysis_id: str, execution_id: str, evidence, got: dict) -> dict:
    """Ответ analysis-trace таким, каким его пишет публикация следа."""

    subjects = Settings(_env_file=None).service_subjects
    view = view_from_evidence(evidence)
    view["execution_source"] = "ratios"
    fields = trace_actor_fields(None, got["bindings"], None, subjects, evidence=evidence)
    for key in ("actor_type", "actor_id", "confirmation_kind", "binding_key", "state_seq", "inputs"):
        if key in fields:
            view[key] = fields[key]
    dropped = list(view.pop("dropped_cells", []))
    raw = fit_object(
        view,
        {
            "analysis_id": analysis_id,
            "execution_id": execution_id,
            "dropped_cells": dropped,
        },
    )
    trace = json.loads(raw)["trace"]
    branch = "complete" if trace.get("branch_id") and trace.get("actual_inputs") else "incomplete"
    return {
        "analysis_id": analysis_id,
        "execution_id": execution_id,
        "branch_trace": branch,
        "trace": trace,
    }


def _http(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://fas")


async def _published(tmp_path):
    periods, facts, bindings = _series()

    class _Guard:
        async def read_all(self, _job_id):
            return []

    class _Glossary:
        async def profile_body(self, _profile_id):
            return {}

    class _Service:
        async def _dataset_rows(self, _job_id, _head, dataset):
            if dataset == "bindings":
                return bindings
            if dataset == "fact_observation":
                return facts
            if dataset == "dim_period":
                return periods
            if dataset in {"dim_row", "period_semantics", "graph_links"}:
                return []
            raise NotFound(dataset)

        async def resolve_model_type(self, _job_id, _head):
            return Effective(
                ("project_finance",),
                "project_finance",
                "confirmed",
                None,
                1,
                None,
                1.0,
                {"project_finance": 1.0},
                (),
            )

    store = LocalStore(tmp_path / "objects")
    pointer = DuckDBTracePointer(tmp_path / "pointers.duckdb")
    service = _Service()
    service.model_types = load_model_types()
    service.catalog = load_catalog()
    service.financial_catalog = None
    service.guard = _Guard()
    service.glossary = _Glossary()
    service.store = store
    service.trace_pointer = pointer
    service.trace_retainer = None
    service.settings = Settings(_env_file=None)
    head = Head(build_key="build", state_seq=1, derive_key="derive", versions={})
    analyses = Analyses(service)
    service.analyses = analyses
    got = await analyses.compute_metrics(
        "job",
        Target(head=head, build="build", manifest={}, fresh=True),
        ["llcr"],
    )
    await analyses._publish_traces(
        _ANALYSIS,
        got.get("evidences") or [],
        execution_source="ratios",
        bindings=got.get("bindings"),
        branch_traces=got.get("branch_traces"),
    )
    await store.put(
        report_index_key(_JOB, _ANALYSIS),
        json.dumps({"analysis_id": _ANALYSIS, "build_key": "b" * 16}).encode(),
    )

    class _Support:
        async def rate_limit(self, _who):
            return None

        @asynccontextmanager
        async def user_inflight(self, _who):
            yield

    app = create_app(service.settings, service=service, support=_Support())
    async with _http(app) as client:
        listed = await client.get(f"/v1/books/{_JOB}/analyses/{_ANALYSIS}/traces")
    assert listed.status_code == 200, listed.text
    execution_id = listed.json()["items"][0]["execution_id"]
    url = f"/v1/books/{_JOB}/analyses/{_ANALYSIS}/traces/{execution_id}"
    book = next(item["evidence"] for item in got["branch_traces"] if item["metric"] == "llcr")
    return app, url, got, book


def _series():
    """Синтетический ряд. Это не книга Packt."""

    periods = [
        {
            "axis_id": "Debt!r3",
            "timeline_id": "Debt!r3",
            "period_id": str(year),
            "period_index": index,
            "period_key_base": str(year),
            "grain": "year",
            "period_start": date(year, 1, 1),
            "period_end": date(year, 12, 31),
        }
        for index, year in enumerate((2025, 2026, 2027))
    ]
    facts = (
        _facts("cfads", periods, ["80", "90", "70"])
        + _facts("debt", periods, ["-30", "-30", "0"])
        + _facts("balance", periods, ["200", "170", "140"])
        + _facts("rate", periods, ["0.05", "0.05", "0.05"])
    )
    bindings = [
        _bind("cfads", "cfads"),
        _bind("debt_outstanding", "balance"),
        _bind("discount_rate", "rate"),
        _bind("debt_service", "debt", "bk-debt"),
    ]
    return periods, facts, bindings


def _bind(concept: str, row_key: str, binding_key: str | None = None) -> dict:
    return {
        "status": "bound",
        "is_primary": True,
        "effective_concept": concept,
        "row_key": row_key,
        "binding_key": binding_key or row_key,
        "source": "inferred",
    }


def _facts(row_key: str, periods: list[dict], values: list[str]) -> list[dict]:
    return [
        {
            "row_key": row_key,
            "axis_id": period["axis_id"],
            "period_id": period["period_id"],
            "normalized_value": Decimal(value),
        }
        for period, value in zip(periods, values, strict=True)
    ]
