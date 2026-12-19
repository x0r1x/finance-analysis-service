"""Проверка опубликованных привязок на синтетической публикации FCB."""

import json

import pytest

from finance_analysis.adapters.api.app import create_app
from finance_analysis.application.ports import Models
from finance_analysis.domain.book import Actor
from finance_analysis.domain.kernel import ModelDegraded
from tests.conftest import JOB
from tests.contract.conftest import _client, _service
from tests.models import FakeClm, FakeEmbed, FakeRerank

LABELS = (
    "Расчётный поток сегмента",
    "Unclassified tranche",
    "Погашение основного долга",
)


@pytest.fixture
def publication(tmp_path, builder):
    folder = tmp_path / JOB
    folder.mkdir()
    axis = "Plan!r1"
    rows = [
        {
            "row_key": f"Plan|{i}|{axis}",
            "sheet": "Plan",
            "row": i,
            "kind": "fact",
            "label": label,
            "unit": "money",
            "cells": [],
            "series": [
                {"axis_id": axis, "values": [str(i)], "value_statuses": ["cached"]}
            ],
        }
        for i, label in enumerate(LABELS, 2)
    ]
    context = {
        "schema_version": "1.15.0",
        "axes": [
            {
                "id": axis,
                "timeline_id": axis,
                "sheet": "Plan",
                "grain": "year",
                "periods": [
                    {"col": 3, "period_key": "2027", "text": "2027", "index": 0}
                ],
            }
        ],
        "blocks": [
            {
                "block_id": axis,
                "sheet": "Plan",
                "kind": "timeline",
                "label_col": 1,
                "rows": rows,
            }
        ],
    }
    (folder / "context.json").write_text(json.dumps(context), encoding="utf-8")
    (folder / "graph.json").write_text(
        '{"schema_version":"1.7.0","links":[]}', encoding="utf-8"
    )
    builder.root = tmp_path
    return builder


async def load(service):
    head = await service.perform_load(JOB, actor=Actor(), fence=1)
    await service.settle()
    rows = await service.books.dataset_rows(JOB, head, "dim_row")
    labels = {r["binding_key"]: r["label"] for r in rows}
    bindings = await service.books.dataset_rows(JOB, head, "bindings")
    assert len(bindings) == len(labels) == len(LABELS)
    return {
        labels[b["binding_key"]]: (b, json.loads(b["evidence_json"])) for b in bindings
    }


async def resolve(service, settings, redis_runtime):
    app = create_app(settings, service=service, support=redis_runtime)
    async with _client(app) as client:
        response = await client.post("/v1/glossary:resolve", json={"label": LABELS[0]})
    assert response.status_code == 200, response.text
    result = response.json()["results"][0]
    assert result["stages"] == ["lexical", "model"]
    return result


async def test_load_preserves_shared_and_row_specific_errors(
    settings, redis_runtime, publication
):
    class PartialRank(FakeRerank):
        async def rerank(self, query, documents, *, deadline, top_n):
            if LABELS[0] in query:
                raise ModelDegraded("rerank", "timeout")
            return [(0, 0.9), (1, 0.5)]

    models = Models(embed=FakeEmbed(fail=True), rerank=PartialRank(), clm=FakeClm())
    service = await _service(settings, redis_runtime, publication, models)
    bindings = await load(service)
    (missing, failed), (_, ranked), (lexical, exact) = (
        bindings[label] for label in LABELS
    )
    assert missing["status"] == "unknown" and missing["concept"] is None
    assert failed["nil"] == "no_candidates" and failed["candidates"] == []
    assert ranked["degraded"] == [{"stage": "embed", "reason": "timeout"}]
    assert failed["degraded"] == [
        *ranked["degraded"],
        {"stage": "rerank", "reason": "timeout"},
    ]
    assert ranked["candidates"][0]["rerank_rank"] == 1
    assert lexical["concept"] == "principal" and not exact.get("degraded")
    result = await resolve(service, settings, redis_runtime)
    assert result["match"] is None and result["candidates"] == []
    assert models.clm.calls == 0


async def test_published_budget_and_resolve_with_valid_ties(
    settings, redis_runtime, publication
):
    class EqualEmbed(FakeEmbed):
        async def embed(self, texts, *, deadline):
            return [[1.0, 0.0] for _ in texts]

    class Recorded(FakeClm):
        async def choose(self, state, questions, *, deadline):
            self.state = state
            return await super().choose(state, questions, deadline=deadline)

    settings = settings.model_copy(
        update={"clm_max_calls_per_book": 1, "recall_top_k": 2}
    )
    models = Models(embed=EqualEmbed(), clm=Recorded())
    service = await _service(settings, redis_runtime, publication, models)
    bindings = await load(service)
    for label in LABELS[:2]:
        _, evidence = bindings[label]
        sent = label in models.clm.state
        assert bool(evidence["clm_choice"]) == sent
        assert evidence["degraded"] == (
            [] if sent else [{"stage": "clm", "reason": "budget"}]
        )
    result = await resolve(service, settings, redis_runtime)
    assert len(result["candidates"]) == 2 and models.clm.calls == 1
    assert all(c["clm_prob"] is None for c in result["candidates"])
