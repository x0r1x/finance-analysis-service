"""Квота книги и слот CLM: проверяем настоящий клиент на управляемом транспорте."""

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest

from finance_analysis.adapters.ml.http import HttpClm
from finance_analysis.adapters.ml.resilience import CircuitBreaker, Endpoint
from finance_analysis.adapters.redis.runtime import RedisRuntime
from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.mapping_pipeline import MappingPipeline
from finance_analysis.application.ports import Models
from finance_analysis.domain.kernel import Deadline, ModelDegraded
from tests.models import FakeEmbed

CATALOG = load_catalog()
KEY = "fas:clm:sample"


class Tied(FakeEmbed):
    async def embed(self, texts, *, deadline):
        return [[1.0, 0.0] for _ in texts]


def answer(request):
    criteria = json.loads(request.content)["questions"]["concept"]["criteria"]
    choice = next(iter(criteria))
    return httpx.Response(200, json={"answers": {"concept": {"choice": choice, "probabilities": {choice: 1.0}}}})


@asynccontextmanager
async def mapping(settings, budget, handler, *, slots=4, timeout=1, limit=300):
    settings = settings.model_copy(update={"clm_max_concurrency": slots, "clm_max_calls_per_book": limit, "recall_top_k": 2})
    breaker = CircuitBreaker("clm", failures=1, window_sec=60, open_sec=60)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        endpoint = Endpoint("clm", "http://clm", concurrency=slots, timeout=timeout, breaker=breaker, retries=0, budget=None, client=client)
        yield MappingPipeline(Models(embed=Tied(), clm=HttpClm(endpoint, "test")), budget=budget, settings=settings)


async def score(pipeline, n, book="sample", ms=10000):
    rows = [{"kind": "fact", "binding_key": str(i), "label": f"Статья сметы {i}"} for i in range(n)]
    return await pipeline.score(book, "run", rows, CATALOG, glossary_version="v", deadline=Deadline.after_ms(ms))


def reasons(result):
    return [e["reason"] for row in result.evidence.values() for e in row.degraded]


async def test_small_pool_serves_220_rows(settings, redis_runtime):
    small = RedisRuntime.connect(settings.model_copy(update={"redis_max_connections": 8}))
    serial = asyncio.Lock()

    async def handler(request):
        async with serial:
            await asyncio.sleep(0.001)
            return answer(request)

    try:
        async with small.redis.pubsub() as pubsub:
            await pubsub.subscribe("watch")
            async with mapping(settings, small, handler) as pipeline:
                result = await score(pipeline, 220)
        assert result.clm_calls == 220, (result.clm_calls, reasons(result).count("budget"))
        assert not result.degraded and int(await redis_runtime.redis.get(KEY)) == 220
    finally:
        await small.close()
        await small.redis.connection_pool.disconnect()


async def test_open_breaker_skips_quota(settings, redis_runtime):
    async with mapping(settings, redis_runtime, answer) as pipeline:
        pipeline.models.clm.endpoint.breaker.failure()
        assert reasons(await score(pipeline, 10)) == ["circuit_open"] * 10
        assert not await redis_runtime.redis.exists(KEY)


async def test_unavailable_redis_is_not_quota(settings, redis_runtime):
    small = RedisRuntime.connect(settings.model_copy(update={"redis_max_connections": 1}))
    try:
        async with small.redis.pubsub() as pubsub:
            await pubsub.subscribe("hold")
            async with mapping(settings, small, answer) as pipeline:
                assert reasons(await score(pipeline, 2)) == ["budget_unavailable"] * 2
        assert not await redis_runtime.redis.exists(KEY)
    finally:
        await small.close()
        await small.redis.connection_pool.disconnect()


async def test_three_books_share_admission_before_quota(settings, redis_runtime):
    entered, release = asyncio.Event(), asyncio.Event()

    async def handler(request):
        entered.set()
        await release.wait()
        return answer(request)

    async with mapping(settings, redis_runtime, handler, slots=1) as pipeline:
        async with asyncio.TaskGroup() as group:
            first = group.create_task(score(pipeline, 1))
            await asyncio.wait_for(entered.wait(), 1)
            second = group.create_task(score(pipeline, 3, "other"))
            expired = await score(pipeline, 3, "short", ms=120)
            release.set()
        assert reasons(expired) == ["deadline"] * 3
        assert not await redis_runtime.redis.exists("fas:clm:short")
        assert (first.result().clm_calls, second.result().clm_calls) == (1, 3)


async def test_depleted_window_stops_tail_but_redis_expiry_is_not_cached(settings, redis_runtime):
    redis = redis_runtime.redis
    await redis.set(KEY, 1, ex=60)
    async with mapping(settings, redis_runtime, answer, slots=1, limit=1) as pipeline:
        result = await score(pipeline, 220)
        assert reasons(result) == ["budget"] * 220
        assert int(await redis.get(KEY)) == 2
        assert 0 < await redis.ttl(KEY) <= 60

        await redis.pexpire(KEY, 500)
        take = redis_runtime.take

        async def expires(*args):
            decision = await take(*args)
            if not decision.granted:
                await redis.pexpire(KEY, 0)
            return decision

        redis_runtime.take = expires
        after = await score(pipeline, 2)
        assert reasons(after) == ["budget"] and after.clm_calls == 1


async def test_after_transaction_redis_error_is_not_retried_or_refunded(settings, redis_runtime, monkeypatch):
    from redis.exceptions import ConnectionError

    transaction = redis_runtime.redis.pipeline

    def lost_response(**kwargs):
        pipe = transaction(**kwargs)
        execute = pipe.execute

        async def lost():
            await execute()
            raise ConnectionError("reply lost")

        pipe.execute = lost
        return pipe

    monkeypatch.setattr(redis_runtime.redis, "pipeline", lost_response)
    async with mapping(settings, redis_runtime, answer) as pipeline:
        result = await score(pipeline, 1)
        assert result.clm_calls == 0 and reasons(result) == ["budget_unavailable"]
        assert int(await redis_runtime.redis.get(KEY)) == 1


async def test_cancellation_releases_slot_and_half_open_probe(settings, redis_runtime):
    entered = asyncio.Event()
    take = redis_runtime.take

    async def blocked(*args):
        await take(*args)
        entered.set()
        await asyncio.Event().wait()

    async with mapping(settings, redis_runtime, answer, slots=1) as pipeline:
        breaker = pipeline.models.clm.endpoint.breaker
        breaker._open_sec = 0
        breaker.failure()
        redis_runtime.take = blocked
        pending = asyncio.create_task(score(pipeline, 220))
        await asyncio.wait_for(entered.wait(), 1)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert await redis_runtime.redis.get(KEY) == b"1"
        redis_runtime.take = take
        assert (await score(pipeline, 1)).clm_calls == 1
        assert breaker.state() == "closed"


async def test_deadline_keeps_accepted_response_and_does_not_charge_tail(settings, redis_runtime):
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        if calls > 1:
            await asyncio.Event().wait()
        return answer(request)

    async with mapping(settings, redis_runtime, handler, slots=1) as pipeline:
        result = await score(pipeline, 10, ms=300)
        assert result.clm_calls == 1 and result.evidence["0"].clm_choice
        assert reasons(result) == ["timeout"] + ["deadline"] * 8
        assert calls == int(await redis_runtime.redis.get(KEY)) == 2


async def test_recheck_breaker_and_deadline_after_reserving(settings, redis_runtime):
    take = redis_runtime.take

    async with mapping(settings, redis_runtime, answer, slots=1) as pipeline:
        breaker = pipeline.models.clm.endpoint.breaker

        async def trip(*args):
            decision = await take(*args)
            breaker.failure()
            return decision

        redis_runtime.take = trip
        assert reasons(await score(pipeline, 2)) == ["circuit_open"] * 2
        assert int(await redis_runtime.redis.get(KEY)) == 1
        breaker.success()

        async def blocked(*args):
            await asyncio.Event().wait()

        redis_runtime.take = blocked
        assert reasons(await score(pipeline, 4, ms=180)) == ["deadline"] * 4
        assert breaker.state() == "closed"


async def test_ordinary_choice_still_uses_short_slot_wait(settings, redis_runtime):
    async with mapping(settings, redis_runtime, answer, slots=1, timeout=0.1) as pipeline:
        clm = pipeline.models.clm
        async with clm.endpoint._semaphore:
            pending = asyncio.create_task(score(pipeline, 1))
            with pytest.raises(ModelDegraded, match="bulkhead"):
                await clm.choose("", {}, deadline=Deadline.after_ms(2000))
            assert not await redis_runtime.redis.exists(KEY)
        assert (await pending).clm_calls == 1


async def test_load_renews_lock_and_rejects_older_publication(settings, redis_runtime, builder):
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

    async with mapping(settings, redis_runtime, slow, slots=1, timeout=5, limit=1) as pipeline:
        settings = pipeline.settings.model_copy(update={"lock_ttl_ms": 900})
        service = await _service(settings, redis_runtime, builder, pipeline.models)
        app = create_app(settings, service=service, support=redis_runtime)
        async with _client(app) as client:
            loaded = await client.post(f"/v1/books/{JOB}:load", headers={"X-User-Id": "alex", "X-Client-Id": "desk"})
            assert loaded.status_code == 200, loaded.text[:300]
        await service.settle()
        assert len(owners) == 2 and owners[0] and owners[0] == owners[1]
        head, token = await service.books.read_head(JOB)
        bindings = await service.books.dataset_rows(JOB, head, "bindings")
        assert sum(bool(json.loads(b["evidence_json"]).get("clm_choice")) for b in bindings) == 1
        with pytest.raises(PreconditionFailed, match="fencing"):
            await service._publish_head(JOB, {}, None, head.fence - 1)
        assert await service.books.read_head(JOB) == (head, token)


async def test_missing_quota_backend_does_not_grant_calls(settings):
    async with mapping(settings, None, answer) as pipeline:
        result = await score(pipeline, 1)
        assert result.clm_calls == 0 and reasons(result) == ["budget_unavailable"]


async def test_expired_quota_is_renewable_while_waiting_for_another_book(settings, redis_runtime):
    entered, release = asyncio.Event(), asyncio.Event()

    async def handler(request):
        entered.set()
        await release.wait()
        return answer(request)

    async with mapping(settings, redis_runtime, handler, slots=1, timeout=3, limit=1) as pipeline:
        async with asyncio.TaskGroup() as group:
            other = group.create_task(score(pipeline, 1, "other"))
            await asyncio.wait_for(entered.wait(), 2)
            await redis_runtime.redis.set(KEY, 1, px=200)
            waiting = group.create_task(score(pipeline, 2))
            await asyncio.sleep(0.25)
            assert not waiting.done() and not await redis_runtime.redis.exists(KEY)
            release.set()
        assert other.result().clm_calls == waiting.result().clm_calls == 1
        assert reasons(waiting.result()) == ["budget"]


async def test_redis_time_cap_releases_half_open_probe_without_tripping(settings, redis_runtime, monkeypatch):
    from finance_analysis.application import mapping_pipeline

    monkeypatch.setattr(mapping_pipeline, "CLM_RESERVE_SEC", 0.1)
    take = redis_runtime.take
    attempted = 0

    async def flaky(*args):
        nonlocal attempted
        attempted += 1
        if attempted == 1:
            await asyncio.Event().wait()
        return await take(*args)

    redis_runtime.take = flaky
    async with mapping(settings, redis_runtime, answer, slots=1) as pipeline:
        breaker = pipeline.models.clm.endpoint.breaker
        breaker._open_sec = 0
        breaker.failure()
        result = await score(pipeline, 2)
        assert result.clm_calls == 1 and reasons(result) == ["budget_unavailable"]
        assert int(await redis_runtime.redis.get(KEY)) == 1 and breaker.state() == "closed"


async def test_cancellation_joins_all_consumers_and_releases_slots(settings, redis_runtime):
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

    async with mapping(settings, redis_runtime, blocking, timeout=3) as pipeline:
        pending = asyncio.create_task(score(pipeline, 220))
        await asyncio.wait_for(entered.wait(), 2)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert not inflight and int(await redis_runtime.redis.get(KEY)) == 4
        assert not pipeline.models.clm.endpoint._semaphore.locked()


async def test_slow_first_row_does_not_hold_next_wave_or_swap_choices(settings, redis_runtime):
    third = asyncio.Event()

    async def handler(request):
        body = json.loads(request.content)
        if "сметы 0" in body["state"]:
            await asyncio.wait_for(third.wait(), 2)
            return httpx.Response(200, json={"answers": {"concept": {"choice": "none", "probabilities": {"none": 1}}}})
        if "сметы 2" in body["state"]:
            third.set()
        return answer(request)

    async with mapping(settings, redis_runtime, handler, slots=2, timeout=4) as pipeline:
        result = await score(pipeline, 3)
        assert result.clm_calls == 3 and list(result.evidence) == ["0", "1", "2"]
        assert result.evidence["0"].clm_choice == "none"
        assert all(result.evidence[k].clm_choice != "none" for k in ("1", "2"))
