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
from pathlib import Path

from httpx import ASGITransport, AsyncClient

from finance_analysis.adapters.api.app import create_app
from finance_analysis.adapters.storage.store import LocalStore
from finance_analysis.adapters.storage.trace_pointer import DuckDBTracePointer
from finance_analysis.application.analyses import Analyses, Target
from finance_analysis.application.analyses.evidence import evidence_matrix
from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.keys import report_index_key
from finance_analysis.application.model_types import load_model_types
from finance_analysis.domain.book import Head
from finance_analysis.domain.calculation import (
    fit_object,
    trace_actor_fields,
    view_from_evidence,
)
from finance_analysis.domain.kernel import NotFound
from finance_analysis.domain.model_types import Effective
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
    ratio = next(
        row
        for row in got["rows"]
        if row["metric"] == "llcr" and row["status"] == "computed"
    )
    assert isinstance(ratio["value"], Decimal)
    assert "evidence_status" not in ratio
    assert trace["evidence_status"] != str(ratio["value"])
    assert ("llcr", "llcr@1", "evidence_not_supported") in evidence_matrix()
    assert ("llcr", "llcr@1", "evidence_available") not in evidence_matrix()


async def test_llcr_trace_without_the_new_contract_keeps_the_stub(tmp_path):
    """Без предпочтения новой книги тело прежнее: заглушка evidence_not_supported."""

    app, url, got, book = await _published(tmp_path)
    execution_id = url.rsplit("/", 1)[-1]
    stub = next(
        item for item in got["evidences"] if getattr(item, "metric", None) == "llcr"
    )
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
    ratio = next(
        row
        for row in got["rows"]
        if row["metric"] == "llcr" and row["status"] == "computed"
    )
    assert isinstance(ratio["value"], Decimal)
    assert "evidence_status" not in ratio
    item = next(
        row for row in listed.json()["items"] if row["execution_id"] == execution_id
    )
    assert item["branch_trace"] == body["branch_trace"]
    assert item["evidence_id"] == body["trace"]["evidence_id"]
    assert ("llcr", "llcr@1", "evidence_not_supported") in evidence_matrix()


async def test_application_star_keeps_the_old_trace(tmp_path):
    """Accept: application/* — старое представление, не 406 до обработчика."""

    app, url, got, book = await _published(tmp_path)
    execution_id = url.rsplit("/", 1)[-1]
    stub = next(
        item for item in got["evidences"] if getattr(item, "metric", None) == "llcr"
    )
    async with _http(app) as client:
        response = await client.get(url, headers={"Accept": "application/*"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    assert response.headers.get("vary") == "Accept"
    assert response.json() == _envelope(_ANALYSIS, execution_id, stub, got)
    assert response.json()["trace"]["evidence_id"] != book.evidence_id


async def test_llcr_media_at_q0_is_not_acceptable(tmp_path):
    """q=0 не пропускает книгу и не подменяет её application/json."""

    app, url, _got, _book = await _published(tmp_path)
    async with _http(app) as client:
        response = await client.get(url, headers={"Accept": f"{LLCR_TRACE};q=0"})
    assert response.status_code == 406, response.text
    assert response.headers.get("vary") == "Accept"
    assert "trace" not in response.json()


async def test_no_acceptable_trace_representation_is_406(tmp_path):
    """Оба известных типа с q=0 — ни одного допустимого представления."""

    app, url, _got, _book = await _published(tmp_path)
    async with _http(app) as client:
        response = await client.get(
            url,
            headers={"Accept": f"{LLCR_TRACE};q=0, application/json;q=0"},
        )
    assert response.status_code == 406, response.text
    assert response.headers.get("vary") == "Accept"
    assert "trace" not in response.json()


async def test_not_acceptable_trace_varies_on_accept(tmp_path, monkeypatch):
    """406 этого ресурса тоже Vary: Accept. RFC 9110, поле Vary."""

    async def _missing(*_args, **_kwargs):
        return None

    monkeypatch.setattr(
        "finance_analysis.application.trace_tail.read_llcr_book", _missing
    )
    app, url, got, _book = await _published(tmp_path)
    execution_id = url.rsplit("/", 1)[-1]
    stub = next(
        item for item in got["evidences"] if getattr(item, "metric", None) == "llcr"
    )
    async with _http(app) as client:
        refused = await client.get(url, headers={"Accept": LLCR_TRACE})
        plain = await client.get(url)
    assert refused.status_code == 406, refused.text
    assert refused.headers.get("vary") == "Accept"
    assert plain.status_code == 200, plain.text
    assert plain.json() == _envelope(_ANALYSIS, execution_id, stub, got)


async def test_reconcile_restores_the_llcr_book_when_commit_crashes(tmp_path):
    """Книга пишется до commit. Срыв commit оставляет объект, сверка его поднимает.

    Нет объекта книги — заглушка по-прежнему читается.
    """

    from finance_analysis.application.trace_tail import llcr_book_key, reconcile_traces

    service, analyses, store, pointer, got = await _computed(tmp_path)
    original = pointer.commit

    def crash(_row):
        raise RuntimeError("commit crashed")

    pointer.commit = crash
    await _publish(analyses, got)
    pointer.commit = original
    row = pointer.list_analysis(_ANALYSIS)[0]
    book_key = llcr_book_key(row["object_key"])
    try:
        stored = await store.get(book_key)
    except NotFound:
        stored = b""
    assert stored, "книга должна лежать до commit, иначе сверка её не восстановит"
    report = await reconcile_traces(store, pointer)
    assert row["object_key"] in report["committed"]
    await store.put(
        report_index_key(_JOB, _ANALYSIS),
        json.dumps({"analysis_id": _ANALYSIS, "build_key": "b" * 16}).encode(),
    )
    app = _bind_app(service)
    url = f"/v1/books/{_JOB}/analyses/{_ANALYSIS}/traces/{row['execution_id']}"
    book = next(
        item["evidence"] for item in got["branch_traces"] if item["metric"] == "llcr"
    )
    async with _http(app) as client:
        negotiated = await client.get(url, headers={"Accept": LLCR_TRACE})
        plain = await client.get(url)
    assert negotiated.status_code == 200, negotiated.text
    assert negotiated.json()["trace"]["evidence_id"] == book.evidence_id
    assert plain.status_code == 200, plain.text
    assert plain.json()["trace"]["evidence_status"] == "evidence_not_supported"
    await store.delete_prefix(book_key)
    async with _http(app) as client:
        still = await client.get(url)
        missing = await client.get(url, headers={"Accept": LLCR_TRACE})
    assert still.status_code == 200, still.text
    assert still.json()["trace"]["evidence_status"] == "evidence_not_supported"
    assert missing.status_code == 406, missing.text


async def test_oversize_llcr_book_is_a_companion_failure(tmp_path, monkeypatch):
    """Предел книги — результат спутника: метрика и причина. Заглушка и статус следа прежние."""

    from prometheus_client import REGISTRY

    from finance_analysis.application import trace_tail
    from finance_analysis.domain.calculation import TraceLimitError

    real = trace_tail.fit_object

    def limited(view, envelope, byte_limit):
        if view.get("evidence_status") == "evidence_available":
            raise TraceLimitError()
        return real(view, envelope, byte_limit=byte_limit)

    monkeypatch.setattr(trace_tail, "fit_object", limited)
    service, analyses, store, _pointer, got = await _computed(tmp_path)
    before = (
        REGISTRY.get_sample_value(
            "fas_llcr_book_unavailable_total", {"reason": "over_limit"}
        )
        or 0
    )
    failures = REGISTRY.get_sample_value("fas_trace_write_failures_total") or 0
    records = await _publish(analyses, got)
    after = (
        REGISTRY.get_sample_value(
            "fas_llcr_book_unavailable_total", {"reason": "over_limit"}
        )
        or 0
    )
    assert after == before + 1
    assert (
        REGISTRY.get_sample_value("fas_trace_write_failures_total") or 0
    ) == failures
    llcr = next(item for item in records if item["metric"] == "llcr")
    assert llcr["status"] == "published"
    assert llcr["evidence_complete"] is True
    await store.put(
        report_index_key(_JOB, _ANALYSIS),
        json.dumps({"analysis_id": _ANALYSIS, "build_key": "b" * 16}).encode(),
    )
    app = _bind_app(service)
    url = f"/v1/books/{_JOB}/analyses/{_ANALYSIS}/traces/{llcr['execution_id']}"
    async with _http(app) as client:
        refused = await client.get(url, headers={"Accept": LLCR_TRACE})
        plain = await client.get(url)
    assert refused.status_code == 406, refused.text
    assert refused.json()["reason"] == "over_limit"
    assert refused.headers.get("vary") == "Accept"
    assert plain.status_code == 200, plain.text
    assert plain.json()["trace"]["evidence_status"] == "evidence_not_supported"
    assert plain.json()["trace"]["evidence_id"] != next(
        item["evidence"].evidence_id
        for item in got["branch_traces"]
        if item["metric"] == "llcr"
    )


async def test_problem_json_is_not_a_successful_trace_body(tmp_path):
    """application/problem+json — формат ошибки, не успешный application/json.

    Обычные клиенты (json, application/*, */*, без Accept) получают прежнюю заглушку.
    https://www.rfc-editor.org/rfc/rfc9457
    https://www.rfc-editor.org/rfc/rfc9110#name-content-negotiation
    """

    app, url, got, book = await _published(tmp_path)
    execution_id = url.rsplit("/", 1)[-1]
    stub = next(
        item for item in got["evidences"] if getattr(item, "metric", None) == "llcr"
    )
    expected = _envelope(_ANALYSIS, execution_id, stub, got)
    async with _http(app) as client:
        problem = await client.get(url, headers={"Accept": "application/problem+json"})
        plain = await client.get(url)
        json_accept = await client.get(url, headers={"Accept": "application/json"})
        star = await client.get(url, headers={"Accept": "application/*"})
        wildcard = await client.get(url, headers={"Accept": "*/*"})
    assert problem.status_code != 200
    assert not problem.headers["content-type"].startswith("application/json")
    assert "trace" not in problem.json()
    assert plain.json() == expected
    assert json_accept.json() == expected
    assert star.json() == expected
    assert wildcard.json() == expected
    assert expected["trace"]["evidence_id"] != book.evidence_id


def test_english_api_describes_the_llcr_accept_representation():
    """Английское описание того же Accept и того же списка, что и русское."""

    text = (
        Path(__file__)
        .resolve()
        .parents[2]
        .joinpath("docs/en/api.md")
        .read_text(encoding="utf-8")
    )
    list_bullet = next(
        line
        for line in text.splitlines()
        if line.startswith("- `GET /v1/books/{job_id}/analyses/{analysis_id}/traces` —")
    )
    detail = next(
        line
        for line in text.splitlines()
        if line.startswith(
            "- `GET /v1/books/{job_id}/analyses/{analysis_id}/traces/{execution_id}`"
        )
    )
    assert "only the default representation" in list_bullet
    assert "application/vnd.fas.analysis-trace.llcr+json" in detail
    assert "evidence_not_supported" in detail


def test_trace_list_documents_only_the_default_representation():
    """Список описывает заглушку. Нового поля в теле списка нет."""

    text = (
        Path(__file__)
        .resolve()
        .parents[2]
        .joinpath("docs/ru/api.md")
        .read_text(encoding="utf-8")
    )
    list_bullet = next(
        line
        for line in text.splitlines()
        if line.startswith("- `GET /v1/books/{job_id}/analyses/{analysis_id}/traces` —")
    )
    assert "только представление по умолчанию" in list_bullet


def _envelope(analysis_id: str, execution_id: str, evidence, got: dict) -> dict:
    """Ответ analysis-trace таким, каким его пишет публикация следа."""

    subjects = Settings(_env_file=None).service_subjects
    view = view_from_evidence(evidence)
    view["execution_source"] = "ratios"
    fields = trace_actor_fields(
        None, got["bindings"], None, subjects, evidence=evidence
    )
    for key in (
        "actor_type",
        "actor_id",
        "confirmation_kind",
        "binding_key",
        "state_seq",
        "inputs",
    ):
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
    branch = (
        "complete"
        if trace.get("branch_id") and trace.get("actual_inputs")
        else "incomplete"
    )
    return {
        "analysis_id": analysis_id,
        "execution_id": execution_id,
        "branch_trace": branch,
        "trace": trace,
    }


def _http(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://fas")


async def _computed(tmp_path):
    periods, facts, bindings = _series()

    class _Guard:
        async def read_all(self, _job_id):
            return []

    class _Glossary:
        async def profile_body(self, _profile_id):
            return {}

    class _Service:
        async def dataset_rows(self, _job_id, _head, dataset):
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
    analyses = Analyses(service, service)
    service.analyses = analyses
    got = await analyses.compute_metrics(
        "job",
        Target(head=head, build="build", manifest={}, fresh=True),
        ["llcr"],
    )
    return service, analyses, store, pointer, got


async def _publish(analyses, got):
    return await analyses._publish_traces(
        _ANALYSIS,
        got.get("evidences") or [],
        execution_source="ratios",
        bindings=got.get("bindings"),
        branch_traces=got.get("branch_traces"),
    )


def _bind_app(service):
    class _Support:
        async def rate_limit(self, _who):
            return None

        @asynccontextmanager
        async def user_inflight(self, _who):
            yield

    return create_app(service.settings, service=service, support=_Support())


async def _published(tmp_path):
    service, analyses, store, _pointer, got = await _computed(tmp_path)
    await _publish(analyses, got)
    await store.put(
        report_index_key(_JOB, _ANALYSIS),
        json.dumps({"analysis_id": _ANALYSIS, "build_key": "b" * 16}).encode(),
    )
    app = _bind_app(service)
    async with _http(app) as client:
        listed = await client.get(f"/v1/books/{_JOB}/analyses/{_ANALYSIS}/traces")
    assert listed.status_code == 200, listed.text
    execution_id = listed.json()["items"][0]["execution_id"]
    url = f"/v1/books/{_JOB}/analyses/{_ANALYSIS}/traces/{execution_id}"
    book = next(
        item["evidence"] for item in got["branch_traces"] if item["metric"] == "llcr"
    )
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
