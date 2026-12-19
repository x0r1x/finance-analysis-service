"""Терминал book.load остаётся за опубликованным снимком, если запись статуса сбойнула один раз."""

# ruff: noqa: F811

from __future__ import annotations

import asyncio
import json

import pytest

from finance_analysis.application import keys
from finance_analysis.application import operations as operations_module
from finance_analysis.application.operations import (
    claim_outcome,
    create_op,
    dumps,
    is_terminal,
    read_events,
)
from finance_analysis.application.service.loads import ingestion as ingestion_module
from finance_analysis.domain.book import Actor
from finance_analysis.domain.kernel import DependencyUnavailable
from tests.conftest import JOB
from tests.contract.test_decisions_deadline import BOOK, HEADERS, SHORT, http, operation  # noqa: F401


def other_derive(value: str) -> str:
    return value[:-1] + ("0" if value[-1] != "0" else "1")


async def stream_events(http, op_id: str) -> list[dict]:
    headers = {**HEADERS, "Accept": "text/event-stream"}
    async with http.stream(
        "GET", f"/v1/operations/{op_id}/events", headers=headers
    ) as response:
        assert response.status_code == 200, response.headers
        raw = (await response.aread()).decode()
    return [
        json.loads(line[6:]) for line in raw.splitlines() if line.startswith("data: ")
    ]


async def terminal_statuses(service, op_id: str) -> list[str]:
    events = await read_events(service.store, op_id)
    return [event["status"] for event in events if is_terminal(event.get("status", ""))]


async def post_load(
    http, *, entry: str, started: asyncio.Event, release: asyncio.Event, key: str
):
    headers = {**HEADERS, "Idempotency-Key": key}
    if entry == "respond-async":
        accepted = await http.post(
            f"{BOOK}:load", headers={**headers, "Prefer": "respond-async"}
        )
        assert accepted.status_code == 202, accepted.text
        return accepted
    sent = asyncio.create_task(
        http.post(f"{BOOK}:load", headers={**headers, "X-FAS-Deadline-Ms": "2500"}),
    )
    await asyncio.wait_for(started.wait(), 5)
    accepted = await sent
    assert accepted.status_code == 202, accepted.text
    release.set()
    return accepted


@pytest.mark.parametrize("fault", ["before-write", "after-write", "newer-head"])
async def test_published_load_retries_the_same_terminal_result(
    http,
    local_service,
    monkeypatch,
    fault,
):
    """The terminal write runs after 202, so the HTTP entry does not change the fault.

    ``test_load_failure_before_publish_stays_failed`` already posts both entries.
    """
    loads = 0
    attempts = []
    pinned = {}
    original_append = operations_module.append_event
    original_load = local_service.perform_load

    async def counted_load(*args, **kwargs):
        nonlocal loads
        loads += 1
        return await original_load(*args, **kwargs)

    async def flaky_append(store, op_id, event, **kwargs):
        status = event.get("status")
        if not (status and is_terminal(status)):
            return await original_append(store, op_id, event, **kwargs)
        attempts.append(status)
        if len(attempts) == 1:
            assert status == "succeeded"
            if fault == "newer-head":
                head, token = await local_service.books.read_head(JOB)
                pinned["build_key"] = head.build_key
                pinned["derive_key"] = head.derive_key
                pinned["state_seq"] = head.state_seq
                body = head.as_dict()
                body["derive_key"] = other_derive(head.derive_key)
                body["fence"] = head.fence + 1
                await local_service._publish_head(JOB, body, token, body["fence"])
            if fault != "after-write":
                raise DependencyUnavailable(
                    "test: terminal write failed before the event"
                )
            await original_append(store, op_id, event, **kwargs)
            raise DependencyUnavailable("test: terminal write was not acknowledged")
        return await original_append(store, op_id, event, **kwargs)

    monkeypatch.setattr(local_service, "perform_load", counted_load)
    monkeypatch.setattr(operations_module, "append_event", flaky_append)
    accepted = await post_load(
        http,
        entry="respond-async",
        started=asyncio.Event(),
        release=asyncio.Event(),
        key=fault,
    )
    status = await operation(http, accepted, wait_ms=10000)
    again = await http.get(f"/v1/operations/{status['id']}", headers=HEADERS)
    published, _token = await local_service.books.read_head(JOB)
    book = await http.get(BOOK, headers=HEADERS)
    streamed = await stream_events(http, status["id"])
    stored = await terminal_statuses(local_service, status["id"])
    assert again.status_code == 200, again.text
    assert published is not None
    assert book.status_code == 200, book.text
    assert loads == 1
    assert status["id"] == again.json()["id"] == accepted.json()["id"]
    assert status["kind"] == "book.load"
    assert status["status"] == "succeeded"
    assert stored == ["succeeded"]
    assert [
        event["status"] for event in streamed if is_terminal(event.get("status", ""))
    ] == ["succeeded"]
    result = status["result"]
    replay = again.json()["result"]
    assert replay == result
    if fault == "newer-head":
        assert result == pinned
        assert published.derive_key == other_derive(pinned["derive_key"])
        assert published.build_key == pinned["build_key"]
        assert book.json()["build_key"]
    else:
        assert result["build_key"] == published.build_key == book.json()["build_key"]
        assert result["derive_key"] == published.derive_key == book.json()["derive_key"]
        assert result["state_seq"] == published.state_seq == book.json()["state_seq"]
    print(
        json.dumps(
            {
                "entry": "respond-async",
                "fault": fault,
                "op_id": status["id"],
                "loads": loads,
                "operation": status["status"],
                "terminal_events": stored,
                "append_attempts": attempts,
                "result": result,
                "book_derive_key": published.derive_key,
                "sse": [event.get("status") for event in streamed],
            }
        )
    )


@pytest.mark.parametrize("entry", ["respond-async", "deadline"])
async def test_load_failure_before_publish_stays_failed(
    http, local_service, monkeypatch, entry
):
    loads = 0
    started = asyncio.Event()
    release = asyncio.Event()

    async def broken_load(*args, **kwargs):
        nonlocal loads
        loads += 1
        if entry == "deadline":
            started.set()
            await release.wait()
        raise DependencyUnavailable("сборщик недоступен до публикации")

    monkeypatch.setattr(local_service, "perform_load", broken_load)
    accepted = await post_load(
        http, entry=entry, started=started, release=release, key=f"fail-{entry}"
    )
    status = await operation(http, accepted, wait_ms=10000)
    stored = await terminal_statuses(local_service, status["id"])
    head, _token = await local_service.books.read_head(JOB)
    assert loads == 1
    assert head is None
    assert status["kind"] == "book.load"
    assert status["status"] == "failed"
    assert status["error"]["code"] == "dependency_unavailable"
    assert "до публикации" in status["error"]["detail"]
    assert stored == ["failed"]
    print(
        json.dumps(
            {
                "entry": entry,
                "fault": "before-publish",
                "op_id": status["id"],
                "loads": loads,
                "operation": status["status"],
                "terminal_events": stored,
                "error": status["error"]["code"],
            }
        )
    )


async def test_cancel_before_publish_is_not_overwritten(
    http, local_service, monkeypatch
):
    loads = 0
    started = asyncio.Event()
    release = asyncio.Event()
    original_load = local_service.perform_load

    async def gated_load(*args, **kwargs):
        nonlocal loads
        loads += 1
        started.set()
        await release.wait()
        return await original_load(*args, **kwargs)

    monkeypatch.setattr(local_service, "perform_load", gated_load)
    accepted = await http.post(
        f"{BOOK}:load",
        headers={
            **HEADERS,
            "Prefer": "respond-async",
            "Idempotency-Key": "cancel-load",
        },
    )
    assert accepted.status_code == 202, accepted.text
    await asyncio.wait_for(started.wait(), 5)
    cancelled = await http.post(
        f"/v1/operations/{accepted.json()['id']}:cancel", headers=HEADERS
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    release.set()
    await asyncio.wait_for(local_service.settle(), 10)
    status = await operation(http, accepted, wait_ms=10000)
    stored = await terminal_statuses(local_service, status["id"])
    book = await http.get(BOOK, headers=HEADERS)
    assert loads == 1
    assert book.status_code == 200, book.text
    assert status["status"] == "cancelled"
    assert stored == ["cancelled"]
    print(
        json.dumps(
            {
                "fault": "cancel",
                "op_id": status["id"],
                "loads": loads,
                "operation": status["status"],
                "terminal_events": stored,
                "book_http": book.status_code,
            }
        )
    )


async def test_live_foreign_owner_keeps_the_open_load(
    http, local_service, redis_runtime, monkeypatch
):
    loads = 0
    started = asyncio.Event()
    release = asyncio.Event()
    original_load = local_service.perform_load

    async def gated_load(*args, **kwargs):
        nonlocal loads
        loads += 1
        started.set()
        await release.wait()
        return await original_load(*args, **kwargs)

    monkeypatch.setattr(local_service, "perform_load", gated_load)
    accepted = await http.post(
        f"{BOOK}:load",
        headers={
            **HEADERS,
            "Prefer": "respond-async",
            "Idempotency-Key": "foreign-owner",
        },
    )
    assert accepted.status_code == 202, accepted.text
    op_id = accepted.json()["id"]
    await asyncio.wait_for(started.wait(), 5)
    key = keys.operation_key(op_id)
    meta = await local_service.store.stat(key)
    body = json.loads(await local_service.store.get(key))
    body["owner"] = "other-api"
    await local_service.store.put_if_match(key, dumps(body), meta.etag)
    await redis_runtime.cache_set("fas:api:other-api", b"1", 60)
    release.set()
    await asyncio.wait_for(local_service.settle(), 10)
    status = await http.get(f"/v1/operations/{op_id}", headers=HEADERS)
    stored = await terminal_statuses(local_service, op_id)
    book = await http.get(BOOK, headers=HEADERS)
    assert status.status_code == 200, status.text
    assert loads == 1
    assert book.status_code == 200, book.text
    assert status.json()["status"] == "running"
    assert stored == []
    print(
        json.dumps(
            {
                "fault": "foreign-owner",
                "op_id": op_id,
                "loads": loads,
                "operation": status.json()["status"],
                "terminal_events": stored,
                "book_http": book.status_code,
            }
        )
    )


async def test_competing_terminal_is_kept(http, local_service, monkeypatch):
    loads = 0
    original_append = operations_module.append_event
    original_load = local_service.perform_load

    async def counted_load(*args, **kwargs):
        nonlocal loads
        loads += 1
        return await original_load(*args, **kwargs)

    async def raced_append(store, op_id, event, **kwargs):
        status = event.get("status")
        if status == "succeeded":
            await original_append(
                store,
                op_id,
                {
                    "status": "failed",
                    "error": {"code": "interrupted", "detail": "сторож"},
                },
            )
            raise DependencyUnavailable(
                "test: watcher closed the operation during the write"
            )
        return await original_append(store, op_id, event, **kwargs)

    monkeypatch.setattr(local_service, "perform_load", counted_load)
    monkeypatch.setattr(operations_module, "append_event", raced_append)
    accepted = await http.post(
        f"{BOOK}:load",
        headers={**HEADERS, "Prefer": "respond-async", "Idempotency-Key": "watcher"},
    )
    assert accepted.status_code == 202, accepted.text
    status = await operation(http, accepted, wait_ms=10000)
    again = await http.get(f"/v1/operations/{status['id']}", headers=HEADERS)
    book = await http.get(BOOK, headers=HEADERS)
    stored = await terminal_statuses(local_service, status["id"])
    streamed = await stream_events(http, status["id"])
    assert loads == 1
    assert book.status_code == 200, book.text
    assert status["status"] == "failed"
    assert again.json()["status"] == "failed"
    assert stored == ["failed"]
    assert [
        event["status"] for event in streamed if is_terminal(event.get("status", ""))
    ] == ["failed"]
    assert status["error"]["code"] == "interrupted"
    print(
        json.dumps(
            {
                "fault": "competing-terminal",
                "op_id": status["id"],
                "loads": loads,
                "operation": status["status"],
                "terminal_events": stored,
                "book_http": book.status_code,
            }
        )
    )


def _counted_load(load, state, held, release, entry):
    async def counted_load(*args, **kwargs):
        state["calls"] += 1
        held.set()
        if entry != "respond-async":
            await release.wait()
        return await load(*args, **kwargs)

    return counted_load


async def _shift_head_once(local_service, state) -> None:
    head, token = await local_service.books.read_head(JOB)
    state["expected"].update(
        build_key=head.build_key,
        derive_key=head.derive_key,
        state_seq=head.state_seq,
    )
    changed = {
        **head.as_dict(),
        "derive_key": other_derive(head.derive_key),
        "fence": head.fence + 1,
    }
    await local_service._publish_head(JOB, changed, token, changed["fence"])


def _load_completion_fault(
    local_service, put, state, failure, failure_count, watch, race
):
    async def fault(key, content, *args, **kwargs):
        if key.startswith("operations/"):
            await _maybe_fail_load_write(
                local_service,
                key,
                content,
                state,
                failure,
                failure_count,
                watch,
                race,
            )
        return await put(key, content, *args, **kwargs)

    return fault


async def _maybe_fail_load_write(
    local_service, key, content, state, failure, failure_count, watch, race
) -> None:
    body = json.loads(content)
    is_event = "/events/" in key and body.get("status") == "succeeded"
    is_seal = key.endswith("/seal.json") and body.get("outcome") == "commit"
    if is_event:
        state["terminal_attempts"] += 1
    if (failure == "event" and is_event) or (failure == "seal" and is_seal):
        state["attempts"] += 1
        if state["attempts"] == 1:
            await _shift_head_once(local_service, state)
        if state["attempts"] <= failure_count:
            raise DependencyUnavailable("test: temporary load completion write failure")
    if is_event and watch == "restart":
        # Make both recovery paths try to append the same first terminal slot.
        if state["terminal_attempts"] == (3 if failure == "event" else 1):
            await asyncio.wait_for(race.wait(), 5)
        elif state["terminal_attempts"] > (3 if failure == "event" else 1):
            race.set()


async def _start_published_load(http, entry, held, release):
    if entry != "shared-analysis":
        return await post_load(
            http, entry=entry, started=held, release=release, key=f"recover-{entry}"
        )
    calls_http = [
        http.post(
            f"{BOOK}/analyses",
            json={"type": "ratios", "metrics": ["gross_margin"]},
            headers={
                **HEADERS,
                "Idempotency-Key": f"shared-load-{i}",
                "Prefer": "respond-async",
                "X-FAS-Deadline-Ms": "1000",
            },
        )
        for i in range(3)
    ]
    accepted, *followers = await asyncio.gather(*calls_http)
    assert all(
        x.status_code == 202 and x.json()["kind"] == "book.load"
        for x in (accepted, *followers)
    )
    assert len({x.headers["operation-location"] for x in (accepted, *followers)}) == 1
    release.set()
    return accepted


async def _recover_published_load(
    http,
    local_service,
    redis_runtime,
    monkeypatch,
    runtime_mod,
    WorkerRuntime,
    reconcile_operations,
    accepted,
    op_id,
    before,
    state,
    failure,
    watch,
    entry,
):
    assert before["status"] == "running"
    assert state["attempts"] == 2 and state["calls"] == 1
    assert state["expected"]
    # GET book can refresh its derive key; verify our update did not restore
    # the old head before deliberately performing that independent API read.
    head, _ = await local_service.books.read_head(JOB)
    assert head.derive_key == other_derive(state["expected"]["derive_key"])
    if failure == "event":
        refused = await http.post(f"/v1/operations/{op_id}:cancel", headers=HEADERS)
        assert refused.status_code == 200 and refused.json()["status"] == "running"

    # Mark the op old enough for the normal reconciler to see it.
    key = keys.operation_key(op_id)
    stored = json.loads(await local_service.store.get(key))
    meta = await local_service.store.stat(key)
    await local_service.store.put_if_match(
        key, dumps({**stored, "created_at": "2020-01-01T00:00:00Z"}), meta.etag
    )
    if watch == "live":
        await redis_runtime.cache_set(f"fas:api:{stored['owner']}", b"1", 60)
    else:
        await redis_runtime.cache_delete(f"fas:api:{stored['owner']}")

    monkeypatch.setattr(
        runtime_mod,
        "RUNTIME",
        WorkerRuntime(
            settings=local_service.settings,
            redis=redis_runtime.redis,
            store=local_service.store,
            schedule=None,
            broker=None,
            locks=redis_runtime,
            service_factory=lambda *a, **k: None,
        ),
    )
    stream = asyncio.create_task(stream_events(http, op_id))
    try:
        if watch == "restart":
            # Startup sweep and scheduled worker are allowed to race.
            await asyncio.gather(local_service.sweep_orphans(), reconcile_operations())
        else:
            await reconcile_operations()
        after = await operation(http, accepted)
        assert after["status"] == "succeeded"
        assert after["result"] == state["expected"]
        observed = await asyncio.wait_for(stream, 5)
        assert [e["status"] for e in observed if is_terminal(e.get("status", ""))] == [
            "succeeded"
        ]
    finally:
        if not stream.done():
            stream.cancel()
            await asyncio.gather(stream, return_exceptions=True)
    assert await terminal_statuses(local_service, op_id) == ["succeeded"]
    assert state["calls"] == 1
    head, _ = await local_service.books.read_head(JOB)
    assert head.derive_key == other_derive(state["expected"]["derive_key"])
    if watch == "restart":
        assert state["terminal_attempts"] == (4 if failure == "event" else 2)
    if entry in {"respond-async", "deadline"}:
        mode = (
            {"Prefer": "respond-async"}
            if entry == "respond-async"
            else {"X-FAS-Deadline-Ms": "2500"}
        )
        replay = await http.post(
            f"{BOOK}:load",
            headers={**HEADERS, **mode, "Idempotency-Key": f"recover-{entry}"},
        )
        assert replay.status_code == 202
        assert replay.json()["id"] == accepted.json()["id"]
        assert state["calls"] == 1
    assert (await http.get(BOOK, headers=HEADERS)).status_code == 200


@pytest.mark.parametrize(
    ("entry", "watch", "failure", "failure_count"),
    [
        ("respond-async", "live", "event", 2),
        ("deadline", "dead", "event", 2),
        ("shared-analysis", "restart", "event", 2),
        ("respond-async", "dead", "seal", 2),
        ("deadline", "live", "seal", 2),
        ("shared-analysis", "restart", "seal", 2),
        ("respond-async", "live", "seal", 1),
    ],
)
async def test_reconcile_published_load_after_failures(
    http,
    local_service,
    redis_runtime,
    monkeypatch,
    entry,
    watch,
    failure,
    failure_count,
):
    from finance_analysis.adapters.queue import runtime as runtime_mod
    from finance_analysis.adapters.queue.jobs import TaskiqJobs
    from finance_analysis.adapters.queue.reconcile.operations import (
        reconcile_operations,
    )
    from finance_analysis.adapters.queue.runtime import WorkerRuntime

    state = {
        "calls": 0,
        "attempts": 0,
        "terminal_attempts": 0,
        "expected": {},
    }
    held, release, race = asyncio.Event(), asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(
        local_service,
        "perform_load",
        _counted_load(local_service.perform_load, state, held, release, entry),
    )
    monkeypatch.setattr(
        local_service.store,
        "put_if_absent",
        _load_completion_fault(
            local_service,
            local_service.store.put_if_absent,
            state,
            failure,
            failure_count,
            watch,
            race,
        ),
    )
    job_transport = None
    if entry == "shared-analysis":
        job_transport = await TaskiqJobs.open(local_service.settings)
        await job_transport.startup()
        local_service.jobs = job_transport
    try:
        accepted = await _start_published_load(http, entry, held, release)
        await asyncio.wait_for(local_service.settle(), 15)
        op_id = accepted.json()["id"]
        before = await operation(http, accepted)
        if failure_count == 1:
            assert (
                before["status"] == "succeeded"
                and before["result"] == state["expected"]
            )
            assert state["attempts"] == 2 and state["calls"] == 1
            assert await terminal_statuses(local_service, op_id) == ["succeeded"]
            return
        await _recover_published_load(
            http,
            local_service,
            redis_runtime,
            monkeypatch,
            runtime_mod,
            WorkerRuntime,
            reconcile_operations,
            accepted,
            op_id,
            before,
            state,
            failure,
            watch,
            entry,
        )
    finally:
        release.set()
        if job_transport:
            local_service.jobs = None
            await job_transport.shutdown()


@pytest.mark.parametrize("watch", ["startup", "scheduled", "cancel"])
async def test_legacy_cancel_seal_without_event_recovers(
    http, local_service, redis_runtime, monkeypatch, watch
):
    from finance_analysis.adapters.queue import runtime as runtime_mod
    from finance_analysis.adapters.queue.reconcile.operations import (
        reconcile_operations,
    )
    from finance_analysis.adapters.queue.runtime import WorkerRuntime

    owner = "old-api"
    op = await create_op(
        local_service.store,
        "book.load",
        JOB,
        Actor("original", "desktop"),
        {},
        owner=owner,
    )
    key = keys.operation_key(op["id"])
    meta = await local_service.store.stat(key)
    await local_service.store.put_if_match(
        key, dumps({**op, "created_at": "2020-01-01T00:00:00Z"}), meta.etag
    )
    # This is the exact pre-upgrade seal shape: the old API died before the terminal event.
    assert await claim_outcome(local_service.store, op["id"], "cancel") == "cancel"
    path = f"/v1/operations/{op['id']}"
    assert (await http.get(path, headers=HEADERS)).json()["status"] == "running"
    assert await terminal_statuses(local_service, op["id"]) == []
    monkeypatch.setattr(
        runtime_mod,
        "RUNTIME",
        WorkerRuntime(
            settings=local_service.settings,
            redis=redis_runtime.redis,
            store=local_service.store,
            schedule=None,
            broker=None,
            locks=redis_runtime,
            service_factory=lambda *a, **k: None,
        ),
    )
    if watch == "startup":
        assert await local_service.sweep_orphans() == 1
    elif watch == "scheduled":
        assert (await reconcile_operations())["closed"] == 1
    else:
        retried = await http.post(f"{path}:cancel", headers=HEADERS)
        assert retried.status_code == 200 and retried.json()["status"] == "cancelled"
    resolved = (await http.get(path, headers=HEADERS)).json()
    assert resolved["status"] == "cancelled"
    # A legacy seal proves cancellation, not who originally requested it.
    assert resolved["result"] is None and resolved["error"] is None
    stored = await terminal_statuses(local_service, op["id"])
    assert stored == ["cancelled"]
    assert [
        e["status"]
        for e in await stream_events(http, op["id"])
        if is_terminal(e.get("status", ""))
    ] == stored


async def test_cancel_can_win_between_staging_and_sealing(
    http, local_service, monkeypatch
):
    entered, release = asyncio.Event(), asyncio.Event()
    put = local_service.store.put_if_absent

    async def hold_commit(key, content, *args, **kwargs):
        if (
            key.endswith("/seal.json")
            and json.loads(content).get("outcome") == "commit"
        ):
            entered.set()
            await release.wait()
        return await put(key, content, *args, **kwargs)

    monkeypatch.setattr(local_service.store, "put_if_absent", hold_commit)
    accepted = await http.post(
        f"{BOOK}:load",
        headers={
            **HEADERS,
            "Prefer": "respond-async",
            "Idempotency-Key": "cancel-between-stage-and-seal",
        },
    )
    assert accepted.status_code == 202
    op_id = accepted.json()["id"]
    try:
        await asyncio.wait_for(entered.wait(), 10)
        assert await local_service.store.stat(keys.operation_load_terminal_key(op_id))
        response = await http.post(f"/v1/operations/{op_id}:cancel", headers=HEADERS)
        assert response.status_code == 200 and response.json()["status"] == "cancelled"
    finally:
        release.set()
    await local_service.settle()
    current = await operation(http, accepted)
    assert current["status"] == "cancelled" and current["result"] == {"actor": "alex"}
    assert await terminal_statuses(local_service, op_id) == ["cancelled"]


@pytest.mark.parametrize("lost_ack", [False, True])
async def test_seal_can_finish_load_when_staging_ack_fails(
    http, local_service, monkeypatch, lost_ack
):
    observed = 0
    put = local_service.store.put_if_absent

    async def break_stage(key, content, *args, **kwargs):
        nonlocal observed
        if key.endswith("/load-terminal.json"):
            observed += 1
            if lost_ack:
                await put(key, content, *args, **kwargs)
            raise DependencyUnavailable("test: unable to confirm staged result")
        return await put(key, content, *args, **kwargs)

    monkeypatch.setattr(local_service.store, "put_if_absent", break_stage)
    accepted = await http.post(
        f"{BOOK}:load",
        headers={
            **HEADERS,
            "Prefer": "respond-async",
            "Idempotency-Key": "fallback-seal",
        },
    )
    assert accepted.status_code == 202
    outcome = await operation(http, accepted, wait_ms=10000)
    head, _ = await local_service.books.read_head(JOB)
    assert observed == 1 and outcome["status"] == "succeeded"
    assert outcome["result"] == {
        "build_key": head.build_key,
        "derive_key": head.derive_key,
        "state_seq": head.state_seq,
    }
    assert await terminal_statuses(local_service, outcome["id"]) == ["succeeded"]


_INCOMPLETE_LOAD_RECORDS = (
    ("staged", b'{"status":"succeeded"}'),
    (
        "staged",
        b'{"status":"succeeded","result":{"build_key":"a","derive_key":"b","state_seq":true}}',
    ),
    ("staged", b'{"status":"unknown"}'),
    ("staged", b'{"not_valid_json":'),
    ("staged", b'{"status":"failed","error":{"code":1}}'),
    ("seal", b'{"outcome":"commit","terminal":{"status":"succeeded"}}'),
    ("seal", b'{"outcome":"commit","terminal":{"status":"unknown"}}'),
    ("seal", b'{"outcome":"fail","terminal":{"status":"failed","error":null}}'),
    ("seal", b'{"not_valid_json":'),
)


@pytest.mark.parametrize(
    ("watch", "record", "raw"),
    [("startup", *item) for item in _INCOMPLETE_LOAD_RECORDS]
    + [("scheduled", *_INCOMPLETE_LOAD_RECORDS[0])],
)
async def test_incomplete_load_record_is_not_terminal_evidence(
    http,
    local_service,
    redis_runtime,
    monkeypatch,
    watch,
    record,
    raw,
):
    from finance_analysis.adapters.queue import runtime as runtime_mod
    from finance_analysis.adapters.queue.reconcile.operations import (
        reconcile_operations,
    )
    from finance_analysis.adapters.queue.runtime import WorkerRuntime

    async def orphan() -> str:
        op = await create_op(
            local_service.store, "book.load", JOB, Actor(), {}, owner="missing-api"
        )
        key = keys.operation_key(op["id"])
        meta = await local_service.store.stat(key)
        await local_service.store.put_if_match(
            key, dumps({**op, "created_at": "2020-01-01T00:00:00Z"}), meta.etag
        )
        return op["id"]

    op_id = await orphan()
    key = (
        keys.operation_load_terminal_key(op_id)
        if record == "staged"
        else keys.operation_seal_key(op_id)
    )
    await local_service.store.put_if_absent(key, raw)
    control = await orphan()
    await claim_outcome(local_service.store, control, "cancel")
    monkeypatch.setattr(
        runtime_mod,
        "RUNTIME",
        WorkerRuntime(
            settings=local_service.settings,
            redis=redis_runtime.redis,
            store=local_service.store,
            schedule=None,
            broker=None,
            locks=redis_runtime,
            service_factory=lambda *a, **k: None,
        ),
    )
    if watch == "startup":
        await local_service.sweep_orphans()
    else:
        await reconcile_operations()
    response = await http.get(f"/v1/operations/{op_id}", headers=HEADERS)
    assert response.status_code == 200
    actual = response.json()
    assert actual["result"] is None
    if record == "staged":
        assert actual["status"] == "failed" and actual["error"]["code"] == "interrupted"
        assert await terminal_statuses(local_service, op_id) == ["failed"]
    else:
        # An invalid already-occupied seal cannot safely be replaced by a new outcome.
        assert actual["status"] == "running"
        assert await terminal_statuses(local_service, op_id) == []
    assert await local_service.store.get(key) == raw
    assert (await http.get(f"/v1/operations/{control}", headers=HEADERS)).json()[
        "status"
    ] == "cancelled"
    assert await terminal_statuses(local_service, control) == ["cancelled"]
    assert (await local_service.books.read_head(JOB))[0] is None


@pytest.mark.parametrize("entry", ["respond-async", "analyses"])
async def test_recovers_when_first_two_passes_save_no_load_evidence(
    http,
    local_service,
    redis_runtime,
    monkeypatch,
    entry,
):
    """The original 202 must resolve, without a reconciler, reload or new POST."""
    original_load = local_service.perform_load
    put = local_service.store.put_if_absent
    loads = []
    writes = []
    published = {}
    release = asyncio.Event()

    async def counted_load(*args, **kwargs):
        loads.append(1)
        await release.wait()
        head = await original_load(*args, **kwargs)
        published.update(
            build_key=head.build_key,
            derive_key=head.derive_key,
            state_seq=head.state_seq,
        )
        return head

    async def no_evidence_twice(key, data):
        if key.startswith("operations/") and key.endswith(
            ("/load-terminal.json", "/seal.json")
        ):
            writes.append(key.rsplit("/", 1)[-1])
            if len(writes) <= 4:
                if len(writes) == 4:
                    # Verify both initially empty keys, then change the published
                    # head while the known terminal is still only in memory.
                    op_prefix = key.rsplit("/", 1)[0]
                    assert (
                        await local_service.store.stat(
                            f"{op_prefix}/load-terminal.json"
                        )
                        is None
                    )
                    assert (
                        await local_service.store.stat(f"{op_prefix}/seal.json") is None
                    )
                    head, token = await local_service.books.read_head(JOB)
                    changed = {
                        **head.as_dict(),
                        "derive_key": other_derive(head.derive_key),
                        "state_seq": head.state_seq + 1,
                        "fence": head.fence + 1,
                    }
                    await local_service._publish_head(
                        JOB, changed, token, changed["fence"]
                    )
                raise DependencyUnavailable(
                    "test: both durable load writes unavailable"
                )
        return await put(key, data)

    monkeypatch.setattr(local_service, "perform_load", counted_load)
    monkeypatch.setattr(local_service.store, "put_if_absent", no_evidence_twice)
    await local_service.refresh_owner_lease()
    headers = {**HEADERS, "Idempotency-Key": "complete-after-dual-outage"}
    try:
        if entry == "respond-async":
            accepted = await http.post(
                f"{BOOK}:load", headers={**headers, "Prefer": "respond-async"}
            )
        else:
            accepted = await http.post(
                f"{BOOK}/analyses",
                headers={**headers, "X-FAS-Deadline-Ms": "800"},
                json={"type": "ratios", "metrics": ["total_debt"]},
            )
        assert accepted.status_code == 202, accepted.text
        assert accepted.json()["kind"] == "book.load"
    finally:
        release.set()

    # Settle the known operation's background completion, not queue/sweep work.
    await asyncio.wait_for(local_service.settle(), 10)
    current = await operation(http, accepted)
    head, _ = await local_service.books.read_head(JOB)
    assert await redis_runtime.cache_get(f"fas:api:{local_service.ops.instance_id}")
    assert head.derive_key != published["derive_key"]
    assert head.state_seq != published["state_seq"]
    assert loads == [1]
    assert writes[:4] == ["load-terminal.json", "seal.json"] * 2
    assert current["status"] == "succeeded", current
    assert current["result"] == published
    assert await terminal_statuses(local_service, current["id"]) == ["succeeded"]


@pytest.mark.parametrize("mode", ["cancel", "foreign", "permanent", "hang"])
async def test_known_load_recovery_respects_the_winner_and_time_budget(
    http,
    local_service,
    redis_runtime,
    monkeypatch,
    mode,
):
    put = local_service.store.put_if_absent
    loads = []
    times = []
    exhausted = asyncio.Event()
    release = asyncio.Event()
    original_load = local_service.perform_load

    async def counted_load(*args, **kwargs):
        loads.append(1)
        return await original_load(*args, **kwargs)

    async def fail_persistence(key, data):
        stage = key.endswith("/load-terminal.json")
        seal = (
            key.endswith("/seal.json") and json.loads(data).get("outcome") == "commit"
        )
        if key.startswith("operations/") and (stage or seal):
            times.append(asyncio.get_running_loop().time())
            if mode == "hang" and len(times) == 5:
                await asyncio.Event().wait()
            if mode == "permanent":
                raise DependencyUnavailable(
                    "test: permanent load result persistence outage"
                )
            if len(times) == 4:
                exhausted.set()
                await release.wait()
            if len(times) <= 4:
                raise DependencyUnavailable(
                    "test: load completion awaiting storage recovery"
                )
        return await put(key, data)

    monkeypatch.setattr(local_service, "perform_load", counted_load)
    monkeypatch.setattr(local_service.store, "put_if_absent", fail_persistence)
    if mode in {"permanent", "hang"}:
        monkeypatch.setattr(ingestion_module, "_LOAD_TERMINAL_RETRY_TIMEOUT_SEC", 0.5)
    accepted = await http.post(
        f"{BOOK}:load",
        headers={**HEADERS, "Prefer": "respond-async", "Idempotency-Key": mode},
    )
    assert accepted.status_code == 202, accepted.text
    op_id = accepted.json()["id"]
    try:
        if mode in {"foreign", "cancel"}:
            await asyncio.wait_for(exhausted.wait(), 5)
            if mode == "foreign":
                key = keys.operation_key(op_id)
                meta = await local_service.store.stat(key)
                body = json.loads(await local_service.store.get(key))
                body["owner"] = "another-api"
                await local_service.store.put_if_match(key, dumps(body), meta.etag)
                await redis_runtime.cache_set("fas:api:another-api", b"1", 60)
            else:
                cancelled = await http.post(
                    f"/v1/operations/{op_id}:cancel", headers=HEADERS
                )
                assert (
                    cancelled.status_code == 200
                    and cancelled.json()["status"] == "cancelled"
                )
    finally:
        release.set()

    await asyncio.wait_for(local_service.settle(), 5)
    current = await operation(http, accepted)
    assert loads == [1]
    assert (await local_service.books.read_head(JOB))[0] is not None
    if mode == "cancel":
        assert current["status"] == "cancelled" and current["result"] == {
            "actor": "alex"
        }
        assert await terminal_statuses(local_service, op_id) == ["cancelled"]
    else:
        assert current["status"] == "running" and current["result"] is None
        assert await terminal_statuses(local_service, op_id) == []
    if mode in {"cancel", "foreign"}:
        assert len(times) == 4
    elif mode == "permanent":
        assert 6 <= len(times) <= 2 * len(ingestion_module._LOAD_TERMINAL_WRITE_DELAYS)
        assert times[-1] - times[0] >= 0.045
    else:
        assert len(times) == 5


@pytest.mark.parametrize("entry", ["respond-async", "analyses"])
async def test_slow_initial_stage_keeps_native_storage_budget(
    http,
    local_service,
    redis_runtime,
    monkeypatch,
    entry,
):
    """An initial stage write slower than the extra retry budget still succeeds."""
    put = local_service.store.put_if_absent
    original_load = local_service.perform_load
    loads = []
    stages = []
    published = {}
    release = asyncio.Event()

    async def counted_load(*args, **kwargs):
        loads.append(1)
        await release.wait()
        head = await original_load(*args, **kwargs)
        published.update(
            build_key=head.build_key,
            derive_key=head.derive_key,
            state_seq=head.state_seq,
        )
        return head

    async def slow_stage(key, data):
        if key.startswith("operations/") and key.endswith("/load-terminal.json"):
            stages.append(key)
            await asyncio.sleep(5.3)
        return await put(key, data)

    monkeypatch.setattr(local_service, "perform_load", counted_load)
    monkeypatch.setattr(local_service.store, "put_if_absent", slow_stage)
    await local_service.refresh_owner_lease()
    headers = {**HEADERS, "Idempotency-Key": "slow-initial-stage"}
    try:
        if entry == "respond-async":
            accepted = await http.post(
                f"{BOOK}:load", headers={**headers, "Prefer": "respond-async"}
            )
        else:
            accepted = await http.post(
                f"{BOOK}/analyses",
                headers={**headers, "X-FAS-Deadline-Ms": "800"},
                json={"type": "ratios", "metrics": ["total_debt"]},
            )
        assert accepted.status_code == 202, accepted.text
        assert accepted.json()["kind"] == "book.load"
    finally:
        release.set()

    await asyncio.wait_for(local_service.settle(), 10)
    current = await operation(http, accepted)
    assert await redis_runtime.cache_get(f"fas:api:{local_service.ops.instance_id}")
    assert (await http.get(BOOK, headers=HEADERS)).status_code == 200
    assert loads == [1]
    assert stages == [keys.operation_load_terminal_key(current["id"])]
    assert current["status"] == "succeeded", current
    assert current["result"] == published
    assert await terminal_statuses(local_service, current["id"]) == ["succeeded"]


async def test_cold_analysis_shares_load_but_applies_its_own_floor(
    http,
    local_service,
    monkeypatch,
    settings,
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
            f"{BOOK}/analyses",
            json=body,
            headers={
                **SHORT,
                "Prefer": "respond-async",
                **(headers or {}),
                "Idempotency-Key": key,
            },
        )

    try:
        requests = [submit(f"cold-{i}") for i in range(5)]
        requests += [submit("cold-floor-0", 0), submit("cold-floor-1", 1)]
        *same, floor_0, floor_1 = await asyncio.gather(*requests)
        assert all(
            r.status_code == 202 and r.json()["kind"] == "book.load" for r in same
        )
        assert len({r.headers["operation-location"] for r in same}) == count == 1
        assert (
            len(
                await local_service.ops.list_ops(
                    kind="book.load", job_id=JOB, status=None
                )
            )
            == 1
        )
        for floor, response in enumerate((floor_0, floor_1)):
            assert (
                response.status_code == 409
                and response.json()["code"] == "request_in_progress"
            )
            assert response.json()["min_state_seq"] == floor
        delayed = await submit("cold-late")
        assert (
            delayed.headers["operation-location"]
            == same[0].headers["operation-location"]
            and count == 1
        )
        other = {**HEADERS, "X-User-Id": "other"}
        separate = await submit("cold-other", headers=other)
        assert separate.status_code == 202
        assert (
            separate.headers["operation-location"]
            != same[0].headers["operation-location"]
        )
        other_client = await submit(
            "cold-other-client", headers={"X-Client-Id": "phone"}
        )
        assert other_client.status_code == 202
        assert other_client.headers["operation-location"] not in {
            same[0].headers["operation-location"],
            separate.headers["operation-location"],
        }
        release.set()
        assert (await operation(http, same[0], wait_ms=10000))["status"] == "succeeded"
        original_enqueue = local_service.begin_analysis_stage
        enqueued = asyncio.Event()
        release_enqueue = asyncio.Event()
        joined = asyncio.Event()
        original_cache_get = local_service.support.cache_get

        async def hold_enqueue(*args, **kwargs):
            enqueued.set()
            await release_enqueue.wait()
            return await original_enqueue(*args, **kwargs)

        async def cache_get(key):
            # fas:sf:res: читает только ожидающий участник singleflight, не владелец замка.
            if str(key).startswith("fas:sf:res:"):
                joined.set()
            return await original_cache_get(key)

        monkeypatch.setattr(local_service.support, "cache_get", cache_get)
        monkeypatch.setattr(local_service, "begin_analysis_stage", hold_enqueue)
        first = asyncio.create_task(submit("cold-floor-0", 0))
        try:
            await asyncio.wait_for(enqueued.wait(), 5)
            second = asyncio.create_task(submit("warm-same-floor", 0))
            await asyncio.wait_for(joined.wait(), 5)
        finally:
            release_enqueue.set()
        pinned, shared = await asyncio.gather(first, second)
        assert (
            shared.headers["operation-location"] == pinned.headers["operation-location"]
        )
        assert pinned.status_code == 202 and pinned.json()["kind"] == "analysis"
        stage = pinned.json()["payload"]["stage_args"]
        head, _ = await local_service.books.read_head(JOB)
        assert (stage["build_key"], stage["state_seq"], stage["derive_key"]) == (
            head.build_key,
            head.state_seq,
            head.derive_key,
        )
        floored = await submit("cold-floor-1", 1)
        assert floored.status_code == 409 and floored.json()["state_seq"] == 0
    finally:
        release.set()
        await local_service.settle()
        local_service.jobs = None
        await jobs.shutdown()


async def test_replacement_cold_generation_does_not_replay_failed_id(
    http, local_service, redis_runtime, monkeypatch
):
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
        return await http.post(
            f"{BOOK}/analyses",
            json={"type": "ratios", "metrics": ["gross_margin"]},
            headers={**SHORT, "Prefer": "respond-async", "Idempotency-Key": key},
        )

    try:
        one = await submit("ind-first")
        assert one.status_code == 202, one.text
        old_id = one.json()["id"]
        release_first.set()
        assert (await operation(http, one, wait_ms=5000))["status"] == "failed"
        a = asyncio.create_task(submit("ind-a"))
        async with asyncio.timeout(4):
            while calls < 2:
                await asyncio.sleep(0.01)
        second = await submit("ind-b")
        first = await a
        assert first.status_code == second.status_code == 202, (first.text, second.text)
        assert (first.json()["id"], second.json()["id"]) == (
            first.json()["id"],
            first.json()["id"],
        ), (old_id, first.json()["id"], second.json()["id"], calls)
        assert first.json()["id"] != old_id and calls == 2
    finally:
        release_first.set()
        release_next.set()


async def test_parallel_cold_caller_keeps_own_deadline(
    http, local_service, monkeypatch
):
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
        return await http.post(
            f"{BOOK}/analyses",
            json={"type": "ratios", "metrics": ["gross_margin"]},
            headers={
                **HEADERS,
                "X-FAS-Deadline-Ms": str(millis),
                "Prefer": "respond-async",
                "Idempotency-Key": key,
            },
        )

    leader = asyncio.create_task(submit("ind-slow-owner", 3000))
    try:
        await asyncio.wait_for(entered.wait(), 4)
        follower = await submit("ind-short-follower", 900)
        a = await leader
        print(f"{a.status_code=}, {follower.status_code=}, {calls=}, {follower.text=}")
        assert a.status_code == 202
        assert follower.status_code == 202, follower.text
        assert (
            a.headers["operation-location"] == follower.headers["operation-location"]
            and calls == 1
        )
    finally:
        release.set()


async def test_cold_preparation_survives_timeout_during_id_registration(
    http,
    local_service,
    redis_runtime,
    monkeypatch,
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
        return await http.post(
            f"{BOOK}/analyses",
            json={"type": "ratios", "metrics": ["gross_margin"]},
            headers={**SHORT, "Idempotency-Key": key, "Prefer": "respond-async"},
        )

    first = asyncio.create_task(submit("timed-out-during-registration"))
    try:
        await asyncio.wait_for(wrote_pointer.wait(), 2)
        timed_out = await first
        assert timed_out.status_code == 504 and calls == 0
        release_registration.set()
        posted = await submit("after-registration-timeout")
        assert posted.status_code == 202 and calls == 1
        assert (
            len(
                await local_service.ops.list_ops(
                    kind="book.load", job_id=JOB, status=None
                )
            )
            == 1
        )
        release_load.set()
        assert (await operation(http, posted, wait_ms=10000))["status"] == "succeeded"
    finally:
        release_registration.set()
        release_load.set()
