"""Потолок прогона и слот CLM: проверяем настоящий клиент на управляемом транспорте."""

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest

from finance_analysis.adapters.ml.decision.client import HttpClm
from finance_analysis.adapters.ml.transport import CircuitBreaker, Endpoint
from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.mapping_pipeline import MappingPipeline, _BookBudget
from finance_analysis.application.ports import Models
from finance_analysis.domain.kernel import Deadline, ModelDegraded
from tests.models import FakeEmbed

CATALOG = load_catalog()


class Tied(FakeEmbed):
    async def embed(self, texts, *, deadline):
        return [[1.0, 0.0] for _ in texts]


def answer(request):
    criteria = json.loads(request.content)["questions"]["concept"]["criteria"]
    choice = next(iter(criteria))
    return httpx.Response(
        200,
        json={
            "answers": {"concept": {"choice": choice, "probabilities": {choice: 1.0}}}
        },
    )


@asynccontextmanager
async def mapping(settings, handler, *, slots=4, timeout=1, limit=300):
    settings = settings.model_copy(
        update={
            "clm_max_concurrency": slots,
            "clm_max_calls_per_book": limit,
            "recall_top_k": 2,
        }
    )
    breaker = CircuitBreaker("clm", failures=1, window_sec=60, open_sec=60)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        endpoint = Endpoint(
            "clm",
            "http://clm",
            concurrency=slots,
            timeout=timeout,
            breaker=breaker,
            retries=0,
            budget=None,
            client=client,
        )
        yield MappingPipeline(
            Models(embed=Tied(), clm=HttpClm(endpoint, "test")), settings=settings
        )


async def score(pipeline, n, book="sample", ms=10000):
    rows = [
        {"kind": "fact", "binding_key": str(i), "label": f"Статья сметы {i}"}
        for i in range(n)
    ]
    return await pipeline.score(
        book, "run", rows, CATALOG, glossary_version="v", deadline=Deadline.after_ms(ms)
    )


def reasons(result):
    return [e["reason"] for row in result.evidence.values() for e in row.degraded]


async def test_run_cap_stops_the_tail_without_redis(settings):
    async with mapping(settings, answer, limit=1) as pipeline:
        result = await score(pipeline, 220)
    assert result.clm_calls == 1
    assert reasons(result).count("budget") == 219
    assert "budget_unavailable" not in reasons(result)


async def test_next_score_gets_a_fresh_cap(settings):
    async with mapping(settings, answer, limit=1) as pipeline:
        first = await score(pipeline, 2)
        second = await score(pipeline, 2)
    assert first.clm_calls == second.clm_calls == 1
    assert reasons(first).count("budget") == reasons(second).count("budget") == 1


async def test_open_breaker_does_not_spend_the_run_cap(settings):
    async with mapping(settings, answer, limit=1) as pipeline:
        endpoint = pipeline.models.clm.endpoint
        quota = _BookBudget(limit=1)
        endpoint.breaker.failure()
        with pytest.raises(ModelDegraded) as caught:
            await endpoint.post_admitted(
                "/x", {}, deadline=Deadline.after_ms(5000), reserve=quota.reserve
            )
        assert caught.value.reason == "circuit_open" and quota.used == 0
        endpoint.breaker.success()
        assert (await score(pipeline, 2)).clm_calls == 1


async def test_small_pool_serves_220_rows(settings):
    serial = asyncio.Lock()

    async def handler(request):
        async with serial:
            await asyncio.sleep(0.001)
            return answer(request)

    async with mapping(settings, handler) as pipeline:
        result = await score(pipeline, 220)
    assert result.clm_calls == 220, (result.clm_calls, reasons(result).count("budget"))
    assert not result.degraded


async def test_open_breaker_skips_the_run_cap(settings):
    async with mapping(settings, answer, limit=1) as pipeline:
        pipeline.models.clm.endpoint.breaker.failure()
        assert reasons(await score(pipeline, 10)) == ["circuit_open"] * 10
        pipeline.models.clm.endpoint.breaker.success()
        assert (await score(pipeline, 2)).clm_calls == 1


async def test_three_books_share_admission_before_quota(settings):
    entered, release = asyncio.Event(), asyncio.Event()

    async def handler(request):
        entered.set()
        await release.wait()
        return answer(request)

    async with mapping(settings, handler, slots=1) as pipeline:
        async with asyncio.TaskGroup() as group:
            first = group.create_task(score(pipeline, 1))
            await asyncio.wait_for(entered.wait(), 1)
            second = group.create_task(score(pipeline, 3, "other"))
            expired = await score(pipeline, 3, "short", ms=120)
            release.set()
        assert reasons(expired) == ["deadline"] * 3
        assert (first.result().clm_calls, second.result().clm_calls) == (1, 3)


async def test_cancellation_releases_slot_and_half_open_probe(settings):
    entered = asyncio.Event()
    hold = True

    async def handler(request):
        nonlocal hold
        if hold:
            hold = False
            entered.set()
            await asyncio.Event().wait()
        return answer(request)

    async with mapping(settings, handler, slots=1) as pipeline:
        breaker = pipeline.models.clm.endpoint.breaker
        breaker._open_sec = 0
        breaker.failure()
        pending = asyncio.create_task(score(pipeline, 220))
        await asyncio.wait_for(entered.wait(), 1)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert (await score(pipeline, 1)).clm_calls == 1
        assert breaker.state() == "closed"


async def test_deadline_keeps_accepted_response_and_does_not_charge_tail(settings):
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        if calls > 1:
            await asyncio.Event().wait()
        return answer(request)

    async with mapping(settings, handler, slots=1) as pipeline:
        result = await score(pipeline, 10, ms=300)
        assert result.clm_calls == 1 and result.evidence["0"].clm_choice
        assert reasons(result) == ["timeout"] + ["deadline"] * 8
        assert calls == 2


async def test_breaker_opened_during_reserve_is_not_sent(settings):
    async with mapping(settings, answer, slots=1) as pipeline:
        endpoint = pipeline.models.clm.endpoint
        quota = _BookBudget(limit=2)

        async def trip():
            await quota.reserve()
            endpoint.breaker.failure()

        with pytest.raises(ModelDegraded) as caught:
            await endpoint.post_admitted(
                "/x", {}, deadline=Deadline.after_ms(2000), reserve=trip
            )
        assert caught.value.reason == "circuit_open" and quota.used == 1
        assert endpoint.breaker.state() == "open"


async def test_ordinary_choice_still_uses_short_slot_wait(settings):
    async with mapping(settings, answer, slots=1, timeout=0.1) as pipeline:
        clm = pipeline.models.clm
        async with clm.endpoint._semaphore:
            pending = asyncio.create_task(score(pipeline, 1))
            with pytest.raises(ModelDegraded, match="bulkhead"):
                await clm.choose("", {}, deadline=Deadline.after_ms(2000))
        assert (await pending).clm_calls == 1


async def test_load_renews_lock_and_rejects_older_publication(
    settings, redis_runtime, builder
):
    from finance_analysis.adapters.api.app import create_app
    from finance_analysis.domain.kernel import PreconditionFailed
    from tests.conftest import JOB
    from tests.contract.conftest import _client, _service

    lock = f"fas:lock:book:{JOB}"
    owners = []

    async def slow(request):
        owners.append(await redis_runtime.redis.get(lock))
        await asyncio.sleep(1.2)
        owners.append(await redis_runtime.redis.get(lock))
        return answer(request)

    async with mapping(settings, slow, slots=1, timeout=5, limit=1) as pipeline:
        settings = pipeline.settings.model_copy(update={"lock_ttl_ms": 900})
        service = await _service(settings, redis_runtime, builder, pipeline.models)
        app = create_app(settings, service=service, support=redis_runtime)
        async with _client(app) as client:
            loaded = await client.post(
                f"/v1/books/{JOB}:load",
                headers={"X-User-Id": "alex", "X-Client-Id": "desk"},
            )
            assert loaded.status_code == 200, loaded.text[:300]
        await service.settle()
        assert len(owners) == 2 and owners[0] and owners[0] == owners[1]
        head, token = await service.books.read_head(JOB)
        bindings = await service.books.dataset_rows(JOB, head, "bindings")
        assert (
            sum(
                bool(json.loads(b["evidence_json"]).get("clm_choice")) for b in bindings
            )
            == 1
        )
        with pytest.raises(PreconditionFailed, match="fencing"):
            await service._publish_head(JOB, {}, None, head.fence - 1)
        assert await service.books.read_head(JOB) == (head, token)


async def test_cancellation_joins_all_consumers_and_releases_slots(settings):
    entered = asyncio.Event()
    inflight = 0

    async def blocking(request):
        nonlocal inflight
        inflight += 1
        if inflight == 4:
            entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            inflight -= 1

    async with mapping(settings, blocking, timeout=3) as pipeline:
        pending = asyncio.create_task(score(pipeline, 220))
        await asyncio.wait_for(entered.wait(), 2)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert not inflight
        assert not pipeline.models.clm.endpoint._semaphore.locked()


async def test_slow_first_row_does_not_hold_next_wave_or_swap_choices(settings):
    third = asyncio.Event()

    async def handler(request):
        body = json.loads(request.content)
        if "сметы 0" in body["state"]:
            await asyncio.wait_for(third.wait(), 2)
            return httpx.Response(
                200,
                json={
                    "answers": {
                        "concept": {"choice": "none", "probabilities": {"none": 1}}
                    }
                },
            )
        if "сметы 2" in body["state"]:
            third.set()
        return answer(request)

    async with mapping(settings, handler, slots=2, timeout=4) as pipeline:
        result = await score(pipeline, 3)
        assert result.clm_calls == 3 and list(result.evidence) == ["0", "1", "2"]
        assert result.evidence["0"].clm_choice == "none"
        assert all(result.evidence[k].clm_choice != "none" for k in ("1", "2"))
