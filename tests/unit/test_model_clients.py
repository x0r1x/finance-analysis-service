"""Клиенты моделей: диалекты, строгая валидация, bulkhead, circuit breaker, дедлайн, бюджет повторов (§4.13.4, §10.3)."""

import asyncio
import json
import time

import httpx
import pytest
from pydantic import ValidationError

from finance_analysis.adapters.ml import build_models, close_models
from finance_analysis.adapters.ml.decision.client import HttpClm
from finance_analysis.adapters.ml.embed.client import HttpEmbed
from finance_analysis.adapters.ml.reranker.client import HttpRerank
from finance_analysis.adapters.ml.transport import CircuitBreaker, Endpoint, RetryBudget
from finance_analysis.adapters.ml.transport.metrics import MODEL_CALLS
from finance_analysis.domain.kernel import Deadline, ModelDegraded
from finance_analysis.settings import Settings


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _endpoint(
    handler,
    *,
    retries=0,
    budget=None,
    clock=None,
    concurrency=4,
    timeout=2.0,
    failures=3,
) -> Endpoint:
    breaker = CircuitBreaker(
        "m", failures=failures, window_sec=30, open_sec=30, clock=clock or Clock()
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return Endpoint(
        "m",
        "http://model",
        concurrency=concurrency,
        timeout=timeout,
        breaker=breaker,
        retries=retries,
        budget=budget,
        client=client,
    )


async def test_rerank_dialects_normalize_to_index_score():
    def cohere(request):
        assert request.url.path == "/v1/rerank"
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": 1, "relevance_score": 0.9},
                    {"index": 0, "relevance_score": 0.2},
                ]
            },
        )

    def tei(request):
        assert request.url.path == "/rerank"
        assert json.loads(request.content)["texts"] == ["a", "b"]
        return httpx.Response(
            200, json=[{"index": 0, "score": 0.1}, {"index": 1, "score": 0.7}]
        )

    deadline = Deadline.after_ms(1000)
    assert await HttpRerank(_endpoint(cohere), "r", "cohere").rerank(
        "q", ["a", "b"], deadline=deadline, top_n=5
    ) == [(1, 0.9), (0, 0.2)]
    assert await HttpRerank(_endpoint(tei), "r", "tei").rerank(
        "q", ["a", "b"], deadline=deadline, top_n=1
    ) == [(1, 0.7)]


@pytest.mark.parametrize("embed_mode", [None, "x-api-key", "bearer"])
@pytest.mark.parametrize("dialect", ["cohere", "tei"])
@pytest.mark.parametrize(
    ("embed_key", "rerank_key"),
    [
        (None, None),
        ("embed-test", None),
        (None, "rerank-test"),
        ("embed-test", "rerank-test"),
        ("", ""),
    ],
    ids=["unset", "embed-only", "rerank-only", "both", "empty"],
)
async def test_build_models_sends_only_its_own_key(
    monkeypatch, dialect, embed_mode, embed_key, rerank_key
):
    for stage in ("embed", "rerank", "clm", "llm"):
        monkeypatch.setenv(f"{stage.upper()}_BASE_URL", f"https://{stage}.invalid")
        monkeypatch.setenv(f"{stage.upper()}_MODEL", stage)
    monkeypatch.setenv("RERANK_DIALECT", dialect)
    for name, value in {
        "EMBED_AUTH_MODE": embed_mode,
        "EMBED_API_KEY": embed_key,
        "RERANK_API_KEY": rerank_key,
        "CLM_API_KEY": "clm-test",
        "LLM_API_KEY": "llm-test",
    }.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    rerank_response = (
        {"results": [{"index": 0, "relevance_score": 0.9}]}
        if dialect == "cohere"
        else [{"index": 0, "score": 0.9}]
    )
    responses = {
        ("embed.invalid", "/v1/embeddings"): {
            "data": [{"index": 0, "embedding": [0.5]}]
        },
        (
            "rerank.invalid",
            "/v1/rerank" if dialect == "cohere" else "/rerank",
        ): rerank_response,
        ("clm.invalid", "/"): {"answers": {"concept": {"choice": "cfads"}}},
        ("llm.invalid", "/v1/chat/completions"): {
            "choices": [{"message": {"content": "ok"}}]
        },
    }
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=responses[request.url.host, request.url.path])

    async_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: async_client(transport=httpx.MockTransport(handler), **kwargs),
    )

    models = build_models(Settings(_env_file=None))
    try:
        deadline = Deadline.after_ms(5000)
        await models.embed.embed(["a"], deadline=deadline)
        await models.rerank.rerank("q", ["a"], deadline=deadline, top_n=1)
        await models.clm.choose(
            "s", {"concept": {"criteria": {"cfads": "", "none": ""}}}, deadline=deadline
        )
        await models.llm.complete(
            [{"role": "user", "content": "test"}], deadline=deadline
        )
    finally:
        await close_models(models)

    embed_headers = (embed_key or None, None)
    if embed_mode == "bearer" and embed_key:
        embed_headers = (None, f"Bearer {embed_key}")
    assert [
        (r.url.host, r.headers.get("X-API-Key"), r.headers.get("Authorization"))
        for r in requests
    ] == [
        ("embed.invalid", *embed_headers),
        ("rerank.invalid", rerank_key or None, None),
        ("clm.invalid", None, "Bearer clm-test"),
        ("llm.invalid", None, "Bearer llm-test"),
    ]


def test_unknown_embed_auth_mode_is_rejected(monkeypatch):
    monkeypatch.setenv("EMBED_AUTH_MODE", "both")
    with pytest.raises(ValidationError, match="EMBED_AUTH_MODE"):
        Settings(_env_file=None)


async def test_embed_and_clm_reject_off_schema_answers():
    embed = HttpEmbed(
        _endpoint(
            lambda r: httpx.Response(
                200, json={"data": [{"index": 0, "embedding": "x"}]}
            )
        ),
        "e",
    )
    with pytest.raises(ModelDegraded) as caught:
        await embed.embed(["a"], deadline=Deadline.after_ms(1000))
    assert caught.value.reason == "schema"

    question = {"concept": {"type": "choice", "criteria": {"cfads": "", "none": ""}}}
    clm = HttpClm(
        _endpoint(
            lambda r: httpx.Response(
                200,
                json={
                    "answers": {"concept": {"choice": "ebitda", "probabilities": {}}}
                },
            )
        ),
        "c",
    )
    with pytest.raises(ModelDegraded):
        await clm.choose("s", question, deadline=Deadline.after_ms(1000))
    good = HttpClm(
        _endpoint(
            lambda r: httpx.Response(
                200,
                json={
                    "questions": {
                        "concept": {
                            "choice": "cfads",
                            "probabilities": {"cfads": 0.7, "none": 0.3},
                        }
                    }
                },
            )
        ),
        "c",
    )
    assert (await good.choose("s", question, deadline=Deadline.after_ms(1000)))[
        "concept"
    ]["choice"] == "cfads"


async def test_breaker_opens_then_half_open_probe_closes():
    clock = Clock()
    state = {"fail": True, "calls": 0}

    def handler(request):
        state["calls"] += 1
        return (
            httpx.Response(503)
            if state["fail"]
            else httpx.Response(200, json={"ok": 1})
        )

    endpoint = _endpoint(handler, clock=clock)
    for _ in range(3):
        with pytest.raises(ModelDegraded):
            await endpoint.post("/x", {}, deadline=Deadline.after_ms(1000))
    assert endpoint.breaker.state() == "open"
    with pytest.raises(ModelDegraded) as caught:
        await endpoint.post("/x", {}, deadline=Deadline.after_ms(1000))
    assert caught.value.reason == "circuit_open" and state["calls"] == 3
    clock.now = 31
    assert endpoint.breaker.state() == "half_open"
    state["fail"] = False
    assert await endpoint.post("/x", {}, deadline=Deadline.after_ms(1000)) == {"ok": 1}
    assert endpoint.breaker.state() == "closed"


async def test_retries_spend_budget_and_4xx_does_not_trip():
    calls = {"n": 0}

    def flaky(request):
        calls["n"] += 1
        return (
            httpx.Response(503)
            if calls["n"] == 1
            else httpx.Response(200, json={"ok": 1})
        )

    budget = RetryBudget(1)
    assert await _endpoint(flaky, retries=2, budget=budget, failures=5).post(
        "/x", {}, deadline=Deadline.after_ms(2000)
    ) == {"ok": 1}
    calls["n"] = 0
    with pytest.raises(ModelDegraded) as caught:
        await _endpoint(flaky, retries=2, budget=budget, failures=5).post(
            "/x", {}, deadline=Deadline.after_ms(2000)
        )
    assert caught.value.reason.endswith("no_retry_budget")

    endpoint = _endpoint(lambda r: httpx.Response(422), failures=1)
    with pytest.raises(ModelDegraded):
        await endpoint.post("/x", {}, deadline=Deadline.after_ms(1000))
    assert endpoint.breaker.state() == "closed"


async def test_deadline_skips_stage_and_bulkhead_bounds_wait():
    endpoint = _endpoint(lambda r: httpx.Response(200, json={}))
    with pytest.raises(ModelDegraded) as caught:
        await endpoint.post("/x", {}, deadline=Deadline.after_ms(10))
    assert caught.value.reason == "deadline"

    release = asyncio.Event()

    async def slow(request):
        await release.wait()
        return httpx.Response(200, json={})

    gated = _endpoint(slow, concurrency=1)
    first = asyncio.create_task(gated.post("/x", {}, deadline=Deadline.after_ms(5000)))
    await asyncio.sleep(0.01)
    with pytest.raises(ModelDegraded) as caught:
        await gated.post("/x", {}, deadline=Deadline.after_ms(200))
    assert caught.value.reason in {"bulkhead", "deadline"}
    release.set()
    assert await first == {}


async def _hold(_path, _payload, *, deadline):
    return None


async def test_open_breaker_does_not_wait_for_an_admitted_slot():
    endpoint = _endpoint(
        lambda _request: httpx.Response(200, json={}), concurrency=1, failures=1
    )
    await endpoint._semaphore.acquire()
    endpoint.breaker.failure()
    started = time.monotonic()
    with pytest.raises(ModelDegraded) as caught:
        await endpoint.post_admitted(
            "/x", {}, deadline=Deadline.after_ms(5000), reserve=_hold
        )
    assert caught.value.reason == "circuit_open"
    assert time.monotonic() - started < 0.2
    assert endpoint.breaker._probe is None


async def test_expired_admission_deadline_is_counted():
    endpoint = _endpoint(lambda _request: httpx.Response(200, json={}))
    before = MODEL_CALLS.labels("m", "deadline")._value.get()
    with pytest.raises(ModelDegraded) as caught:
        await endpoint.post_admitted(
            "/x", {}, deadline=Deadline(time.monotonic()), reserve=_hold
        )
    assert caught.value.reason == "deadline"
    assert MODEL_CALLS.labels("m", "deadline")._value.get() == before + 1
