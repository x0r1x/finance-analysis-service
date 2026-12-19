"""Регрессии транспорта моделей: повторы, цепь, схема ответа, метрики, настройки."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from email.utils import formatdate
from types import SimpleNamespace

import httpx
import pytest
from prometheus_client import REGISTRY
from pydantic import ValidationError

from finance_analysis.adapters.ml import close_models
from finance_analysis.adapters.ml.decision.client import HttpClm
from finance_analysis.adapters.ml.embed.client import HttpEmbed
from finance_analysis.adapters.ml.reranker.client import HttpRerank
from finance_analysis.adapters.ml.transport import CircuitBreaker, Endpoint, RetryBudget
from finance_analysis.application.ports import Models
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


def _sample(name: str, labels: dict[str, str]) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def test_allow_tells_who_owns_the_half_open_probe():
    clock = Clock()
    breaker = CircuitBreaker("m", failures=1, window_sec=30, open_sec=30, clock=clock)
    assert breaker.allow() == (True, False)
    breaker.failure()
    clock.now = 31
    assert breaker.allow() == (True, True)
    assert breaker.allow() == (False, False)
    breaker.release_probe()
    assert breaker.allow() == (True, True)


async def test_in_flight_call_does_not_drop_another_probes_ownership():
    clock = Clock()
    entered = {"closed": asyncio.Event(), "probe": asyncio.Event()}
    release = asyncio.Event()
    seen = {"n": 0}

    async def handler(_request):
        seen["n"] += 1
        current = seen["n"]
        if current == 2:
            return httpx.Response(503)
        entered["closed" if current == 1 else "probe"].set()
        await release.wait()
        return httpx.Response(200, json={"ok": current})

    endpoint = _endpoint(handler, clock=clock, failures=1, concurrency=4)
    first = asyncio.create_task(
        endpoint.post("/x", {}, deadline=Deadline.after_ms(5000))
    )
    await entered["closed"].wait()
    with pytest.raises(ModelDegraded):
        await endpoint.post("/x", {}, deadline=Deadline.after_ms(5000))
    assert endpoint.breaker.state() == "open"
    clock.now = 31
    probe = asyncio.create_task(
        endpoint.post("/x", {}, deadline=Deadline.after_ms(5000))
    )
    await entered["probe"].wait()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    with pytest.raises(ModelDegraded) as caught:
        await endpoint.post("/x", {}, deadline=Deadline.after_ms(5000))
    assert caught.value.reason == "circuit_open"
    release.set()
    assert await probe == {"ok": 3}


async def test_429_and_408_are_transient_and_honor_retry_after(monkeypatch):
    slept: list[float] = []

    async def sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(
        "finance_analysis.adapters.ml.transport.client.asyncio.sleep", sleep
    )
    monkeypatch.setattr(
        "finance_analysis.adapters.ml.transport.client.random.random", lambda: 1.0
    )
    calls = {"n": 0}

    def limited(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0.2"}, json={})
        return httpx.Response(200, json={"ok": 1})

    endpoint = _endpoint(limited, retries=2, failures=5, budget=RetryBudget(10))
    assert await endpoint.post("/x", {}, deadline=Deadline.after_ms(5000)) == {"ok": 1}
    assert slept == [0.2]

    later = (datetime.now(UTC) + timedelta(seconds=3)).timestamp()
    dated = {"n": 0}

    def dated_handler(request):
        dated["n"] += 1
        if dated["n"] == 1:
            return httpx.Response(
                408, headers={"Retry-After": formatdate(later, usegmt=True)}, json={}
            )
        return httpx.Response(200, json={"ok": 1})

    slept.clear()
    dated_endpoint = _endpoint(
        dated_handler, retries=2, failures=5, budget=RetryBudget(10)
    )
    assert await dated_endpoint.post("/x", {}, deadline=Deadline.after_ms(5000)) == {
        "ok": 1
    }
    assert slept and slept[0] > 1.5

    opened = {"n": 0}

    def always_429(request):
        opened["n"] += 1
        return httpx.Response(429, headers={"Retry-After": "0"}, json={})

    tripped = _endpoint(always_429, retries=3, failures=1)
    with pytest.raises(ModelDegraded) as caught:
        await tripped.post("/x", {}, deadline=Deadline.after_ms(5000))
    assert caught.value.reason == "http_429"
    assert tripped.breaker.state() == "open"
    assert opened["n"] == 1


async def test_retry_after_beyond_the_deadline_does_not_sleep(monkeypatch):
    slept: list[float] = []

    async def sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(
        "finance_analysis.adapters.ml.transport.client.asyncio.sleep", sleep
    )

    def handler(request):
        return httpx.Response(429, headers={"Retry-After": "30"}, json={})

    with pytest.raises(ModelDegraded) as caught:
        await _endpoint(handler, retries=2, failures=5, budget=RetryBudget(10)).post(
            "/x", {}, deadline=Deadline.after_ms(500)
        )
    assert caught.value.reason == "deadline"
    assert slept == []


async def test_other_4xx_does_not_open_or_reset_the_breaker():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 2:
            return httpx.Response(422, json={})
        return httpx.Response(503)

    endpoint = _endpoint(handler, failures=2, retries=0)
    with pytest.raises(ModelDegraded):
        await endpoint.post("/x", {}, deadline=Deadline.after_ms(1000))
    with pytest.raises(ModelDegraded) as rejected:
        await endpoint.post("/x", {}, deadline=Deadline.after_ms(1000))
    assert rejected.value.reason == "http_422"
    assert endpoint.breaker.state() == "closed"
    with pytest.raises(ModelDegraded):
        await endpoint.post("/x", {}, deadline=Deadline.after_ms(1000))
    assert endpoint.breaker.state() == "open"


async def test_first_backoff_uses_the_current_attempt(monkeypatch):
    slept: list[float] = []

    async def sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(
        "finance_analysis.adapters.ml.transport.client.asyncio.sleep", sleep
    )
    monkeypatch.setattr(
        "finance_analysis.adapters.ml.transport.client.random.random", lambda: 1.0
    )
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"ok": 1})

    budget = RetryBudget(10)
    assert await _endpoint(handler, retries=2, failures=5, budget=budget).post(
        "/x", {}, deadline=Deadline.after_ms(2000)
    ) == {"ok": 1}
    assert slept == [pytest.approx(0.05)]


async def test_second_deadline_check_and_failed_calls_record_metrics():
    class Flip:
        def __init__(self) -> None:
            self.calls = 0

        def budget(self, _timeout: float) -> float | None:
            self.calls += 1
            return 1.0 if self.calls == 1 else None

        def remaining(self) -> float:
            return 0.0

    before = _sample("fas_model_calls_total", {"server": "m", "outcome": "deadline"})
    with pytest.raises(ModelDegraded) as caught:
        await _endpoint(lambda _request: httpx.Response(200, json={})).post(
            "/x", {}, deadline=Flip()
        )
    assert caught.value.reason == "deadline"
    assert (
        _sample("fas_model_calls_total", {"server": "m", "outcome": "deadline"})
        == before + 1
    )

    def slow(request):
        raise httpx.ReadTimeout("slow")

    counted = _sample("fas_model_seconds_count", {"server": "m"})
    with pytest.raises(ModelDegraded):
        await _endpoint(slow, retries=0).post(
            "/x", {}, deadline=Deadline.after_ms(1000)
        )
    assert _sample("fas_model_seconds_count", {"server": "m"}) == counted + 1


async def test_owned_client_closes_and_injected_client_stays(monkeypatch):
    raw = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={}))
    )
    injected = Endpoint(
        "m",
        "http://model",
        concurrency=1,
        timeout=1,
        breaker=CircuitBreaker("m", failures=1, window_sec=30, open_sec=30),
        retries=0,
        budget=None,
        client=raw,
    )
    await injected.aclose()
    assert raw.is_closed is False
    await raw.aclose()

    created = {}

    class Spy(httpx.AsyncClient):
        def __init__(self, **kwargs) -> None:
            created["kwargs"] = kwargs
            super().__init__(
                transport=httpx.MockTransport(
                    lambda _request: httpx.Response(200, json={"ok": 1})
                ),
                **kwargs,
            )

        async def post(self, url, **kwargs):
            created["timeout"] = kwargs["timeout"]
            return await super().post(url, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Spy)
    endpoint = Endpoint(
        "owned",
        "http://model",
        concurrency=4,
        timeout=2,
        breaker=CircuitBreaker("owned", failures=1, window_sec=30, open_sec=30),
        retries=0,
        budget=None,
    )
    limits = created["kwargs"]["limits"]
    assert created["kwargs"]["follow_redirects"] is False
    assert limits.max_connections == 6
    assert limits.keepalive_expiry == 30.0
    assert await endpoint.post("/x", {}, deadline=Deadline.after_ms(5000)) == {"ok": 1}
    assert isinstance(created["timeout"], httpx.Timeout)
    assert not isinstance(created["timeout"], float)
    await endpoint.aclose()
    assert endpoint._client.is_closed is True


async def test_close_models_uses_a_stack_when_one_client_fails():
    class Door:
        def __init__(self) -> None:
            self.closed = False

        async def aclose(self) -> None:
            self.closed = True
            if self.fail:
                raise RuntimeError("boom")

    embed, rerank = Door(), Door()
    embed.fail = True
    rerank.fail = False
    models = Models(
        embed=SimpleNamespace(endpoint=embed), rerank=SimpleNamespace(endpoint=rerank)
    )
    with pytest.raises(RuntimeError, match="boom"):
        await close_models(models)
    assert embed.closed is True
    assert rerank.closed is True


async def test_embed_rejects_bool_non_finite_and_bad_indexes():
    async def one(payload, texts):
        def handler(_request):
            if isinstance(payload, bytes):
                return httpx.Response(200, content=payload)
            return httpx.Response(200, json=payload)

        client = HttpEmbed(_endpoint(handler), "e")
        with pytest.raises(ModelDegraded) as caught:
            await client.embed(texts, deadline=Deadline.after_ms(1000))
        assert caught.value.reason == "schema"

    await one({"data": [{"index": 0, "embedding": [True]}]}, ["a"])
    await one(b'{"data":[{"index":0,"embedding":[NaN]}]}', ["a"])
    await one({"data": [{"index": True, "embedding": [1.0]}]}, ["a"])
    await one({"data": [{"index": "nope", "embedding": [1.0]}]}, ["a"])
    await one({"data": [{"index": 2, "embedding": [1.0]}]}, ["a"])
    await one(
        {"data": [{"index": 0, "embedding": [1.0]}, {"index": 0, "embedding": [2.0]}]},
        ["a", "b"],
    )
    good = HttpEmbed(
        _endpoint(
            lambda _request: httpx.Response(
                200,
                json={
                    "data": [
                        {"index": "1", "embedding": [2]},
                        {"index": 0, "embedding": [1.0]},
                    ]
                },
            )
        ),
        "e",
    )
    assert await good.embed(["a", "b"], deadline=Deadline.after_ms(1000)) == [
        [1.0],
        [2.0],
    ]


async def test_rerank_rejects_non_positive_top_n_and_duplicate_indexes():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": 0, "relevance_score": 0.4},
                    {"index": 0, "relevance_score": 0.9},
                ]
            },
        )

    client = HttpRerank(_endpoint(handler), "r", "cohere")
    with pytest.raises(ModelDegraded) as caught:
        await client.rerank("q", ["a", "b"], deadline=Deadline.after_ms(1000), top_n=0)
    assert caught.value.reason == "schema"
    assert calls["n"] == 0
    with pytest.raises(ModelDegraded) as caught:
        await client.rerank("q", ["a", "b"], deadline=Deadline.after_ms(1000), top_n=2)
    assert caught.value.reason == "schema"
    assert calls["n"] == 1
    flagged = HttpRerank(
        _endpoint(
            lambda _request: httpx.Response(
                200, json={"results": [{"index": True, "relevance_score": 0.2}]}
            )
        ),
        "r",
        "cohere",
    )
    with pytest.raises(ModelDegraded):
        await flagged.rerank("q", ["a", "b"], deadline=Deadline.after_ms(1000), top_n=1)


async def test_clm_rejects_bool_probability():
    body = {
        "answers": {"concept": {"choice": "a", "probabilities": {"a": True, "b": 0.0}}}
    }
    client = HttpClm(_endpoint(lambda _request: httpx.Response(200, json=body)), "c")
    with pytest.raises(ModelDegraded) as caught:
        await client.choose(
            "s",
            {"concept": {"criteria": {"a": "", "b": ""}}},
            deadline=Deadline.after_ms(1000),
        )
    assert caught.value.reason == "schema"


def test_model_settings_reject_non_positive_limits_and_keep_defaults():
    settings = Settings(_env_file=None)
    assert settings.embed_timeout_sec > 0
    assert settings.retry_max >= 0
    Settings(_env_file=None, RETRY_MAX=0, RETRY_BUDGET_PER_MIN=0)
    for field, value in (
        ("EMBED_TIMEOUT_SEC", 0),
        ("RERANK_TIMEOUT_SEC", 0),
        ("CLM_TIMEOUT_SEC", -1),
        ("LLM_TIMEOUT_SEC", 0),
        ("EMBED_MAX_CONCURRENCY", 0),
        ("CB_FAILURES", 0),
        ("CB_OPEN_SEC", 0),
        ("CB_WINDOW_SEC", 0),
        ("RETRY_MAX", -1),
        ("RETRY_BUDGET_PER_MIN", -1),
    ):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **{field: value})


async def test_breaker_state_is_on_the_port_and_absent_without_a_client():
    endpoint = Endpoint(
        "embed",
        "http://model",
        concurrency=1,
        timeout=1,
        breaker=CircuitBreaker("embed", failures=1, window_sec=30, open_sec=30),
        retries=0,
        budget=None,
        client=httpx.AsyncClient(),
    )
    embed = HttpEmbed(endpoint, "e")
    assert await embed.breaker_state() == "closed"
    endpoint.breaker.failure()
    endpoint.breaker._open_until = endpoint.breaker._clock() + 30
    assert await embed.breaker_state() == "open"
    models = Models(embed=embed)
    assert await models.breaker_states() == {
        "embed": "open",
        "rerank": "absent",
        "clm": "absent",
        "llm": "absent",
    }
