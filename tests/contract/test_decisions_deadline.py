"""Decision deadlines at the two book-lock acquisitions, over TCP and Redis."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
from contextlib import asynccontextmanager

import pytest
import uvicorn
from httpx import AsyncClient

from finance_analysis.adapters.api.app import create_app
from finance_analysis.domain.book import Actor
from finance_analysis.domain.errors import DependencyUnavailable
from tests.conftest import JOB

BOOK = f"/v1/books/{JOB}"
URL = f"{BOOK}/decisions"
LOCK = f"book:{JOB}"
HEADERS = {"X-User-Id": "alex", "X-Client-Id": "desk", "Idempotency-Key": "decision"}
SHORT = {**HEADERS, "X-FAS-Deadline-Ms": "1500"}


@pytest.fixture
async def http(settings, local_service, redis_runtime):
    app = create_app(settings, service=local_service, support=redis_runtime)
    config = uvicorn.Config(app, lifespan="off", log_level="error", loop="asyncio")
    server = uvicorn.Server(config)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    await asyncio.sleep(0.01)
            async with AsyncClient(base_url=f"http://127.0.0.1:{sock.getsockname()[1]}", timeout=20) as client:
                yield client
        finally:
            server.should_exit = True
            await task
            await local_service.settle()


@pytest.fixture
async def loaded(local_service):
    head = await local_service.ensure(JOB, Actor(), wait_sec=60)
    rows = await local_service._dataset_rows(JOB, head, "dim_row")
    debt = next(row["binding_key"] for row in rows if row["label"] == "Debt service" and row["kind"] == "fact")
    return head, debt


def decision(target, *, kind="sign.set", value="outflow"):
    return {"decisions": [{"kind": kind, "target": target, "value": value, "expected_seq": None}]}


async def journal(http):
    response = await http.get(URL, headers=HEADERS)
    assert response.status_code == 200, response.text
    return response.json()["items"]


async def operation(http, response, *, wait_ms=0):
    op_id = response.json()["id"]
    location = response.headers["operation-location"]
    assert location == f"/v1/operations/{op_id}"
    polled = await http.get(location, params={"wait_ms": wait_ms}, headers=HEADERS)
    assert polled.status_code == 200, polled.text
    assert polled.json()["id"] == op_id
    return polled.json()


async def inspect_stage(http, service, response):
    items = await journal(http)
    head, _ = await service._read_head(JOB)
    ops = await http.get("/v1/operations", params={"job_id": JOB}, headers=HEADERS)
    assert ops.status_code == 200, ops.text
    snapshot = {
        "http": response.status_code,
        "elapsed_ms": round(response.elapsed.total_seconds() * 1000),
        "response": {k: response.json().get(k) for k in ("code", "id", "kind", "status", "payload")},
        "operations": [
            {k: op.get(k) for k in ("id", "kind", "status", "payload")}
            for op in ops.json()["operations"]
        ],
        "journal": [(item["seq"], item["type"]) for item in items],
        "book": {"build_key": head.build_key, "derive_key": head.derive_key, "state_seq": head.state_seq},
    }
    print(snapshot)
    return items, head


@pytest.mark.parametrize("blocked_stage", ["write", "apply"])
async def test_decision_lock_deadline(
    http, loaded, local_service, redis_runtime, settings, monkeypatch, blocked_stage,
):
    before, target = loaded
    data = decision(target)
    original_lock = redis_runtime.lock
    original_fold = local_service._fold_coalesced
    entered_lock = asyncio.Event()
    entered_fold = asyncio.Event()
    resume_fold = asyncio.Event()

    @asynccontextmanager
    async def watched_lock(name, ttl_ms):
        if name == LOCK:
            entered_lock.set()
        async with original_lock(name, ttl_ms) as held:
            yield held

    async def paused_fold(job_id):
        entered_fold.set()
        await resume_fold.wait()
        return await original_fold(job_id)

    monkeypatch.setattr(redis_runtime, "lock", watched_lock)
    monkeypatch.setattr(local_service, "_fold_coalesced", paused_fold)
    posted = None
    try:
        if blocked_stage == "apply":
            posted = asyncio.create_task(http.post(URL, headers=SHORT, json=data))
            await asyncio.wait_for(entered_fold.wait(), 5)
            assert len(await journal(http)) == 1
            entered_lock.clear()

        async with original_lock(LOCK, settings.lock_ttl_ms):
            locked_at = asyncio.get_running_loop().time()
            if posted is None:
                posted = asyncio.create_task(http.post(URL, headers=SHORT, json=data))
            else:
                resume_fold.set()
            await asyncio.wait_for(entered_lock.wait(), 5)
            in_progress = await http.post(URL, headers=SHORT, json=data)
            assert in_progress.status_code == 409, in_progress.text
            assert in_progress.json()["code"] == "request_in_progress"
            accepted = await posted
            items, head = await inspect_stage(http, local_service, accepted)
            assert len(items) == (blocked_stage == "apply")
            assert head.state_seq == before.state_seq
            assert head.derive_key == before.derive_key
            assert accepted.status_code == 202, accepted.text
            running = await operation(http, accepted)
            assert running["kind"] == "book.decisions"
            assert running["status"] == "running"
            assert running["payload"]["stage"] == f"decisions.{blocked_stage}"
            assert running["payload"].get("recorded_state_seq") == (items[0]["seq"] if items else None)
            cancel = await http.post(f"{accepted.headers['operation-location']}:cancel", headers=HEADERS)
            assert cancel.status_code == 200, cancel.text
            assert cancel.json()["status"] == "running"
            replay = await http.post(URL, headers=SHORT, json=data)
            assert replay.status_code == 202, replay.text
            assert replay.headers["operation-location"] == accepted.headers["operation-location"]
            assert replay.json()["id"] == running["id"]
            assert await journal(http) == items
            different = await http.post(URL, headers=SHORT, json=decision(target, value="inflow"))
            assert different.status_code == 422, different.text
            assert different.json()["code"] == "idempotency_key_reused"
            # Keep the external lock through the full 1.5 s HTTP budget.
            await asyncio.sleep(max(0, locked_at + 1.6 - asyncio.get_running_loop().time()))
            assert await journal(http) == items

        if blocked_stage == "write":
            await asyncio.wait_for(entered_fold.wait(), 5)
            applying = await operation(http, accepted)
            items, head = await inspect_stage(http, local_service, accepted)
            assert applying["payload"]["stage"] == "decisions.apply"
            assert applying["payload"]["recorded_state_seq"] == items[0]["seq"]
            assert head.derive_key == before.derive_key
            replay = await http.post(URL, headers=SHORT, json=data)
            assert replay.json()["id"] == running["id"]
            resume_fold.set()

        finished = await operation(http, accepted, wait_ms=10000)
        assert finished["status"] == "succeeded", finished
        replay = await http.post(URL, headers=SHORT, json=data)
        assert replay.status_code == 202, replay.text
        assert replay.headers["operation-location"] == accepted.headers["operation-location"]
        assert (await operation(http, replay))["status"] == "succeeded"
        items, head = await inspect_stage(http, local_service, replay)
        assert len(items) == 1
        assert finished["result"]["pending_state_seq"] == items[0]["seq"] == head.state_seq
        assert finished["result"]["derive_key"] == head.derive_key != before.derive_key
        assert finished["result"]["build_key"] == head.build_key == before.build_key
        refreshed = await http.get(BOOK, params={"min_state_seq": head.state_seq}, headers=HEADERS)
        assert refreshed.status_code == 200, refreshed.text
        assert refreshed.json()["derive_key"] == head.derive_key
        assert not await redis_runtime.held(LOCK)
    finally:
        resume_fold.set()
        if posted is not None:
            await asyncio.gather(posted, return_exceptions=True)


async def test_decision_apply_failure_keeps_record(http, loaded, local_service, redis_runtime, monkeypatch):
    before, target = loaded
    original_fold = local_service._fold_derived

    async def fail_fold(*_args):
        raise RuntimeError("test fold failed before publication")

    monkeypatch.setattr(local_service, "_fold_derived", fail_fold)
    data = decision(target)
    accepted = await http.post(URL, headers=HEADERS, json=data)
    assert accepted.status_code == 202, accepted.text
    failed = await operation(http, accepted, wait_ms=10000)
    assert failed["status"] == "failed", failed
    assert failed["payload"] == {"stage": "decisions.apply", "recorded_state_seq": 1}
    assert failed["error"]["code"] == "decision_apply_failed"
    assert failed["error"]["publication_status"] == "failed"
    assert failed["error"]["recorded_state_seq"] == 1
    replay = await http.post(URL, headers=HEADERS, json=data)
    assert replay.status_code == 202, replay.text
    assert await operation(http, replay) == failed
    items, head = await inspect_stage(http, local_service, replay)
    assert len(items) == 1
    assert head.state_seq == before.state_seq
    assert head.derive_key == before.derive_key
    assert not await redis_runtime.held(LOCK)

    previous = await http.get(f"{BOOK}/builds/{before.build_key}", headers=HEADERS)
    assert previous.status_code == 200, previous.text
    assert {"derive_key": before.derive_key, "state_seq": before.state_seq} in previous.json()["derived"]
    print({"previous_build_http": previous.status_code, "state_seq": before.state_seq,
           "derive_key": before.derive_key})

    monkeypatch.setattr(local_service, "_fold_derived", original_fold)
    recovered = await http.get(BOOK, params={"min_state_seq": items[0]["seq"]}, headers=HEADERS)
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["derive_key"] != before.derive_key
    assert await journal(http) == items


@pytest.mark.parametrize("fail_apply", [False, True], ids=["recovered", "apply-failed"])
async def test_decision_progress_storage_error_does_not_lose_recorded_result(
    http, loaded, local_service, redis_runtime, settings, monkeypatch, fail_apply,
):
    before, target = loaded
    data = decision(target)
    put_if_absent = local_service.store.put_if_absent
    missed_progress = 0

    async def miss_progress_once(key, raw):
        nonlocal missed_progress
        if key.startswith("operations/") and "/events/" in key and missed_progress == 0:
            event = json.loads(raw)
            if event.get("type") == "progress" and event.get("payload") == {
                "stage": "decisions.apply",
                "recorded_state_seq": 1,
            }:
                missed_progress += 1
                raise DependencyUnavailable("test progress write unavailable")
        return await put_if_absent(key, raw)

    monkeypatch.setattr(local_service.store, "put_if_absent", miss_progress_once)

    if fail_apply:
        async def fail_fold(*_args):
            raise RuntimeError("test apply failed independently")

        monkeypatch.setattr(local_service, "_fold_derived", fail_fold)

    async with redis_runtime.lock(LOCK, settings.lock_ttl_ms):
        accepted = await http.post(URL, headers=SHORT, json=data)
        assert accepted.status_code == 202, accepted.text
        assert accepted.json()["payload"] == {"stage": "decisions.write"}
        assert await journal(http) == []
    closed = await operation(http, accepted, wait_ms=10000)
    assert missed_progress == 1
    assert closed["status"] == ("failed" if fail_apply else "succeeded"), closed
    assert closed["payload"] == {"stage": "decisions.apply", "recorded_state_seq": 1}
    items = await journal(http)
    assert [(item["type"], item["seq"]) for item in items] == [("sign.set", 1)]

    replay = await http.post(URL, headers=SHORT, json=data)
    assert replay.status_code == 202, replay.text
    assert replay.headers["operation-location"] == accepted.headers["operation-location"]
    assert await operation(http, replay) == closed
    assert await journal(http) == items
    head, _ = await local_service._read_head(JOB)
    if fail_apply:
        assert closed["error"]["code"] == "decision_apply_failed"
        assert closed["error"]["publication_status"] == "failed"
        assert closed["error"]["recorded_state_seq"] == 1
        assert head.state_seq == before.state_seq and head.derive_key == before.derive_key
        previous = await http.get(f"{BOOK}/builds/{before.build_key}", headers=HEADERS)
        assert previous.status_code == 200, previous.text
        assert {"derive_key": before.derive_key, "state_seq": 0} in previous.json()["derived"]
    else:
        assert closed["result"]["pending_state_seq"] == head.state_seq == 1
        assert closed["result"]["derive_key"] == head.derive_key != before.derive_key
        assert closed["result"]["build_key"] == head.build_key == before.build_key
    assert not await redis_runtime.held(LOCK)


@pytest.mark.parametrize("fault", ["before-save", "after-save", "uncertain-save", "first-notify"])
async def test_deferred_decision_registration_fault_preserves_publication(
    http, loaded, local_service, redis_runtime, settings, monkeypatch, fault,
):
    before, target = loaded
    data = decision(target)
    put_if_absent = local_service.store.put_if_absent
    publish = redis_runtime.publish
    store_get = local_service.store.get
    publish_decisions = local_service._publish_decisions
    hits = 0
    publications = 0
    unavailable_reads = 0
    saved_key = None

    async def faulty_save(key, raw):
        nonlocal hits, saved_key
        if key.startswith("operations/") and key.endswith("/op.json") and json.loads(raw)["kind"] == "book.decisions":
            if fault == "before-save":
                hits += 1
                raise DependencyUnavailable("test operation storage unavailable")
            if fault in {"after-save", "uncertain-save"} and hits == 0:
                hits += 1
                saved_key = key
                await put_if_absent(key, raw)
                raise DependencyUnavailable("test lost operation write acknowledgement")
        return await put_if_absent(key, raw)

    async def faulty_read(key):
        nonlocal unavailable_reads
        if fault == "uncertain-save" and key == saved_key and unavailable_reads == 0:
            unavailable_reads += 1
            raise DependencyUnavailable("test operation read after lost acknowledgement")
        return await store_get(key)

    async def faulty_publish(channel, message):
        nonlocal hits
        if fault == "first-notify" and channel.startswith("fas:op:") and message == "running" and hits == 0:
            hits += 1
            raise DependencyUnavailable("test operation notification unavailable")
        return await publish(channel, message)

    async def counted_publication(*args):
        nonlocal publications
        publications += 1
        return await publish_decisions(*args)

    monkeypatch.setattr(local_service, "_publish_decisions", counted_publication)
    monkeypatch.setattr(local_service.store, "put_if_absent", faulty_save)
    monkeypatch.setattr(local_service.store, "get", faulty_read)
    monkeypatch.setattr(redis_runtime, "publish", faulty_publish)
    no_202 = fault in {"before-save", "uncertain-save"}

    async with redis_runtime.lock(LOCK, settings.lock_ttl_ms):
        posted = await http.post(URL, headers=SHORT, json=data)
        assert hits == 1
        assert await journal(http) == []
        if no_202:
            assert posted.status_code == 504, posted.text
            pending = await http.post(URL, headers=SHORT, json=data)
            assert pending.status_code == 409, pending.text
            assert pending.json()["code"] == "request_in_progress"
        else:
            assert posted.status_code == 202, posted.text
            assert (await operation(http, posted))["payload"] == {"stage": "decisions.write"}

    if no_202:
        async with asyncio.timeout(10):
            while True:
                replay = await http.post(URL, headers=SHORT, json=data)
                if replay.status_code != 409:
                    break
                assert replay.json()["code"] == "request_in_progress"
                await asyncio.sleep(0.05)
        assert replay.status_code == 200, replay.text
        result = replay.json()
        # Prove that the detached task, not a read that triggers a fold, published.
        async with asyncio.timeout(10):
            while (await local_service._read_head(JOB))[0].state_seq != 1:
                await asyncio.sleep(0.05)
    else:
        finished = await operation(http, posted, wait_ms=10000)
        assert finished["status"] == "succeeded", finished
        result = finished["result"]
        replay = await http.post(URL, headers=SHORT, json=data)
        assert replay.status_code == 202
        assert replay.headers["operation-location"] == posted.headers["operation-location"]

    if fault == "uncertain-save":
        assert unavailable_reads == 1 and saved_key is not None
        op_id = saved_key.split("/")[1]
        closed = await http.get(f"/v1/operations/{op_id}", params={"wait_ms": 2000}, headers=HEADERS)
        assert closed.status_code == 200, closed.text
        original_op = closed.json()
        assert original_op["status"] == "succeeded", original_op
        assert original_op["payload"] == {"stage": "decisions.apply", "recorded_state_seq": 1}
        assert original_op["result"]["pending_state_seq"] == 1
        assert original_op["result"]["records"] == result["records"]

    items, head = await inspect_stage(http, local_service, replay)
    assert [(item["type"], item["seq"]) for item in items] == [("sign.set", 1)]
    assert publications == 1
    assert result["pending_state_seq"] == head.state_seq == 1
    assert result["results"][0]["record_seq"] == 1
    assert head.derive_key != before.derive_key


async def test_registration_fault_after_disconnect_keeps_the_original_write(
    http, loaded, local_service, redis_runtime, settings, monkeypatch,
):
    before, target = loaded
    saving_op = asyncio.Event()
    folding = asyncio.Event()
    finish_fold = asyncio.Event()
    put_if_absent = local_service.store.put_if_absent
    fold_coalesced = local_service._fold_coalesced

    async def fail_save(key, raw):
        if key.startswith("operations/") and key.endswith("/op.json") and json.loads(raw)["kind"] == "book.decisions":
            saving_op.set()
            raise DependencyUnavailable("test operation storage unavailable")
        return await put_if_absent(key, raw)

    async def pause_fold(job):
        folding.set()
        await finish_fold.wait()
        return await fold_coalesced(job)

    monkeypatch.setattr(local_service.store, "put_if_absent", fail_save)
    monkeypatch.setattr(local_service, "_fold_coalesced", pause_fold)
    settings.user_max_inflight = 1
    slot = f"fas:conc:user:{HEADERS['X-User-Id']}"
    data = decision(target)
    try:
        async with redis_runtime.lock(LOCK, settings.lock_ttl_ms):
            sent = asyncio.create_task(http.post(URL, headers=SHORT, json=data))
            try:
                await asyncio.wait_for(saving_op.wait(), 5)
            finally:
                sent.cancel()
                await asyncio.gather(sent, return_exceptions=True)
            pending = await http.post(URL, headers=SHORT, json=data)
            assert pending.status_code == 409, pending.text
            assert pending.json()["code"] == "request_in_progress"
            assert await journal(http) == []

        await asyncio.wait_for(folding.wait(), 5)
        assert await redis_runtime.redis.zcard(slot) == 1
        pending = await http.post(URL, headers=SHORT, json=data)
        assert pending.status_code == 409, pending.text
        assert pending.json()["code"] == "request_in_progress"
        assert (await local_service._read_head(JOB))[0].state_seq == before.state_seq
        assert [item["seq"] for item in await journal(http)] == [1]
    finally:
        finish_fold.set()
        await local_service.settle()

    assert await redis_runtime.redis.zcard(slot) == 0
    head, _ = await local_service._read_head(JOB)
    assert head.state_seq == 1 and head.derive_key != before.derive_key
    replay = await http.post(URL, headers=SHORT, json=data)
    assert replay.status_code == 200, replay.text
    assert replay.json()["pending_state_seq"] == head.state_seq
    assert (await http.post(URL, headers=SHORT, json=data)).json() == replay.json()
    assert [item["seq"] for item in await journal(http)] == [1]


async def test_fast_decision_preserves_preconditions_and_binding_conflicts(http, loaded, local_service):
    before, target = loaded
    data = decision(target)
    headers = {**HEADERS, "If-Match": f'"s-{before.state_seq}"'}
    posted = await http.post(URL, headers=headers, json=data)
    assert posted.status_code == 200, posted.text
    assert "operation-location" not in posted.headers
    body = posted.json()
    assert body["results"][0]["status"] == "accepted"
    assert body["pending_state_seq"] == body["results"][0]["record_seq"] == 1
    replay = await http.post(URL, headers=headers, json=data)
    assert replay.status_code == 200, replay.text
    assert replay.json() == body

    stale = await http.post(URL, headers={**headers, "Idempotency-Key": "stale"}, json=data)
    assert stale.status_code == 412, stale.text
    assert stale.json()["etag"] == "s-1"
    conflict = await http.post(
        URL, headers={**HEADERS, "Idempotency-Key": "conflict"}, json=decision(target, value="inflow"),
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["code"] == "binding_conflict"
    print({"if_match": (stale.status_code, stale.json()["etag"]), "conflict": conflict.status_code})
    assert len(await journal(http)) == 1
    items, head = await inspect_stage(http, local_service, posted)
    assert len(items) == head.state_seq == 1
    assert head.derive_key != before.derive_key


async def test_deferred_if_match_is_checked_under_the_lock(http, loaded, redis_runtime, settings):
    before, target = loaded
    earlier = await http.post(
        URL, headers={**HEADERS, "Idempotency-Key": "advance-version"}, json=decision(target),
    )
    assert earlier.status_code == 200, earlier.text
    advanced_seq = earlier.json()["pending_state_seq"]
    assert advanced_seq > before.state_seq
    records = await journal(http)
    async with redis_runtime.lock(LOCK, settings.lock_ttl_ms):
        response = await http.post(
            URL, headers={**SHORT, "If-Match": f'"s-{before.state_seq}"'}, json=decision(target, value="inflow"),
        )
        assert response.status_code == 202, response.text
        running = await operation(http, response)
        assert running["payload"] == {"stage": "decisions.write"}

    failed = await operation(http, response, wait_ms=10000)
    assert failed["status"] == "failed", failed
    assert failed["error"]["code"] == "precondition_failed"
    assert failed["error"]["status"] == 412
    assert failed["error"]["etag"] == f"s-{advanced_seq}"
    assert await journal(http) == records
    print({"http": response.status_code, "outcome": failed["status"],
           "error_status": failed["error"]["status"], "etag": failed["error"]["etag"],
           "journal": [(item["seq"], item["type"]) for item in records]})


async def test_load_is_a_distinct_operation(http, local_service, redis_runtime, settings):
    data = decision("book", kind="concept.absent", value="debt_service")
    async with redis_runtime.lock(LOCK, settings.lock_ttl_ms):
        accepted = await http.post(URL, headers=SHORT, json=data)
        assert accepted.status_code == 202, accepted.text
        loading = await operation(http, accepted)
        assert loading["kind"] == "book.load"
        assert loading["status"] == "running"
        assert await journal(http) == []
        assert (await local_service._read_head(JOB))[0] is None
        print({"http": accepted.status_code, "operation": loading["kind"], "status": loading["status"],
               "journal": [], "book": None})

    done = await operation(http, accepted, wait_ms=10000)
    assert done["status"] == "succeeded", done
    assert await journal(http) == []
    replay = await http.post(URL, headers=HEADERS, json=data)
    assert replay.status_code == 202, replay.text
    assert await operation(http, replay) == done
    posted = await http.post(URL, headers={**HEADERS, "Idempotency-Key": "after-load"}, json=data)
    assert posted.status_code == 200, posted.text
    assert posted.json()["results"][0]["status"] == "accepted"
    items, head = await inspect_stage(http, local_service, posted)
    assert len(items) == head.state_seq == 1


async def test_disconnect_does_not_release_pending_key(http, loaded, local_service, redis_runtime, settings, monkeypatch):
    _, target = loaded
    data = decision(target)
    entered = asyncio.Event()
    original_write = local_service._write_decisions

    async def watched_write(*args):
        entered.set()
        return await original_write(*args)

    monkeypatch.setattr(local_service, "_write_decisions", watched_write)
    async with redis_runtime.lock(LOCK, settings.lock_ttl_ms):
        sent = asyncio.create_task(http.post(URL, headers=SHORT, json=data))
        try:
            await asyncio.wait_for(entered.wait(), 5)
        finally:
            sent.cancel()
            await asyncio.gather(sent, return_exceptions=True)
        async with asyncio.timeout(5):
            while True:
                replay = await http.post(URL, headers=SHORT, json=data)
                if replay.status_code == 202:
                    break
                assert replay.status_code == 409, replay.text
                assert replay.json()["code"] == "request_in_progress"
                await asyncio.sleep(0.05)
        assert await journal(http) == []
        assert (await operation(http, replay))["payload"]["stage"] == "decisions.write"

    assert (await operation(http, replay, wait_ms=10000))["status"] == "succeeded"
    assert len(await journal(http)) == 1
    assert not await redis_runtime.held(LOCK)


@pytest.mark.parametrize(
    ("status", "code", "retry_after"),
    [(503, "dependency_unavailable", "3"), (504, "deadline_exceeded", "1"), (500, "internal_error", None)],
)
async def test_decisions_keep_http_problem_contract(
    http, loaded, local_service, redis_runtime, monkeypatch, caplog, status, code, retry_after,
):
    _, target = loaded
    request_id = f"decisions-problem-{status}"
    headers = {**HEADERS, "X-Request-Id": request_id}
    private_detail = "synthetic decision write exception"

    async def fail_write(*_args):
        if status == 503:
            raise DependencyUnavailable("decision store unavailable", extra={"retry_after": 3})
        raise RuntimeError(private_detail)

    async def slow_rate_limit(*_args):
        await asyncio.Event().wait()

    if status == 504:
        monkeypatch.setattr(redis_runtime, "rate_limit", slow_rate_limit)
        headers["X-FAS-Deadline-Ms"] = "100"
    else:
        monkeypatch.setattr(local_service, "_apply_decisions", fail_write)

    with caplog.at_level(logging.ERROR):
        response = await http.post(URL, headers=headers, json=decision(target))
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers.get("retry-after") == retry_after
    body = response.json()
    assert body["code"] == code
    assert body["retryable"] is (status != 500)
    assert body["instance"] == response.headers["x-request-id"] == request_id
    assert private_detail not in response.text
    failures = [record for record in caplog.records if record.levelno >= logging.ERROR]
    if status == 500:
        [record] = failures
        assert request_id in record.getMessage()
        assert "/v1/books/{job_id}/decisions" in record.getMessage()
        assert record.exc_info is not None and str(record.exc_info[1]) == private_detail
    else:
        assert failures == []
    print({"http": status, "code": code, "retryable": body["retryable"],
           "retry_after": retry_after, "error_logs": len(failures)})
    assert await local_service.list_decisions(JOB) == {"items": [], "next_page_token": None}


@pytest.mark.parametrize("prefer_async", [False, True])
@pytest.mark.parametrize("explicit_floor", [False, True])
async def test_analysis_never_enqueues_before_recorded_decision_is_published(
    http, loaded, local_service, settings, monkeypatch, prefer_async, explicit_floor,
):
    from finance_analysis.adapters.queue.jobs import TaskiqJobs

    before, target = loaded
    applied = asyncio.Event()
    resume = asyncio.Event()
    original_fold = local_service._fold_coalesced
    original_summary = local_service.builder.summary

    async def hold_fold(job_id):
        applied.set()
        await resume.wait()
        return await original_fold(job_id)

    async def offline_builder(*args, **kwargs):
        raise DependencyUnavailable("test builder offline")

    monkeypatch.setattr(local_service, "_fold_coalesced", hold_fold)
    jobs = await TaskiqJobs.open(settings)
    await jobs.startup()
    local_service.jobs = jobs
    try:
        recorded = await http.post(URL, headers=SHORT, json=decision(target))
        assert recorded.status_code == 202, recorded.text
        assert applied.is_set()
        assert recorded.json()["payload"]["recorded_state_seq"] == 1
        assert (await local_service._read_head(JOB))[0].state_seq == before.state_seq == 0

        monkeypatch.setattr(local_service.builder, "summary", offline_builder)
        data = {"type": "ratios", "metrics": ["gross_margin"]}
        if explicit_floor:
            data["min_state_seq"] = 1
        headers = {**SHORT, "Idempotency-Key": "floor-analysis"}
        if prefer_async:
            headers["Prefer"] = "respond-async"
        checked = await http.post(f"{BOOK}/analyses", json=data, headers=headers)
        if checked.status_code == 202:
            print("unexpected analysis pin:", checked.json()["payload"].get("stage_args"))
        assert checked.status_code == 409, checked.text
        assert checked.json()["code"] == "request_in_progress"
        assert checked.json()["min_state_seq"] == 1
        assert checked.json()["state_seq"] == 0
        assert checked.headers["retry-after"] == "1"
        assert await local_service.list_ops(kind="analysis", job_id=JOB, status=None) == []

        resume.set()
        monkeypatch.setattr(local_service.builder, "summary", original_summary)
        closed = await operation(http, recorded, wait_ms=10000)
        assert closed["status"] == "succeeded"
        monkeypatch.setattr(local_service.builder, "summary", offline_builder)
        queued = await http.post(f"{BOOK}/analyses", json=data, headers={**headers, "Prefer": "respond-async"})
        assert queued.status_code == 202, queued.text
        args = queued.json()["payload"]["stage_args"]
        now, _ = await local_service._read_head(JOB)
        assert args["state_seq"] == now.state_seq == 1
        assert args["derive_key"] == now.derive_key != before.derive_key
    finally:
        resume.set()
        await local_service.settle()
        local_service.jobs = None
        await jobs.shutdown()


async def test_untracked_record_is_not_acknowledged_as_published(
    http, loaded, local_service, monkeypatch,
):
    before, target = loaded
    original_save = local_service.store.put_if_absent
    original_fold = local_service._fold_coalesced
    folding = asyncio.Event()
    resume = asyncio.Event()

    async def unavailable_op(key, raw):
        if key.startswith("operations/") and key.endswith("/op.json") and json.loads(raw)["kind"] == "book.decisions":
            raise DependencyUnavailable("test operation storage unavailable")
        return await original_save(key, raw)

    async def hold_fold(job_id):
        folding.set()
        await resume.wait()
        return await original_fold(job_id)

    monkeypatch.setattr(local_service.store, "put_if_absent", unavailable_op)
    monkeypatch.setattr(local_service, "_fold_coalesced", hold_fold)
    data = decision(target)
    try:
        early = await http.post(URL, headers=SHORT, json=data)
        assert folding.is_set()
        assert [record["seq"] for record in await journal(http)] == [1]
        assert (await local_service._read_head(JOB))[0].state_seq == before.state_seq == 0
        assert early.status_code == 504, early.text
        pending = await http.post(URL, headers=SHORT, json=data)
        assert pending.status_code == 409, pending.text
        assert pending.json()["code"] == "request_in_progress"

        resume.set()
        await local_service.settle()
        replay = await http.post(URL, headers=SHORT, json=data)
        assert replay.status_code == 200, replay.text
        assert replay.json()["results"][0]["status"] == "accepted"
        assert replay.json()["pending_state_seq"] == (await local_service._read_head(JOB))[0].state_seq == 1
        assert (await http.post(URL, headers=SHORT, json=data)).json() == replay.json()
        assert [record["seq"] for record in await journal(http)] == [1]
    finally:
        resume.set()
        await local_service.settle()



async def test_disconnected_decision_renews_its_key_during_publication(
    http, loaded, local_service, redis_runtime, monkeypatch,
):
    _before, target = loaded
    store_put = local_service.store.put_if_absent
    fold = local_service._fold_coalesced
    entered = asyncio.Event()
    resume = asyncio.Event()
    calls = 0

    async def unavailable_op(key, raw):
        if key.startswith("operations/") and key.endswith("/op.json") and json.loads(raw)["kind"] == "book.decisions":
            raise DependencyUnavailable("test operation storage unavailable")
        return await store_put(key, raw)

    async def pause_fold(job_id):
        nonlocal calls
        calls += 1
        entered.set()
        await resume.wait()
        return await fold(job_id)

    monkeypatch.setattr(redis_runtime, "_idem_pending_ttl", lambda: 1)
    monkeypatch.setattr(local_service.store, "put_if_absent", unavailable_op)
    monkeypatch.setattr(local_service, "_fold_coalesced", pause_fold)
    data = decision(target)
    different = decision(target, value="inflow")
    different["decisions"][0]["expected_seq"] = 1
    try:
        timeout = await http.post(URL, headers=SHORT, json=data)
        assert timeout.status_code == 504, timeout.text
        assert entered.is_set()
        # The original reservation would have expired twice by now.
        await asyncio.sleep(2.1)
        for body, status, code in ((data, 409, "request_in_progress"), (different, 422, "idempotency_key_reused")):
            pending = await http.post(URL, headers=SHORT, json=body)
            assert pending.status_code == status and pending.json()["code"] == code
        assert [event["seq"] for event in await journal(http)] == [1]
    finally:
        resume.set()
        await local_service.settle()
    replay = await http.post(URL, headers=SHORT, json=data)
    assert replay.status_code == 200 and replay.json()["pending_state_seq"] == 1
    await asyncio.sleep(0.4)
    assert (await http.post(URL, headers=SHORT, json=data)).json() == replay.json()
    assert calls == 1


async def test_old_idempotency_owner_cannot_abort_or_overwrite_replacement(redis_runtime):
    actor = Actor("alex", "desk")
    args = (actor, "POST", URL, "new-lease", b"same")
    key = f"fas:idem:alex:desk:POST:{URL}:new-lease"
    assert await redis_runtime.idem_begin(*args, owner="first") is None
    # Model expiry/reacquisition, even with the exact original body.
    await redis_runtime.redis.delete(key)
    assert await redis_runtime.idem_begin(*args, owner="second") is None
    assert json.loads(await redis_runtime.redis.get(key))["owner"] == "second"
    await redis_runtime.idem_finish(*args, {"wrong": True}, 200, owner="first")
    await redis_runtime.idem_abort(*args, owner="first")
    assert json.loads(await redis_runtime.redis.get(key))["owner"] == "second"
    await redis_runtime.idem_finish(*args, {"right": True}, 200, owner="second")
    assert (await redis_runtime.idem_begin(*args, owner="third"))["response"] == {"right": True}


@pytest.mark.parametrize("publication_status", ["failed", "unconfirmed"])
async def test_untracked_publication_failure_reports_recorded_not_applied(
    http, loaded, local_service, monkeypatch, publication_status,
):
    before, target = loaded
    save = local_service.store.put_if_absent
    entered = asyncio.Event()
    resume = asyncio.Event()
    read_head = local_service._read_head
    failed_fold = False
    calls = 0

    async def unavailable_op(key, raw):
        if key.startswith("operations/") and key.endswith("/op.json") and json.loads(raw)["kind"] == "book.decisions":
            raise DependencyUnavailable("test operation storage unavailable")
        return await save(key, raw)

    async def fail_fold(job_id):
        nonlocal calls, failed_fold
        calls += 1
        entered.set()
        await resume.wait()
        failed_fold = True
        raise DependencyUnavailable("test derived storage unavailable")

    async def check_head(job_id):
        if failed_fold and publication_status == "unconfirmed":
            raise OSError("test published head unavailable")
        return await read_head(job_id)

    monkeypatch.setattr(local_service.store, "put_if_absent", unavailable_op)
    monkeypatch.setattr(local_service, "_fold_coalesced", fail_fold)
    monkeypatch.setattr(local_service, "_read_head", check_head)
    data = decision(target)
    try:
        response = await http.post(URL, headers=SHORT, json=data)
        assert response.status_code == 504, response.text
        assert entered.is_set()
        pending = await http.post(URL, headers=SHORT, json=data)
        assert pending.status_code == 409, pending.text
    finally:
        resume.set()
        await local_service.settle()

    for _ in range(2):
        failed = await http.post(URL, headers=SHORT, json=data)
        assert failed.status_code == 503, failed.text
        assert failed.headers["content-type"] == "application/problem+json"
        assert failed.json()["code"] == "decision_apply_failed"
        assert failed.json()["recorded_state_seq"] == 1
        assert failed.json()["publication_status"] == publication_status
        assert "results" not in failed.json()
    assert calls == 1
    assert [event["seq"] for event in await journal(http)] == [1]
    # The old published snapshot is still usable, not overwritten under a failed fold.
    monkeypatch.setattr(local_service, "_read_head", read_head)
    assert (await read_head(JOB))[0] == before
    build = await http.get(f"{BOOK}/builds/{before.build_key}", headers=HEADERS)
    assert build.status_code == 200, build.text



async def test_analysis_flights_do_not_share_a_snapshot_across_publication(
    http, loaded, local_service, settings, monkeypatch,
):
    from finance_analysis.adapters.queue.jobs import TaskiqJobs

    before, target = loaded
    prior = asyncio.Event()
    unblock = asyncio.Event()
    begin = local_service.begin_analysis_stage

    async def controlled_begin(*args, state_seq, **kwargs):
        if state_seq == before.state_seq:
            prior.set()
            await unblock.wait()
        return await begin(*args, state_seq=state_seq, **kwargs)

    monkeypatch.setattr(local_service, "begin_analysis_stage", controlled_begin)
    jobs = await TaskiqJobs.open(settings)
    await jobs.startup()
    local_service.jobs = jobs
    data = {"type": "ratios", "metrics": ["gross_margin"], "build_key": before.build_key}
    headers = {**HEADERS, "Prefer": "respond-async"}
    path = f"{BOOK}/analyses"
    old_request = asyncio.create_task(http.post(path, json=data, headers={**headers, "Idempotency-Key": "pre"}))
    try:
        await asyncio.wait_for(prior.wait(), 10)
        written = await http.post(URL, json=decision(target), headers=HEADERS)
        assert written.status_code == 200 and written.json()["pending_state_seq"] == before.state_seq + 1
        # Same operation arguments and build, but a new request after publication.
        newer = await http.post(
            path, json=data, headers={**headers, "Idempotency-Key": "post", "X-FAS-Deadline-Ms": "1500"},
        )
        assert newer.status_code == 202, newer.text
        assert newer.json()["payload"]["stage_args"]["state_seq"] == before.state_seq + 1
        unblock.set()
        old = await old_request
        assert old.status_code == 202 and old.json()["id"] != newer.json()["id"]
        assert old.json()["payload"]["stage_args"]["state_seq"] == before.state_seq
        replay = await http.post(path, json=data, headers={**headers, "Idempotency-Key": "pre"})
        assert replay.status_code == 202 and replay.json() == old.json()
    finally:
        unblock.set()
        await asyncio.gather(old_request, return_exceptions=True)
        local_service.jobs = None
        await jobs.shutdown()


@pytest.mark.parametrize("failure", ["after-write", "before-write", "head-unavailable"])
async def test_tracked_decision_proves_publication(http, loaded, local_service, monkeypatch, failure):
    before, target = loaded
    entered = asyncio.Event()
    resume = asyncio.Event()
    fold = local_service._fold_coalesced
    read_head = local_service._read_head
    unreadable = False

    async def broken_fold(job):
        nonlocal unreadable
        entered.set()
        await resume.wait()
        if failure != "before-write":
            await fold(job)
        unreadable = failure == "head-unavailable"
        raise OSError("fold interrupted")

    async def read(job):
        if unreadable:
            raise OSError("head unavailable")
        return await read_head(job)

    monkeypatch.setattr(local_service, "_fold_coalesced", broken_fold)
    monkeypatch.setattr(local_service, "_read_head", read)
    data = decision(target)
    try:
        first = await http.post(URL, headers=SHORT, json=data)
        assert first.status_code == 202 and entered.is_set(), first.text
        assert (await read_head(JOB))[0].state_seq == before.state_seq == 0
        assert [item["seq"] for item in await journal(http)] == [1]
        replay = await http.post(URL, headers=SHORT, json=data)
        assert replay.status_code == 202 and replay.json() == first.json()
    finally:
        resume.set()
        await local_service.settle()

    terminal = await operation(http, first)
    head, _ = await read_head(JOB)
    assert terminal["kind"] == "book.decisions"
    assert terminal["payload"]["recorded_state_seq"] == 1
    if failure == "after-write":
        assert terminal["status"] == "succeeded", terminal
        assert terminal["result"]["pending_state_seq"] == head.state_seq == 1
        assert terminal["result"]["derive_key"] == head.derive_key
        assert terminal["result"]["build_key"] == head.build_key
    else:
        assert terminal["status"] == "failed", terminal
        assert head.state_seq == (0 if failure == "before-write" else 1)
        assert terminal["error"]["publication_status"] == ("failed" if failure == "before-write" else "unconfirmed")
    assert [item["seq"] for item in await journal(http)] == [1]
    replay = await http.post(URL, headers=HEADERS, json=data)
    assert replay.status_code == 202 and replay.json() == first.json()
    assert replay.headers["operation-location"] == first.headers["operation-location"]
    assert await operation(http, replay) == terminal


@pytest.mark.parametrize("prefer_async", [False, True])
@pytest.mark.parametrize("floor", [0, 1])
async def test_analysis_version_barrier_precedes_book_load(
    http, local_service, redis_runtime, settings, prefer_async, floor,
):
    data = {"type": "ratios", "metrics": ["gross_margin"], "min_state_seq": floor}
    headers = {**SHORT, "Idempotency-Key": "initial-analysis"}
    if prefer_async:
        headers["Prefer"] = "respond-async"
    async with redis_runtime.lock(LOCK, settings.lock_ttl_ms):
        response = await http.post(f"{BOOK}/analyses", headers=headers, json=data)
        assert response.status_code == 409, response.text
        assert response.json()["code"] == "request_in_progress"
        assert response.json()["min_state_seq"] == floor
        assert response.json()["state_seq"] is None
        assert await journal(http) == []
        assert await local_service.list_ops(kind="analysis", job_id=JOB, status=None) == []
        no_floor = await http.post(
            f"{BOOK}/analyses", headers={**headers, "Idempotency-Key": "no-floor"},
            json={key: value for key, value in data.items() if key != "min_state_seq"},
        )
        assert no_floor.status_code == 202, no_floor.text
        assert no_floor.json()["kind"] == "book.load"
    assert (await operation(http, no_floor, wait_ms=10000))["status"] == "succeeded"
    assert (await local_service._read_head(JOB))[0].state_seq == 0


@pytest.mark.parametrize("mixed", [False, True])
async def test_duplicate_decision_reports_the_original_question(http, loaded, local_service, monkeypatch, mixed):
    _, target = loaded
    read_head = local_service._read_head
    broken = False

    async def fail_fold(job):
        nonlocal broken
        broken = True
        raise OSError("publication failed")

    async def read(job):
        if broken:
            raise OSError("head unavailable")
        return await read_head(job)

    monkeypatch.setattr(local_service, "_fold_coalesced", fail_fold)
    monkeypatch.setattr(local_service, "_read_head", read)
    first_data = decision(target)
    first_data["decisions"][0]["question_id"] = "a" * 40
    first = await http.post(URL, headers=HEADERS, json=first_data)
    assert first.status_code == 202, first.text
    assert (await operation(http, first, wait_ms=10000))["status"] == "failed"

    async def offline_builder(*args, **kwargs):
        raise DependencyUnavailable("test builder offline")

    monkeypatch.setattr(local_service.builder, "summary", offline_builder)
    broken = False
    data = decision(target)
    data["decisions"][0]["question_id"] = "b" * 40
    if mixed:
        data["decisions"].extend(decision("book", kind="concept.absent", value="debt_service")["decisions"])
    headers = {**HEADERS, "Idempotency-Key": "duplicate"}
    accepted = await http.post(URL, headers=headers, json=data)
    assert accepted.status_code == 202, accepted.text
    failed = await operation(http, accepted, wait_ms=10000)
    assert failed["status"] == "failed", failed
    assert failed["payload"].get("recorded_state_seq") == (2 if mixed else None)
    assert failed["error"].get("recorded_state_seq") == (2 if mixed else None)
    [duplicate] = failed["error"]["results"]
    assert duplicate["duplicate"] is True
    assert duplicate["record_seq"] == 1
    assert duplicate["question_id"] == "a" * 40
    events = await journal(http)
    assert [item["seq"] for item in events] == ([1, 2] if mixed else [1])
    assert events[0]["question_id"] == "a" * 40
    assert (await read_head(JOB))[0].state_seq == 0
    replay = await http.post(URL, headers=headers, json=data)
    assert replay.status_code == 202 and replay.json() == accepted.json()
    assert await operation(http, replay) == failed


@pytest.mark.parametrize("fails", [False, True])
async def test_background_decision_holds_user_slot(http, loaded, local_service, settings, monkeypatch, fails):
    from finance_analysis.adapters.builder.fixture import FixtureBuilder
    from finance_analysis.adapters.redis import runtime
    from tests.conftest import BUILDER_ROOT

    settings.user_max_inflight = 1
    monkeypatch.setattr(runtime, "_USER_INFLIGHT_STALE_SEC", 1)
    _, target = loaded
    other_job = "a" * 64
    fixture_dir = FixtureBuilder._dir
    monkeypatch.setattr(FixtureBuilder, "_dir", lambda self, job: (
        BUILDER_ROOT / JOB if job == other_job else fixture_dir(self, job)
    ))
    sibling = f"/v1/books/{other_job}"
    await local_service.ensure(other_job, Actor(), wait_sec=60)
    entered = asyncio.Event()
    resume = asyncio.Event()
    fold = local_service._fold_coalesced

    async def hold_fold(job):
        if job == JOB:
            entered.set()
            await resume.wait()
            if fails:
                raise OSError("fold failed")
        return await fold(job)

    monkeypatch.setattr(local_service, "_fold_coalesced", hold_fold)
    data = decision(target)
    sibling_data = decision("book", kind="concept.absent", value="debt_service")
    try:
        accepted = await http.post(URL, headers=SHORT, json=data)
        assert accepted.status_code == 202 and entered.is_set(), accepted.text
        replay = await http.post(URL, headers=SHORT, json=data)
        assert replay.status_code == 202 and replay.json() == accepted.json()
        assert (await operation(http, accepted))["status"] == "running"
        # Keep the fold blocked past one lease lifetime.
        await asyncio.sleep(1.1)
        headers = {**SHORT, "Idempotency-Key": "sibling"}
        denied = await http.post(f"{sibling}/decisions", headers=headers, json=sibling_data)
        assert denied.status_code == 429, denied.text
        assert denied.json()["code"] == "too_many_inflight"
        allowed = await http.post(
            f"{sibling}/decisions", headers={**HEADERS, "X-User-Id": "bob"}, json=sibling_data,
        )
        assert allowed.status_code == 200, allowed.text
        assert allowed.json()["pending_state_seq"] == 1
        previous = allowed.json()["results"][0]["record_seq"]
    finally:
        resume.set()
        await local_service.settle()
    completed = await operation(http, accepted)
    assert completed["status"] == ("failed" if fails else "succeeded")
    assert [item["seq"] for item in await journal(http)] == [1]
    assert (await local_service._read_head(JOB))[0].state_seq == (0 if fails else 1)
    sibling_data["decisions"][0].update(value="revenue", expected_seq=previous)
    response = await http.post(f"{sibling}/decisions", headers={**HEADERS, "Idempotency-Key": "sibling"}, json=sibling_data)
    assert response.status_code == 200, response.text
    assert response.json()["results"][0]["status"] == "accepted"
    assert response.json()["pending_state_seq"] == 2


async def test_published_decision_is_pinned_by_analysis_worker(http, loaded, local_service, task_workers):
    before, target = loaded
    data = decision(target)
    posted = await http.post(URL, headers=HEADERS, json=data)
    assert posted.status_code == 200, posted.text
    head, _ = await local_service._read_head(JOB)
    assert posted.json()["pending_state_seq"] == head.state_seq == 1
    assert [item["seq"] for item in await journal(http)] == [1]
    assert head.derive_key != before.derive_key
    replay = await http.post(URL, headers=HEADERS, json=data)
    assert replay.status_code == 200 and replay.json() == posted.json()

    headers = {**HEADERS, "Prefer": "respond-async", "Idempotency-Key": "worker-analysis"}
    args = {"type": "ratios", "metrics": ["gross_margin"], "min_state_seq": 1}
    queued = await http.post(f"{BOOK}/analyses", headers=headers, json=args)
    assert queued.status_code == 202, queued.text
    pinned = queued.json()["payload"]["stage_args"]
    assert pinned["state_seq"] == head.state_seq and pinned["derive_key"] == head.derive_key
    async with asyncio.timeout(45):
        while (done := await operation(http, queued, wait_ms=10000))["status"] in {"queued", "running"}:
            pass
    assert done["status"] == "succeeded", done
    replay = await http.post(f"{BOOK}/analyses", headers=headers, json=args)
    assert replay.status_code == 202 and replay.json() == queued.json()
    assert await operation(http, queued) == done


async def test_pending_builder_refresh_does_not_pin_analysis_to_old_build(
    http, loaded, local_service, monkeypatch, tmp_path,
):
    import shutil

    from finance_analysis.adapters.queue.jobs import TaskiqJobs

    before, target = loaded
    posted = await http.post(URL, headers=HEADERS, json=decision(target))
    assert posted.status_code == 200, posted.text
    assert posted.json()["pending_state_seq"] == 1
    fixture = local_service.builder
    shutil.copytree(fixture.root / JOB, tmp_path / JOB)
    graph = tmp_path / JOB / "graph.json"
    graph.write_bytes(graph.read_bytes() + b"\n")
    monkeypatch.setattr(fixture, "root", tmp_path)
    entered = asyncio.Event()
    release = asyncio.Event()
    load = local_service._load_under_lock

    async def slow_load(*args, **kwargs):
        entered.set()
        await release.wait()
        return await load(*args, **kwargs)

    monkeypatch.setattr(local_service, "_load_under_lock", slow_load)
    jobs = await TaskiqJobs.open(local_service.settings)
    await jobs.startup()
    local_service.jobs = jobs
    try:
        data = {"type": "ratios", "metrics": ["gross_margin"], "min_state_seq": 1}
        headers = {**SHORT, "Idempotency-Key": "refresh-analysis", "Prefer": "respond-async"}
        asked = await http.post(f"{BOOK}/analyses", json=data, headers=headers)
        assert entered.is_set()
        assert asked.status_code == 409, asked.text
        assert asked.json()["code"] == "request_in_progress"
        assert asked.json()["min_state_seq"] == asked.json()["state_seq"] == 1
        assert asked.headers["Retry-After"] == "1"
        assert await local_service.list_ops(kind="analysis", job_id=JOB, status=None) == []
        loads = await local_service.list_ops(kind="book.load", job_id=JOB, status=None)
        assert len(loads) == 1
        release.set()
        finished = await http.get(f"/v1/operations/{loads[0]['id']}", params={"wait_ms": 10000}, headers=HEADERS)
        assert finished.json()["status"] == "succeeded", finished.text
        rerun = await http.post(f"{BOOK}/analyses", json=data, headers=headers)
        assert rerun.status_code == 202, rerun.text
        assert rerun.json()["kind"] == "analysis"
        stage = rerun.json()["payload"]["stage_args"]
        current, _ = await local_service._read_head(JOB)
        assert stage["build_key"] == current.build_key != before.build_key
        assert stage["state_seq"] == current.state_seq == 1
    finally:
        release.set()
        await local_service.settle()
        local_service.jobs = None
        await jobs.shutdown()


async def test_recovery_publishes_durable_seq_while_original_fold_is_blocked(
    http, loaded, local_service, redis_runtime, settings, monkeypatch,
):
    before, target = loaded
    op_key = None
    lost_read = False
    release = asyncio.Event()
    entered = asyncio.Event()
    put = local_service.store.put_if_absent
    get = local_service.store.get
    fold = local_service._fold_coalesced
    folds = 0

    async def save_without_ack(key, raw):
        nonlocal op_key
        if op_key is None and key.startswith("operations/") and key.endswith("/op.json"):
            assert json.loads(raw)["kind"] == "book.decisions"
            op_key = key
            await put(key, raw)
            raise DependencyUnavailable("test lost operation write acknowledgement")
        return await put(key, raw)

    async def fail_first_read(key):
        nonlocal lost_read
        if key == op_key and not lost_read:
            lost_read = True
            raise DependencyUnavailable("test operation store temporarily unavailable")
        return await get(key)

    async def slow_fold(job):
        nonlocal folds
        folds += 1
        entered.set()
        await release.wait()
        return await fold(job)

    monkeypatch.setattr(local_service.store, "put_if_absent", save_without_ack)
    monkeypatch.setattr(local_service.store, "get", fail_first_read)
    monkeypatch.setattr(local_service, "_fold_coalesced", slow_fold)
    data = decision(target)
    try:
        async with redis_runtime.lock(LOCK, settings.lock_ttl_ms):
            posted = await http.post(URL, headers=SHORT, json=data)
            assert posted.status_code == 504, posted.text
            assert op_key and lost_read
        await asyncio.wait_for(entered.wait(), 5)
        assert (await local_service._read_head(JOB))[0] == before
        assert [item["seq"] for item in await journal(http)] == [1]
        location = f"/v1/operations/{op_key.split('/')[1]}"
        async with asyncio.timeout(5):
            while True:
                checked = await http.get(location, headers=HEADERS)
                assert checked.status_code == 200, checked.text
                state = checked.json()
                if state["payload"].get("recorded_state_seq") is not None:
                    break
                await asyncio.sleep(0.05)
        assert state["status"] == "running"
        assert state["payload"] == {"stage": "decisions.apply", "recorded_state_seq": 1}
    finally:
        release.set()
        await local_service.settle()

    done = await http.get(location, headers=HEADERS)
    assert done.json()["status"] == "succeeded"
    assert folds == 1
    replay = await http.post(URL, headers=HEADERS, json=data)
    assert replay.status_code == 200 and replay.json()["pending_state_seq"] == 1


@pytest.mark.parametrize(("expected", "after_save"), [(200, False), (200, True), (202, False), (503, False)])
async def test_transient_redis_error_does_not_lose_decision_response(
    http, loaded, local_service, redis_runtime, monkeypatch, expected, after_save,
):
    from redis.exceptions import ConnectionError as RedisConnectionError

    from finance_analysis.adapters.redis.runtime import _FINISH_PENDING

    _before, target = loaded
    eval_script = redis_runtime.redis.eval
    saves = 0
    release = asyncio.Event()
    fold = local_service._fold_coalesced

    async def transient_eval(script, *args):
        nonlocal saves
        if script == _FINISH_PENDING:
            saves += 1
            if saves == 1:
                if after_save:
                    await eval_script(script, *args)
                raise RedisConnectionError("test first finalization unavailable")
        return await eval_script(script, *args)

    async def slow_fold(job):
        await release.wait()
        return await fold(job)

    async def fail_fold(job):
        raise DependencyUnavailable("test derived storage unavailable")

    async def fail_register(key, raw):
        if key.startswith("operations/") and key.endswith("/op.json"):
            raise DependencyUnavailable("test operation storage unavailable")
        return await put(key, raw)

    monkeypatch.setattr(redis_runtime.redis, "eval", transient_eval)
    if expected == 202:
        monkeypatch.setattr(local_service, "_fold_coalesced", slow_fold)
    if expected == 503:
        put = local_service.store.put_if_absent
        monkeypatch.setattr(local_service.store, "put_if_absent", fail_register)
        monkeypatch.setattr(local_service, "_fold_coalesced", fail_fold)

    data = decision(target)
    headers = SHORT if expected == 202 else HEADERS
    try:
        first = await http.post(URL, headers={**headers, "X-Request-Id": "first"}, json=data)
        assert first.status_code == expected, first.text
        again = await http.post(URL, headers={**headers, "X-Request-Id": "again"}, json=data)
        assert again.status_code == expected, again.text
        if expected == 503:
            assert first.json()["instance"] == first.headers["X-Request-Id"] == "first"
            assert again.json()["instance"] == again.headers["X-Request-Id"] == "again"
            assert "Retry-After" not in first.headers and "Retry-After" not in again.headers
            assert again.json()["recorded_state_seq"] == first.json()["recorded_state_seq"] == 1
        else:
            assert first.json() == again.json()
        if expected == 202:
            assert first.headers["Operation-Location"] == again.headers["Operation-Location"]
        assert saves == 2
    finally:
        release.set()
        await local_service.settle()
    assert [item["seq"] for item in await journal(http)] == [1]


async def test_user_slot_logs_loss_and_keeps_renewing_after_transient_error(redis_runtime, monkeypatch, caplog):
    from redis.exceptions import ConnectionError as RedisConnectionError

    from finance_analysis.adapters.redis import runtime

    actor = Actor("alex", "desk")
    key = "fas:conc:user:alex"
    monkeypatch.setattr(runtime, "_USER_INFLIGHT_STALE_SEC", 1)
    actual_eval = redis_runtime.redis.eval
    renewed = asyncio.Event()
    lost = asyncio.Event()
    renewals = 0

    async def controlled_eval(script, *args):
        nonlocal renewals
        if script != runtime._RENEW_USER_SLOT:
            return await actual_eval(script, *args)
        renewals += 1
        if renewals == 1:
            raise RedisConnectionError("test transient renewal failure")
        result = await actual_eval(script, *args)
        (renewed if result else lost).set()
        return result

    monkeypatch.setattr(redis_runtime.redis, "eval", controlled_eval)
    async with redis_runtime.user_inflight(actor):
        await asyncio.wait_for(renewed.wait(), 4)
        assert renewals >= 2
        assert await redis_runtime.redis.zcard(key) == 1
        await redis_runtime.redis.delete(key)
        await asyncio.wait_for(lost.wait(), 4)
        assert any("Redis больше не хранит слот" in record.getMessage() for record in caplog.records)


async def test_untracked_all_duplicate_503_identifies_original_question_without_a_new_seq(
    http, loaded, local_service, monkeypatch,
):
    _before, target = loaded
    put = local_service.store.put_if_absent

    async def unavailable_op(key, raw):
        if key.startswith("operations/") and key.endswith("/op.json"):
            raise DependencyUnavailable("test operation storage unavailable")
        return await put(key, raw)

    async def unavailable_fold(job):
        raise DependencyUnavailable("test publication unavailable")

    monkeypatch.setattr(local_service.store, "put_if_absent", unavailable_op)
    monkeypatch.setattr(local_service, "_fold_coalesced", unavailable_fold)
    original = decision(target)
    original["decisions"][0]["question_id"] = "a" * 40
    failed = await http.post(URL, headers=HEADERS, json=original)
    assert failed.status_code == 503 and failed.json()["recorded_state_seq"] == 1

    async def unavailable_builder(*args, **kwargs):
        # Otherwise ensure() itself publishes the prior decision before the retry.
        raise DependencyUnavailable("test builder unavailable")

    monkeypatch.setattr(local_service.builder, "summary", unavailable_builder)
    retry = decision(target)
    retry["decisions"][0]["question_id"] = "b" * 40
    duplicate = await http.post(URL, headers={**HEADERS, "Idempotency-Key": "duplicate"}, json=retry)
    assert duplicate.status_code == 503, duplicate.text
    body = duplicate.json()
    assert body["code"] == "decision_apply_failed"
    assert "recorded_state_seq" not in body
    [item] = body["results"]
    assert item["record_seq"] == 1 and item["question_id"] == "a" * 40 and item["duplicate"] is True
    assert [item["seq"] for item in await journal(http)] == [1]


@pytest.mark.parametrize("fault", ["before_event", "lost_event_reply", "notify"])
async def test_decision_terminal_result_survives_transient_storage_failure(
    http, loaded, local_service, redis_runtime, monkeypatch, fault,
):
    from finance_analysis.application.operations import read_events

    _, target = loaded
    release = asyncio.Event()
    original_fold = local_service._fold_coalesced
    original_put = local_service.store.put_if_absent
    original_publish = redis_runtime.publish
    folds = 0
    injected = False

    async def held_fold(job_id):
        nonlocal folds
        folds += 1
        await release.wait()
        return await original_fold(job_id)

    async def faulty_put(key, data):
        nonlocal injected
        terminal = key.startswith("operations/") and json.loads(data).get("status") == "succeeded"
        if terminal and not injected and fault != "notify":
            injected = True
            if fault == "lost_event_reply":
                await original_put(key, data)
            raise OSError("transient final event failure")
        return await original_put(key, data)

    async def faulty_publish(channel, message):
        nonlocal injected
        if channel.startswith("fas:op:") and message == "succeeded" and fault == "notify" and not injected:
            injected = True
            raise DependencyUnavailable("terminal notification unavailable")
        return await original_publish(channel, message)

    monkeypatch.setattr(local_service, "_fold_coalesced", held_fold)
    monkeypatch.setattr(local_service.store, "put_if_absent", faulty_put)
    monkeypatch.setattr(redis_runtime, "publish", faulty_publish)
    try:
        posted = await http.post(URL, headers=SHORT, json=decision(target))
        assert posted.status_code == 202, posted.text
        release.set()
        await local_service.settle()
        final = await operation(http, posted)
        assert injected and final["status"] == "succeeded", final
        assert final["result"]["pending_state_seq"] == 1
        events = await read_events(local_service.store, final["id"])
        assert [event["status"] for event in events if event.get("status") in {"succeeded", "failed"}] == ["succeeded"]
        assert [item["seq"] for item in await journal(http)] == [1]
        assert folds == 1
        replay = await http.post(URL, headers=SHORT, json=decision(target))
        assert replay.status_code == 202 and replay.headers["operation-location"] == posted.headers["operation-location"]
    finally:
        release.set()


@pytest.fixture
async def reconciler(settings, local_service, redis_runtime, monkeypatch):
    from finance_analysis.adapters.queue import runtime, tasks
    from finance_analysis.adapters.queue.jobs import TaskiqJobs
    from finance_analysis.adapters.queue.names import MAINTENANCE

    jobs = await TaskiqJobs.open(settings)
    await jobs.startup()
    monkeypatch.setattr(runtime, "RUNTIME", runtime.WorkerRuntime(
        settings, redis_runtime.redis, local_service.store, jobs.schedule, jobs.brokers[MAINTENANCE], redis_runtime,
    ))
    try:
        yield tasks.reconcile_operations
    finally:
        await jobs.shutdown()


async def test_reconciler_does_not_close_a_live_decision(
    http, loaded, local_service, redis_runtime, reconciler, settings, monkeypatch,
):
    _, target = loaded
    release = asyncio.Event()
    original_fold = local_service._fold_coalesced

    async def held_fold(job_id):
        await release.wait()
        return await original_fold(job_id)

    monkeypatch.setattr(local_service, "_fold_coalesced", held_fold)
    monkeypatch.setattr(settings, "op_stale_sec", 0.3)
    monkeypatch.setattr(settings, "op_heartbeat_sec", 0.05)
    await redis_runtime.cache_set(f"fas:api:{local_service.instance_id}", b"alive", 10)
    try:
        posted = await http.post(URL, headers=SHORT, json=decision(target))
        assert posted.status_code == 202, posted.text
        assert posted.json()["payload"]["recorded_state_seq"] == 1
        await asyncio.sleep(0.5)
        assert await reconciler() == {"closed": 0, "resent": 0}
        assert (await operation(http, posted))["status"] == "running"
        release.set()
        final = await operation(http, posted, wait_ms=10000)
        assert final["status"] == "succeeded", final
        assert (await local_service._read_head(JOB))[0].state_seq == 1
    finally:
        release.set()


@pytest.mark.parametrize("written", [False, True])
async def test_reconciler_keeps_durable_evidence_for_orphaned_decision(
    http, loaded, local_service, reconciler, settings, monkeypatch, written,
):
    from finance_analysis.application.operations import create_op

    _, target = loaded
    if written:
        # Simulate a dead process after the append and durable stage event,
        # but before publication. Do not run another decision submission.
        await local_service._write_decisions(JOB, decision(target), Actor(), None)
    payload = {"stage": "decisions.write"}
    if written:
        payload = {"stage": "decisions.apply", "recorded_state_seq": 1}
    op = await create_op(local_service.store, "book.decisions", JOB, Actor("alex", "desk"), payload, owner="gone")
    monkeypatch.setattr(settings, "op_stale_sec", 0)
    assert await reconciler() == {"closed": 1, "resent": 0}
    response = await http.get(f"/v1/operations/{op['id']}", headers=HEADERS)
    assert response.status_code == 200, response.text
    outcome = response.json()
    assert outcome["status"] == "failed"
    assert outcome["error"].get("recorded_state_seq") == (1 if written else None)
    assert outcome["error"].get("publication_status") == ("unconfirmed" if written else None)
    assert [item["seq"] for item in await journal(http)] == ([1] if written else [])
    assert (await local_service._read_head(JOB))[0].state_seq == 0


async def test_cold_analysis_shares_load_but_applies_its_own_floor(
    http, local_service, monkeypatch, settings,
):
    from finance_analysis.adapters.queue.jobs import TaskiqJobs

    count = 0
    release = asyncio.Event()
    original_load = local_service._load_under_lock

    async def held_load(*args, **kwargs):
        nonlocal count
        count += 1
        await release.wait()
        return await original_load(*args, **kwargs)

    monkeypatch.setattr(local_service, "_load_under_lock", held_load)
    jobs = await TaskiqJobs.open(settings)
    await jobs.startup()
    local_service.jobs = jobs
    data = {"type": "ratios", "metrics": ["gross_margin"]}

    async def submit(key, floor=None, headers=None):
        body = data if floor is None else {**data, "min_state_seq": floor}
        return await http.post(
            f"{BOOK}/analyses", json=body,
            headers={**SHORT, "Prefer": "respond-async", **(headers or {}), "Idempotency-Key": key},
        )

    try:
        requests = [submit(f"cold-{i}") for i in range(5)]
        requests += [submit("cold-floor-0", 0), submit("cold-floor-1", 1)]
        *same, floor_0, floor_1 = await asyncio.gather(*requests)
        assert all(r.status_code == 202 and r.json()["kind"] == "book.load" for r in same)
        assert len({r.headers["operation-location"] for r in same}) == count == 1
        assert len(await local_service.list_ops(kind="book.load", job_id=JOB, status=None)) == 1
        for floor, response in enumerate((floor_0, floor_1)):
            assert response.status_code == 409 and response.json()["code"] == "request_in_progress"
            assert response.json()["min_state_seq"] == floor
        delayed = await submit("cold-late")
        assert delayed.headers["operation-location"] == same[0].headers["operation-location"] and count == 1
        other = {**HEADERS, "X-User-Id": "other"}
        separate = await submit("cold-other", headers=other)
        assert separate.status_code == 202
        assert separate.headers["operation-location"] != same[0].headers["operation-location"]
        other_client = await submit("cold-other-client", headers={"X-Client-Id": "phone"})
        assert other_client.status_code == 202
        assert other_client.headers["operation-location"] not in {
            same[0].headers["operation-location"], separate.headers["operation-location"],
        }
        release.set()
        assert (await operation(http, same[0], wait_ms=10000))["status"] == "succeeded"
        original_enqueue = local_service.begin_analysis_stage
        enqueued = asyncio.Event()
        release_enqueue = asyncio.Event()

        async def hold_enqueue(*args, **kwargs):
            enqueued.set()
            await release_enqueue.wait()
            return await original_enqueue(*args, **kwargs)

        monkeypatch.setattr(local_service, "begin_analysis_stage", hold_enqueue)
        first = asyncio.create_task(submit("cold-floor-0", 0))
        try:
            await asyncio.wait_for(enqueued.wait(), 5)
            second = asyncio.create_task(submit("warm-same-floor", 0))
            await asyncio.sleep(0.1)
        finally:
            release_enqueue.set()
        pinned, shared = await asyncio.gather(first, second)
        assert shared.headers["operation-location"] == pinned.headers["operation-location"]
        assert pinned.status_code == 202 and pinned.json()["kind"] == "analysis"
        stage = pinned.json()["payload"]["stage_args"]
        head, _ = await local_service._read_head(JOB)
        assert (stage["build_key"], stage["state_seq"], stage["derive_key"]) == (
            head.build_key, head.state_seq, head.derive_key,
        )
        floored = await submit("cold-floor-1", 1)
        assert floored.status_code == 409 and floored.json()["state_seq"] == 0
    finally:
        release.set()
        await local_service.settle()
        local_service.jobs = None
        await jobs.shutdown()


async def test_replacement_cold_generation_does_not_replay_failed_id(http, local_service, redis_runtime, monkeypatch):
    real_load = local_service._load_under_lock
    calls = 0
    release_first = asyncio.Event()
    release_next = asyncio.Event()
    async def load(*a, **kw):
        nonlocal calls
        calls += 1
        if calls == 1:
            await release_first.wait()
            raise DependencyUnavailable("synthetic cold loader timeout")
        await release_next.wait()
        return await real_load(*a, **kw)
    monkeypatch.setattr(local_service, "_load_under_lock", load)
    async def submit(key):
        return await http.post(f"{BOOK}/analyses",
            json={"type":"ratios","metrics":["gross_margin"]},
            headers={**SHORT, "Prefer":"respond-async", "Idempotency-Key":key})
    try:
        one = await submit("ind-first")
        assert one.status_code == 202, one.text
        old_id = one.json()["id"]
        release_first.set()
        assert (await operation(http, one, wait_ms=5000))["status"] == "failed"
        a = asyncio.create_task(submit("ind-a"))
        async with asyncio.timeout(4):
            while calls < 2:
                await asyncio.sleep(.01)
        second = await submit("ind-b")
        first = await a
        assert first.status_code == second.status_code == 202, (first.text, second.text)
        assert (first.json()["id"], second.json()["id"]) == (first.json()["id"], first.json()["id"]), (
            old_id, first.json()["id"], second.json()["id"], calls)
        assert first.json()["id"] != old_id and calls == 2
    finally:
        release_first.set()
        release_next.set()


async def test_parallel_cold_caller_keeps_own_deadline(http, local_service, monkeypatch):
    calls = 0
    entered = asyncio.Event()
    release = asyncio.Event()
    real_load = local_service._load_under_lock
    async def held_load(*a, **kw):
        nonlocal calls
        calls += 1
        entered.set()
        await release.wait()
        return await real_load(*a, **kw)
    monkeypatch.setattr(local_service, "_load_under_lock", held_load)
    async def submit(key, millis):
        return await http.post(f"{BOOK}/analyses",
            json={"type":"ratios","metrics":["gross_margin"]},
            headers={**HEADERS, "X-FAS-Deadline-Ms":str(millis),
                "Prefer":"respond-async", "Idempotency-Key":key})
    leader = asyncio.create_task(submit("ind-slow-owner", 3000))
    try:
        await asyncio.wait_for(entered.wait(), 4)
        follower = await submit("ind-short-follower", 900)
        a = await leader
        print(f"{a.status_code=}, {follower.status_code=}, {calls=}, {follower.text=}")
        assert a.status_code == 202
        assert follower.status_code == 202, follower.text
        assert a.headers["operation-location"] == follower.headers["operation-location"] and calls == 1
    finally:
        release.set()

async def test_cold_preparation_survives_timeout_during_id_registration(
    http, local_service, redis_runtime, monkeypatch,
):
    wrote_pointer = asyncio.Event()
    release_registration = asyncio.Event()
    release_load = asyncio.Event()
    real_set = redis_runtime.cache_set
    real_load = local_service._load_under_lock
    calls = 0

    async def delayed_ack(key, value, ttl):
        await real_set(key, value, ttl)
        if key.startswith("fas:prepare:") and not wrote_pointer.is_set():
            wrote_pointer.set()
            await release_registration.wait()

    async def held_load(*args, **kwargs):
        nonlocal calls
        calls += 1
        await release_load.wait()
        return await real_load(*args, **kwargs)

    monkeypatch.setattr(redis_runtime, "cache_set", delayed_ack)
    monkeypatch.setattr(local_service, "_load_under_lock", held_load)

    async def submit(key):
        return await http.post(f"{BOOK}/analyses", json={"type": "ratios", "metrics": ["gross_margin"]},
                               headers={**SHORT, "Idempotency-Key": key, "Prefer": "respond-async"})

    first = asyncio.create_task(submit("timed-out-during-registration"))
    try:
        await asyncio.wait_for(wrote_pointer.wait(), 2)
        timed_out = await first
        assert timed_out.status_code == 504 and calls == 0
        release_registration.set()
        posted = await submit("after-registration-timeout")
        assert posted.status_code == 202 and calls == 1
        assert len(await local_service.list_ops(kind="book.load", job_id=JOB, status=None)) == 1
        release_load.set()
        assert (await operation(http, posted, wait_ms=10000))["status"] == "succeeded"
    finally:
        release_registration.set()
        release_load.set()
