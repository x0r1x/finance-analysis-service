"""Медленный embed и падающий rerank не останавливают загрузку."""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from finance_analysis.adapters.ml.http import HttpEmbed, HttpRerank
from finance_analysis.adapters.ml.resilience import (
    CircuitBreaker,
    Endpoint,
    RetryBudget,
)
from finance_analysis.adapters.storage.parquet_io import PyarrowParquet
from finance_analysis.adapters.storage.store import open_storage
from finance_analysis.adapters.vector.numpy_index import NumpyIndex
from finance_analysis.adapters.wren.query import WrenQuery
from finance_analysis.application.ports import Models
from finance_analysis.application.service import FasService
from finance_analysis.domain.book import Actor
from tests.books import job_id

pytestmark = pytest.mark.asyncio
RVI = job_id("rvi")


async def _service(settings, redis_runtime, builder, models: Models) -> FasService:
    store = await open_storage(settings)
    return FasService(
        settings, store, PyarrowParquet(), builder, WrenQuery(settings), redis_runtime, models=models, vector_index=NumpyIndex()
    )


async def test_slow_embed_and_failing_rerank_still_load(settings, redis_runtime, builder):
    """S5: embed отвечает дольше таймаута, rerank падает. Загрузка идёт, цепи размыкаются, latency ограничена."""

    calls = {"embed": 0, "rerank": 0}

    async def slow_embed(request):
        calls["embed"] += 1
        await asyncio.sleep(1.0)
        return httpx.Response(200, json={"data": []})

    def broken_rerank(request):
        calls["rerank"] += 1
        return httpx.Response(503)

    budget = RetryBudget(60)

    def endpoint(stage, handler, timeout):
        breaker = CircuitBreaker(stage, failures=2, window_sec=30, open_sec=30)
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return Endpoint(stage, "http://m", concurrency=2, timeout=timeout, breaker=breaker, retries=1, budget=budget, client=client)

    embed = HttpEmbed(endpoint("embed", slow_embed, 0.2), "e")
    rerank = HttpRerank(endpoint("rerank", broken_rerank, 0.2), "r", "cohere")
    service = await _service(settings, redis_runtime, builder, Models(embed=embed, rerank=rerank))
    started = time.monotonic()
    await service.perform_load(RVI, actor=Actor(), fence=1)
    elapsed = time.monotonic() - started
    await service.settle()
    head = (await service._read_head(RVI))[0]
    bindings = await service._dataset_rows(RVI, head, "bindings")
    degraded = {item["stage"] for row in bindings for item in json.loads(row["evidence_json"]).get("degraded") or []}
    assert {"embed", "rerank"} <= degraded
    assert service.model_states() == {"embed": "open", "rerank": "open", "clm": "absent", "llm": "absent"}
    assert calls["embed"] <= 2 and calls["rerank"] <= 4
    assert elapsed < 30
    ready = await service.ready()
    assert ready["status"] == "ok" and ready["models"]["embed"] == "open"
