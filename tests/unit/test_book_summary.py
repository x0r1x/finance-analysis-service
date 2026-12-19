"""Сводка книги: etag, один GET, предупреждение и живой статус."""

from __future__ import annotations

import json

import httpx

from finance_analysis.adapters.builder.fixture import FixtureBuilder
from finance_analysis.adapters.builder.http import HttpBuilder
from finance_analysis.domain.book import NotModified, ReportNotReady
from finance_analysis.settings import Settings
from tests.books import BUILDER_ROOT, job_id
from tests.conftest import JOB


async def test_fixture_summary_etag_head_and_rebuild():
    builder = FixtureBuilder(BUILDER_ROOT)
    first = await builder.summary(JOB, None)
    assert builder.calls == [("GET", "/summary")]
    assert first.etag.startswith('"summary-2:')
    assert first.status == "succeeded"
    again = await builder.summary(JOB, first.etag)
    assert isinstance(again, NotModified)
    assert again.etag == first.etag
    assert builder.calls[-1] == ("GET", "/summary")
    head = await builder.head_summary(JOB, first.etag)
    assert isinstance(head, NotModified)
    assert head.etag == first.etag
    assert not hasattr(head, "warnings")
    builder.rebuilding.add(JOB)
    blocked = await builder.summary(JOB, None)
    assert isinstance(blocked, ReportNotReady)
    assert blocked.as_dict() == {"error": "report_not_ready"}
    blocked_head = await builder.head_summary(JOB, first.etag)
    assert isinstance(blocked_head, ReportNotReady)


async def test_http_summary_is_one_get():
    calls: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        match = request.headers.get("if-none-match")
        calls.append((request.method, match))
        if request.method == "HEAD":
            return httpx.Response(304, headers={"etag": '"summary-2:abc"'})
        if match == '"summary-2:abc"':
            return httpx.Response(304, headers={"etag": '"summary-2:abc"'})
        return httpx.Response(
            200,
            headers={"etag": '"summary-2:abc"'},
            json={
                "status": "succeeded",
                "context_schema_version": "1.14.0",
                "graph_schema_version": "1.7.0",
                "warnings": [],
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    builder = HttpBuilder(Settings(BUILDER_BASE_URL="http://builder"), client=client)
    loaded = await builder.summary(JOB, None)
    assert [item[0] for item in calls] == ["GET"]
    assert loaded.etag == '"summary-2:abc"'
    cached = await builder.summary(JOB, loaded.etag)
    assert isinstance(cached, NotModified)
    assert calls[-1] == ("GET", '"summary-2:abc"')
    head = await builder.head_summary(JOB, loaded.etag)
    assert isinstance(head, NotModified)
    assert calls[-1][0] == "HEAD"


def test_captured_summary_matches_the_publication():
    from tests.fixtures.builder.build_summary import build_summary

    for alias in ("packt", "rvi"):
        folder = BUILDER_ROOT / job_id(alias)
        context = json.loads((folder / "context.json").read_text(encoding="utf-8"))
        graph = json.loads((folder / "graph.json").read_text(encoding="utf-8"))
        stored = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        assert stored == build_summary(context, graph)
        assert stored["warnings"] == context["warnings"]
        assert (
            stored["missing_cached_values"]
            == context["workbook"]["missing_cached_values"]
        )
    packt = json.loads(
        (BUILDER_ROOT / JOB / "summary.json").read_text(encoding="utf-8")
    )
    rvi = json.loads(
        (BUILDER_ROOT / job_id("rvi") / "summary.json").read_text(encoding="utf-8")
    )
    assert packt["warnings"] == []
    assert packt["missing_cached_values"] == 0
    assert rvi["missing_cached_values"] == 20
    assert "missing cached values" in rvi["warnings"][0]


async def _load(settings, redis_runtime, builder, job: str):
    from finance_analysis.adapters.storage.parquet_io import PyarrowParquet
    from finance_analysis.adapters.storage.store import open_storage
    from finance_analysis.adapters.wren.query import WrenQuery
    from finance_analysis.application.service import FasService
    from finance_analysis.domain.book import Actor

    store = await open_storage(settings)
    service = FasService(
        settings, store, PyarrowParquet(), builder, WrenQuery(settings), redis_runtime
    )
    await service.perform_load(job, actor=Actor(), fence=1)
    return await service.book_view(job, Actor(), wait_sec=5)


def _builder_messages(view) -> list[dict]:
    return [item for item in view.body["warnings"] if item["code"] == "builder_warning"]


async def test_summary_warning_reaches_the_book(settings, redis_runtime):
    rvi = job_id("rvi")
    view = await _load(settings, redis_runtime, FixtureBuilder(BUILDER_ROOT), rvi)
    messages = _builder_messages(view)
    assert len(messages) == 1
    assert messages[0]["params"]["message"].startswith(
        "20 formula cell(s) missing cached values"
    )
    assert "missing_cached_values" not in view.body


async def test_truncated_warning_list_still_loads(settings, redis_runtime):
    rvi = job_id("rvi")
    builder = FixtureBuilder(BUILDER_ROOT)
    builder.warnings_override[rvi] = [
        f"Unparsed formula at PF Model!A{index}" for index in range(1, 51)
    ]
    view = await _load(settings, redis_runtime, builder, rvi)
    messages = _builder_messages(view)
    assert len(messages) == 50
    assert all("cached values" not in item["params"]["message"] for item in messages)
    raw = json.loads((BUILDER_ROOT / rvi / "summary.json").read_text(encoding="utf-8"))
    assert raw["missing_cached_values"] > 0


async def test_cached_count_without_text_does_not_warn(settings, redis_runtime):
    rvi = job_id("rvi")
    builder = FixtureBuilder(BUILDER_ROOT)
    builder.warnings_override[rvi] = []
    view = await _load(settings, redis_runtime, builder, rvi)
    assert _builder_messages(view) == []
    raw = json.loads((BUILDER_ROOT / rvi / "summary.json").read_text(encoding="utf-8"))
    assert raw["missing_cached_values"] == 20


async def test_running_status_is_not_a_cached_etag(settings, redis_runtime):
    from finance_analysis.adapters.storage.parquet_io import PyarrowParquet
    from finance_analysis.adapters.storage.store import open_storage
    from finance_analysis.adapters.wren.query import WrenQuery
    from finance_analysis.application.service import FasService
    from finance_analysis.domain.book import Actor

    store = await open_storage(settings)
    builder = FixtureBuilder(BUILDER_ROOT)
    service = FasService(
        settings, store, PyarrowParquet(), builder, WrenQuery(settings), redis_runtime
    )
    actor = Actor()
    head = await service.perform_load(JOB, actor=actor, fence=1)
    etag = (await service.books.manifest(JOB, head.build_key))["builder_ref"][
        "summary_etag"
    ]
    builder.calls.clear()
    builder.status_override[JOB] = "running"
    view = await service.book_view(JOB, actor, wait_sec=30)
    assert view.body["loaded"] is True
    assert view.body["is_latest"] is None
    assert {"code": "freshness_unknown", "params": {}} in view.body["warnings"]
    assert view.body["build_key"] == head.build_key
    assert (await service.books.manifest(JOB, head.build_key))["builder_ref"][
        "summary_etag"
    ] == etag
    assert builder.calls == [("GET", "/summary")]
    fresh = FixtureBuilder(BUILDER_ROOT)
    fresh.rebuilding.add(job_id("rvi"))
    other = FasService(
        settings, store, PyarrowParquet(), fresh, WrenQuery(settings), redis_runtime
    )
    blocked = await other.book_view(job_id("rvi"), actor, wait_sec=5)
    assert blocked.body["loaded"] is False
    assert blocked.body["is_latest"] is None
    assert {"code": "freshness_unknown", "params": {}} in blocked.body["warnings"]
