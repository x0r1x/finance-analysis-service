"""Решение по книге пишет example и signal и не теряет непривязанные строки."""

from __future__ import annotations

import json

import pytest

from finance_analysis.adapters.storage.parquet_io import PyarrowParquet
from finance_analysis.adapters.storage.store import open_storage
from finance_analysis.adapters.vector.numpy_index import NumpyIndex
from finance_analysis.adapters.wren.query import WrenQuery
from finance_analysis.application.ports import Models
from finance_analysis.application.service import FasService
from finance_analysis.domain.book import Actor
from tests.books import job_id
from tests.models import FakeClm, FakeEmbed, FakeRerank

pytestmark = pytest.mark.asyncio
RVI = job_id("rvi")


async def _service(settings, redis_runtime, builder, models: Models) -> FasService:
    store = await open_storage(settings)
    return FasService(
        settings, store, PyarrowParquet(), builder, WrenQuery(settings), redis_runtime, models=models, vector_index=NumpyIndex()
    )


async def test_models_add_candidates_and_decisions_feed_learning(settings, redis_runtime, builder):
    service = await _service(settings, redis_runtime, builder, Models(embed=FakeEmbed(), rerank=FakeRerank(), clm=FakeClm()))
    await service.perform_load(RVI, actor=Actor(), fence=1)
    await service.settle()
    head = (await service._read_head(RVI))[0]
    bindings = await service._dataset_rows(RVI, head, "bindings")
    rows = await service._dataset_rows(RVI, head, "dim_row")
    assert len(bindings) == sum(1 for row in rows if row["kind"] == "fact")
    with_candidates = [row for row in bindings if json.loads(row["evidence_json"]).get("candidates")]
    assert with_candidates, "у строк без точной метки есть кандидаты моделей"
    lexical = next(row for row in bindings if row["label_path_text"].endswith(" › CFADS"))
    assert json.loads(lexical["evidence_json"])["label"]["id"].startswith("cfads/")
    questions = await service.questions_view(RVI, Actor(), wait_sec=5)
    for item in questions["questions"]:
        if item["kind"] != "concept":
            continue
        assert item["subject"] in service.catalog.ids
        assert all("binding_key" in cand for cand in item["candidates"])

    target = next(row for row in rows if row["label"] == "Total debt service" and row["kind"] == "fact")
    posted = await service.submit_decisions(
        RVI, {"decisions": [{"kind": "concept.set", "target": target["binding_key"], "value": "debt_service"}]}, Actor(user_id="u1"), wait_sec=60
    )
    assert posted["results"][0]["status"] == "accepted", posted
    await service.settle()
    examples = await service.examples.active()
    assert [(row["binding_key"], row["concept"]) for row in examples] == [(target["binding_key"], "debt_service")]
    signals = await service.learning.signals.rows()
    assert any(row["kind"] in {"human.confirmed", "human.corrected"} and row["concept"] == "debt_service" for row in signals)
    unmapped = await service.learning.unmapped.rows()
    assert unmapped and all(row["job_id"] == RVI for row in unmapped)
