"""Сверка full до начала расчёта в wait и после чтения воркером."""

import asyncio
import json
import time
from contextlib import ExitStack

import pytest

from finance_analysis.adapters.queue.broker.fairness import (
    complete,
    fair_keys,
    holder_op_ids,
    push_waiting,
    release_claim,
)
from finance_analysis.adapters.queue.execution import runner as run_tasks
from finance_analysis.adapters.queue.interactive import delivery as slot_tasks
from finance_analysis.adapters.queue.jobs import TaskiqJobs
from finance_analysis.adapters.queue.names import (
    CONSUMER_GROUP,
    INTERACTIVE,
    MAINTENANCE,
)
from finance_analysis.adapters.queue.reconcile import operations as reconcile_tasks
from finance_analysis.adapters.queue.reconcile.operations import (
    _awaiting_delivery,
    _interactive_leases,
    reconcile_operations,
)
from finance_analysis.application.operations import (
    append_event,
    create_op,
    read_events,
    read_op,
)
from finance_analysis.domain.book import Actor
from tests.books import job_id
from tests.chaos.harness import SchedulerProc, WorkerProc, wait_started, wait_status
from tests.contract.conftest import _client
from tests.contract.test_interactive_slot import _backdate, _bound


@pytest.fixture
def settings(settings):
    settings.op_stale_sec = 2
    settings.op_heartbeat_sec = 0.5
    return settings


async def _deliveries(redis, op_id):
    rows = await redis.xrange(INTERACTIVE)
    return sum(
        json.loads(fields[b"data"])["args"][0]["op_id"] == op_id for _, fields in rows
    )


async def _wait_for_tick(redis):
    async with asyncio.timeout(15):
        while True:
            for _, fields in await redis.xrange(MAINTENANCE):
                if (
                    json.loads(fields[b"data"])["task_name"]
                    == "fas.reconcile_operations"
                ):
                    group = (await redis.xinfo_groups(MAINTENANCE))[0]
                    if group["lag"] == 0 and not group["pending"]:
                        return
            await asyncio.sleep(0.05)


async def _pending(redis, op_id):
    for msg_id, fields in await redis.xrange(INTERACTIVE):
        if json.loads(fields[b"data"])["args"][0]["op_id"] == op_id:
            rows = await redis.xpending_range(
                INTERACTIVE, CONSUMER_GROUP, msg_id, msg_id, 1
            )
            return rows[0] if rows else None
    return None


async def test_leases_match_delivered_task_and_user_across_pages(
    settings, redis_runtime
):
    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        async with redis.pipeline(transaction=False) as pipe:
            for n in range(150):
                payload = {"op_id": str(n), "user_id": "other", "queue": INTERACTIVE}
                pipe.xadd(
                    INTERACTIVE,
                    {"data": json.dumps({"task_name": "other", "args": [payload]})},
                )
            await pipe.execute()
        first = await jobs.submit(
            "analysis",
            {"stage": "analysis.full"},
            queue=INTERACTIVE,
            actor=Actor(user_id="x"),
        )
        second = await jobs.submit(
            "analysis",
            {"stage": "analysis.full"},
            queue=INTERACTIVE,
            actor=Actor(user_id="y"),
        )
        await redis.xreadgroup(CONSUMER_GROUP, "worker", {INTERACTIVE: ">"}, count=200)
        assert await _interactive_leases(jobs) == {
            "x": {first["id"]},
            "y": {second["id"]},
        }


async def test_only_unstarted_full_with_current_delivery_lease_is_protected(
    settings, redis_runtime
):
    settings.op_stale_sec = 0
    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        ids = {}
        for user in ("expired", "started", "acked", "live", "unread"):
            op = await jobs.submit(
                "analysis",
                {"stage": "analysis.full"},
                queue=INTERACTIVE,
                actor=Actor(user_id=user),
            )
            ids[user] = op["id"]
        await redis.xreadgroup(CONSUMER_GROUP, "worker", {INTERACTIVE: ">"}, count=4)
        expired = await _pending(redis, ids["expired"])
        await redis.xclaim(
            INTERACTIVE,
            CONSUMER_GROUP,
            "worker",
            0,
            [expired["message_id"]],
            idle=settings.taskiq_idle_timeout_ms + 1,
            justid=True,
        )
        acked = await _pending(redis, ids["acked"])
        await redis.xack(INTERACTIVE, CONSUMER_GROUP, acked["message_id"])
        await append_event(
            jobs.store,
            ids["started"],
            {"type": "run.started", "status": "running", "run_attempt": 1},
        )

        for user in ("live", "started"):
            waiter = await jobs.submit(
                "analysis",
                {"stage": "analysis.full"},
                queue=INTERACTIVE,
                actor=Actor(user_id=user),
            )
            ids[user + "-wait"] = waiter["id"]
        assert await reconcile_operations() == {"resent": 0, "closed": 5}
        for user, op_id in ids.items():
            current = await read_op(jobs.store, op_id)
            assert current["status"] == (
                "running" if user in {"live", "live-wait"} else "failed"
            ), user
            assert await _deliveries(redis, op_id) == (
                0 if user.endswith("-wait") else 1
            )
        live = await _pending(redis, ids["live"])
        await redis.xack(INTERACTIVE, CONSUMER_GROUP, live["message_id"])
        assert await reconcile_operations() == {"resent": 0, "closed": 2}
        assert (await read_op(jobs.store, ids["live"]))["status"] == "failed"


@pytest.mark.parametrize("phase", ["held", "unread", "pending", "lost"])
async def test_full_leaves_wait_during_reconciliation(
    settings, redis_runtime, monkeypatch, phase
):
    """Первый снимок PEL → complete → передача → чтение уже пустого wait."""
    settings.op_stale_sec = 1
    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        user = "handoff"
        actor = Actor(user_id=user)
        owner = await jobs.submit(
            "probe", {"stage": "sleep"}, queue=INTERACTIVE, actor=actor
        )
        full = await jobs.submit(
            "analysis", {"stage": "analysis.full"}, queue=INTERACTIVE, actor=actor
        )
        follower = await jobs.submit(
            "analysis", {"stage": "analysis.full"}, queue=INTERACTIVE, actor=actor
        )
        op_id = full["id"]
        await redis.xreadgroup(CONSUMER_GROUP, "worker", {INTERACTIVE: ">"}, count=1)
        prior = await _pending(redis, owner["id"])
        await redis.xack(INTERACTIVE, CONSUMER_GROUP, prior["message_id"])
        await append_event(jobs.store, owner["id"], {"status": "cancelled"})
        await asyncio.sleep(settings.op_stale_sec + 0.1)

        async def transfer(rt):
            leases = await _interactive_leases(rt)
            assert op_id not in leases.get(user, set())
            monkeypatch.setattr(
                reconcile_tasks, "_interactive_leases", _interactive_leases
            )
            payload = await complete(redis, INTERACTIVE, user)
            assert payload["op_id"] == op_id
            if phase == "lost":
                await release_claim(redis, INTERACTIVE, user, op_id, delivered=False)
            if phase in {"unread", "pending"}:
                await jobs.kick(payload)
            if phase == "pending":
                await redis.xreadgroup(
                    CONSUMER_GROUP, "worker", {INTERACTIVE: ">"}, count=1
                )
                assert await _pending(redis, op_id)
            return leases

        monkeypatch.setattr(reconcile_tasks, "_interactive_leases", transfer)
        assert await reconcile_operations() == {
            "resent": 0,
            "closed": 2 if phase == "lost" else 0,
        }
        waiting, _ = await slot_tasks._waiting(redis, fair_keys(INTERACTIVE, user)[1])
        assert waiting == {follower["id"]}
        if phase != "lost":
            assert (await read_op(jobs.store, op_id))["status"] == "running"
            assert (await read_op(jobs.store, follower["id"]))["status"] == "running"
            if phase == "held":
                await release_claim(redis, INTERACTIVE, user, op_id, delivered=False)
            elif phase == "pending":
                pending = await _pending(redis, op_id)
                await redis.xack(INTERACTIVE, CONSUMER_GROUP, pending["message_id"])
            else:
                await asyncio.sleep(settings.op_stale_sec + 0.1)
            assert await reconcile_operations() == {"resent": 0, "closed": 2}
        assert (await read_op(jobs.store, op_id))["error"][
            "code"
        ] == "dependency_unavailable"
        assert (await read_op(jobs.store, follower["id"]))["error"][
            "code"
        ] == "dependency_unavailable"
        assert await _deliveries(redis, op_id) == int(phase in {"unread", "pending"})


@pytest.mark.parametrize("terminal", ["succeeded", "failed"])
@pytest.mark.parametrize("loss", ["ack", "deleted", "expired"])
async def test_worker_holds_slot_only_until_delivery_lost(
    settings, redis_runtime, loss, terminal
):
    """После DEL heartbeat и до _release_fair за владельцем ждут два full."""
    async with _bound(settings, redis_runtime) as jobs:
        redis = jobs.redis
        actor = Actor(user_id="handoff")
        first, *waiting = [
            (
                await jobs.submit(
                    "analysis",
                    {"stage": "analysis.full"},
                    queue=INTERACTIVE,
                    actor=actor,
                )
            )["id"]
            for _ in range(3)
        ]
        for op_id in waiting:
            await _backdate(jobs.store, op_id)
        await redis.xreadgroup(CONSUMER_GROUP, "worker", {INTERACTIVE: ">"}, count=1)
        msg_id = (await _pending(redis, first))["message_id"]
        assert await run_tasks._begin_run(jobs, first) == ("run", 1)
        await redis.set(f"fas:op:{first}:hb", f"1:{time.time()}")
        fields = (
            {"result": {}}
            if terminal == "succeeded"
            else {"error": {"code": "not_found", "status": 404}}
        )
        assert await slot_tasks._finish(jobs, first, 1, terminal, **fields)
        await redis.delete(f"fas:op:{first}:hb")
        assert await reconcile_operations() == {"resent": 0, "closed": 0}

        if loss == "ack":
            await redis.xack(INTERACTIVE, CONSUMER_GROUP, msg_id)
        elif loss == "deleted":
            await redis.xdel(INTERACTIVE, msg_id)
        else:
            await redis.xclaim(
                INTERACTIVE,
                CONSUMER_GROUP,
                "worker",
                0,
                [msg_id],
                idle=settings.taskiq_idle_timeout_ms + 1,
                justid=True,
            )
        assert await reconcile_operations() == {"resent": 0, "closed": 2}
        assert (await read_op(jobs.store, first))["status"] == terminal
        for op_id in waiting:
            assert (await read_op(jobs.store, op_id))["error"][
                "code"
            ] == "dependency_unavailable"
            assert await _deliveries(redis, op_id) == 0


async def test_reconciled_failure_does_not_hold_slot(settings, redis_runtime):
    """Сверка закрыла зависшую попытку. Брокер ещё продлевает её доставку."""
    settings.op_stale_sec = 30
    async with _bound(settings, redis_runtime) as jobs:
        actor = Actor(user_id="orphan")
        first, second = [
            (
                await jobs.submit(
                    "analysis",
                    {"stage": "analysis.full"},
                    queue=INTERACTIVE,
                    actor=actor,
                )
            )["id"]
            for _ in range(2)
        ]
        await jobs.redis.xreadgroup(
            CONSUMER_GROUP, "worker", {INTERACTIVE: ">"}, count=1
        )
        assert await run_tasks._begin_run(jobs, first) == ("run", 1)
        await jobs.redis.set(f"fas:op:{first}:hb", f"1:{time.time() - 60}")
        assert await reconcile_operations() == {"resent": 0, "closed": 1}
        failed = await read_op(jobs.store, first)
        assert failed["error"]["code"] == "dependency_unavailable"
        assert "_reconciled" not in failed
        assert set((await read_events(jobs.store, first))[-1]) == {
            "seq",
            "at",
            "status",
            "error",
        }
        await jobs.redis.delete(f"fas:op:{first}:hb")
        await _backdate(jobs.store, second)
        assert await _pending(jobs.redis, first)
        assert await reconcile_operations() == {"resent": 0, "closed": 1}
        assert (await read_op(jobs.store, second))["error"][
            "code"
        ] == "dependency_unavailable"

        # После requeue тот же отказ может вернуть сам воркер.
        await append_event(jobs.store, first, {"type": "requeue", "status": "running"})
        assert await run_tasks._begin_run(jobs, first) == ("run", 2)
        assert await slot_tasks._finish(jobs, first, 2, "failed", error=failed["error"])
        assert await reconcile_tasks._live_lease_holder(jobs, first)
        assert not await reconcile_tasks._live_lease_holder(jobs, first, pending=False)


@pytest.mark.parametrize("change", ["attempt", "heartbeat"])
async def test_worker_progress_during_stale_check(
    settings, redis_runtime, monkeypatch, change
):
    async with _bound(settings, redis_runtime) as jobs:
        op = await jobs.submit(
            "analysis", {"stage": "analysis.full"}, queue=INTERACTIVE, actor=Actor()
        )
        op_id = op["id"]
        key = f"fas:op:{op_id}:hb"
        if change == "heartbeat":
            await append_event(
                jobs.store,
                op_id,
                {"type": "run.started", "status": "running", "run_attempt": 1},
            )
        await jobs.redis.set(key, f"1:{time.time() - 60}")
        original = reconcile_tasks.stale

        async def progress(rt, target, **kwargs):
            stale = await original(rt, target, **kwargs)
            monkeypatch.setattr(reconcile_tasks, "stale", original)
            assert stale and target == op_id
            if change == "attempt":
                await append_event(
                    jobs.store,
                    op_id,
                    {"type": "run.started", "status": "running", "run_attempt": 1},
                )
            else:
                await jobs.redis.set(key, f"1:{time.time()}")
            return stale

        monkeypatch.setattr(reconcile_tasks, "stale", progress)
        assert await reconcile_operations() == {"resent": 0, "closed": 0}
        assert (await read_op(jobs.store, op_id))["status"] == "running"
        await jobs.redis.set(key, f"1:{time.time() - 60}")
        assert await reconcile_operations() == {"resent": 0, "closed": 1}


@pytest.mark.parametrize("owner", ["cancelled", "starting", "expired", "requeued"])
async def test_slot_until_ack_or_first_heartbeat(app, settings, redis_runtime, owner):
    """Долгое ожидание не расходует время на первый heartbeat новой попытки."""
    settings.op_stale_sec = 60
    settings.op_heartbeat_sec = 5
    async with _bound(settings, redis_runtime) as jobs:
        actor = Actor(user_id="waiting", client_id="desk")
        body = {"stage": "analysis.full"}
        first, second = [
            (await jobs.submit("analysis", body, queue=INTERACTIVE, actor=actor))["id"]
            for _ in range(2)
        ]
        for op_id in (first, second):
            await _backdate(jobs.store, op_id)
        await jobs.redis.xreadgroup(
            CONSUMER_GROUP, "worker", {INTERACTIVE: ">"}, count=1
        )
        pending = await _pending(jobs.redis, first)
        if owner == "cancelled":
            async with _client(app) as client:
                reply = await client.post(
                    f"/v1/operations/{first}:cancel",
                    headers={"X-User-Id": "waiting", "X-Client-Id": "desk"},
                )
                assert reply.json()["status"] == "cancelled"
        else:
            if owner == "requeued":
                await append_event(jobs.store, first, {"status": "failed"})
                await append_event(
                    jobs.store, first, {"status": "running", "type": "requeue"}
                )
            # 15 с больше двух интервалов heartbeat, но меньше порога зависания.
            old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 15))
            await append_event(
                jobs.store,
                first,
                {
                    "type": "run.started",
                    "run_attempt": 1,
                    "status": "running",
                    "at": old,
                },
            )
            if owner == "starting":
                await jobs.redis.set(f"fas:op:{first}:attempt", 1)
                assert await run_tasks._begin_run(jobs, first) == ("run", 2)
            await append_event(
                jobs.store, first, {"type": "progress", "stage": "loading"}
            )

        if owner in {"cancelled", "starting"}:
            assert await reconcile_operations() == {"resent": 0, "closed": 0}
            assert (await read_op(jobs.store, second))["status"] == "running"
        if owner == "cancelled":
            await jobs.redis.xack(INTERACTIVE, CONSUMER_GROUP, pending["message_id"])
            assert await reconcile_operations() == {"resent": 0, "closed": 1}
            assert (await read_op(jobs.store, first))["status"] == "cancelled"
        else:
            # Старая попытка и свежий progress не дают нового окна. Сама аренда ещё жива.
            if owner == "starting":
                settings.op_stale_sec = 0
            assert await reconcile_operations() == {"resent": 0, "closed": 2}
            assert (await read_op(jobs.store, first))["status"] == "failed"
        assert (await read_op(jobs.store, second))["status"] == "failed"
        assert await _deliveries(jobs.redis, second) == 0


@pytest.mark.parametrize("stage", ["analysis.full", None])
async def test_cancellation_wins_during_reconcile_write(
    app, settings, redis_runtime, monkeypatch, stage
):
    settings.op_stale_sec = 0
    settings.sse_enabled = True
    async with _bound(settings, redis_runtime) as jobs, _client(app) as client:
        actor = Actor(user_id="race", client_id="desk")
        headers = {"X-User-Id": actor.user_id, "X-Client-Id": actor.client_id}
        op = await jobs.submit(
            "analysis", {"stage": stage}, queue=INTERACTIVE, actor=actor
        )
        path = f"/v1/operations/{op['id']}"
        put = jobs.store.put_if_absent

        async def cancel_before_write(key, data):
            if "/events/" in key and json.loads(data).get("status") == "failed":
                monkeypatch.setattr(jobs.store, "put_if_absent", put)
                response = await client.post(f"{path}:cancel", headers=headers)
                assert response.json()["status"] == "cancelled"
            return await put(key, data)

        monkeypatch.setattr(jobs.store, "put_if_absent", cancel_before_write)
        result = await reconcile_operations()
        assert (await client.get(path, headers=headers)).json()["status"] == "cancelled"
        after = await client.get(
            f"{path}/events", headers={**headers, "Last-Event-ID": "1"}
        )
        assert after.status_code == 200 and not after.text
        assert [e["status"] for e in await read_events(jobs.store, op["id"])] == [
            "cancelled"
        ]
        assert result == {"resent": 0, "closed": 0}


async def test_full_pending_before_first_run(app, settings, local_service, tmp_path):
    """Брокер уже получил full, но все восемь мест Receiver заняты."""
    settings.taskiq_idle_timeout_ms = 3000
    settings.taskiq_lease_refresh_sec = 0.4
    book = job_id("rvi")
    path = f"/v1/books/{book}/analyses"
    headers = {"X-User-Id": "queued", "X-Client-Id": "desk"}
    await local_service.perform_load(book, actor=Actor(), fence=1)
    jobs = await TaskiqJobs.open(settings)
    local_service.jobs = jobs
    redis = jobs.redis
    try:
        await jobs.startup()
        with ExitStack() as children:
            for queue in (INTERACTIVE, MAINTENANCE):
                worker = WorkerProc(settings, tmp_path, queue, queue=queue, max_async=8)
                children.callback(worker.stop)
                await asyncio.to_thread(worker.wait_ready, 40)

            busy = []
            for index in range(8):
                owner = await jobs.submit(
                    "probe",
                    {"stage": "sleep", "stage_args": {"seconds": 300}},
                    queue=INTERACTIVE,
                    actor=Actor(user_id=f"busy-{index}"),
                )
                busy.append(owner["id"])
            await asyncio.gather(*(wait_started(redis, op_id) for op_id in busy))
            async with _client(app, timeout=60) as client:
                response = await client.post(
                    path, headers=headers, json={"type": "full", "metrics": ["dscr"]}
                )
                assert response.status_code == 202, response.text
                op_id = response.json()["id"]
                async with asyncio.timeout(5):
                    while not await _pending(redis, op_id):
                        await asyncio.sleep(0.05)

                await asyncio.sleep(settings.op_stale_sec + 0.1)
                scheduler = SchedulerProc(settings, tmp_path, "scheduler")
                children.callback(scheduler.stop)
                await asyncio.to_thread(scheduler.wait_ready, 40)
                await _wait_for_tick(redis)

                pending = await _pending(redis, op_id)
                assert (
                    pending
                    and pending["time_since_delivered"]
                    < settings.taskiq_idle_timeout_ms
                )
                assert await redis.exists(
                    *(f"fas:op:{item}:hb" for item in busy)
                ) == len(busy)
                assert not await redis.exists(f"fas:op:{op_id}:hb")
                current = await read_op(jobs.store, op_id)
                assert current["run_attempt"] == 0
                assert current["status"] == "running", current.get("error")
                released = await client.post(
                    f"/v1/operations/{busy[0]}:cancel",
                    headers={"X-User-Id": "busy-0", "X-Client-Id": "anonymous"},
                )
                assert released.json()["status"] == "cancelled"
                done = await wait_status(jobs.store, op_id, timeout=90)
                assert done["status"] == "succeeded", done.get("error")
                assert done["run_attempt"] == 1
                assert await _deliveries(redis, op_id) == 1
                events = await read_events(jobs.store, op_id)
                assert sum(event.get("type") == "run.started" for event in events) == 1
                assert sum(event.get("status") == "succeeded" for event in events) == 1
                result = await client.get(
                    f"{path}/{current['payload']['analysis_id']}", headers=headers
                )
                assert result.status_code == 200, result.text
    finally:
        local_service.jobs = None
        await jobs.shutdown()


async def test_full_waits_for_live_slot(
    app, settings, local_service, task_workers, tmp_path
):
    jobs = task_workers
    redis = jobs.redis
    actor = Actor(user_id="alex", client_id="desk")
    headers = {"X-User-Id": actor.user_id, "X-Client-Id": actor.client_id}
    book = job_id("rvi")
    path = f"/v1/books/{book}/analyses"
    await local_service.perform_load(book, actor=actor, fence=1)

    with ExitStack() as children:
        worker = WorkerProc(settings, tmp_path, "maintenance", queue=MAINTENANCE)
        children.callback(worker.stop)
        await asyncio.to_thread(worker.wait_ready, 40)
        owner = await jobs.submit(
            "probe",
            {"stage": "sleep", "stage_args": {"seconds": settings.op_stale_sec + 20}},
            queue=INTERACTIVE,
            actor=actor,
        )
        await wait_started(redis, owner["id"])
        async with _client(app, timeout=60) as client:
            accepted = await client.post(
                path, headers=headers, json={"type": "full", "metrics": ["dscr"]}
            )
            assert accepted.status_code == 202, accepted.text
            op_id = accepted.json()["id"]
            wait = fair_keys(INTERACTIVE, actor.user_id)[1]
            assert json.loads(await redis.lindex(wait, 0))["op_id"] == op_id

            other = await client.post(
                path, headers=headers, json={"type": "full", "render": "json"}
            )
            assert other.status_code == 202, other.text
            cancelled = other.json()["id"]
            assert cancelled != op_id
            reply = await client.post(
                f"/v1/operations/{cancelled}:cancel", headers=headers
            )
            assert reply.json()["status"] == "cancelled"

            # У одного запроса потеряна запись wait, у другого нет держателя.
            payload = {
                "stage": "analysis.full",
                "queue": INTERACTIVE,
                "user_id": actor.user_id,
            }
            missing = await create_op(jobs.store, "analysis", book, actor, payload)
            orphan = Actor(user_id="orphan")
            payload = dict(payload, user_id=orphan.user_id)
            lost = await create_op(jobs.store, "analysis", book, orphan, payload)
            await push_waiting(
                redis, INTERACTIVE, orphan.user_id, dict(payload, op_id=lost["id"])
            )

            await asyncio.sleep(settings.op_stale_sec + 0.1)
            scheduler = SchedulerProc(settings, tmp_path, "scheduler")
            children.callback(scheduler.stop)
            await asyncio.to_thread(scheduler.wait_ready, 40)
            await _wait_for_tick(redis)
            for control in (missing, lost):
                failed = await read_op(jobs.store, control["id"])
                assert failed["status"] == "failed"
                assert failed["error"]["code"] == "dependency_unavailable"
                assert await _deliveries(redis, control["id"]) == 0

            assert await redis.exists(f"fas:op:{owner['id']}:hb")
            assert await _deliveries(redis, op_id) == 0
            current = await read_op(jobs.store, op_id)
            assert current["run_attempt"] == 0
            assert current["status"] == "running", current.get("error")
            assert json.loads(await redis.lindex(wait, 0))["op_id"] == op_id

            assert (await wait_status(jobs.store, owner["id"]))["status"] == "succeeded"
            done = await wait_status(jobs.store, op_id, timeout=60)
            assert done["status"] == "succeeded", done.get("error")
            assert await _deliveries(redis, op_id) == 1
            events = await read_events(jobs.store, op_id)
            assert sum(event.get("type") == "run.started" for event in events) == 1
            assert sum(event.get("status") == "succeeded" for event in events) == 1
            analysis_id = current["payload"]["analysis_id"]
            assert done["result"]["analysis_id"] == analysis_id
            result = await client.get(f"{path}/{analysis_id}", headers=headers)
            assert result.status_code == 200, result.text

            async with asyncio.timeout(10):
                while not await _deliveries(redis, cancelled) or await holder_op_ids(
                    redis, INTERACTIVE, actor.user_id
                ):
                    await asyncio.sleep(0.05)
            assert (await read_op(jobs.store, cancelled))["status"] == "cancelled"
            assert [e["status"] for e in await read_events(jobs.store, cancelled)] == [
                "cancelled"
            ]


async def test_stream_record_alone_does_not_prove_live_holder(settings, redis_runtime):
    jobs = await TaskiqJobs.open(settings)
    await jobs.startup()
    try:
        actor = Actor(user_id="another")
        first = await jobs.submit(
            "probe", {"stage": "sleep"}, queue=INTERACTIVE, actor=actor
        )
        waiting = await jobs.submit(
            "analysis", {"stage": "analysis.full"}, queue=INTERACTIVE, actor=actor
        )
        assert await holder_op_ids(jobs.redis, INTERACTIVE, actor.user_id) == {
            first["id"]
        }
        assert not await _awaiting_delivery(jobs, waiting, set())
        key = f"fas:op:{first['id']}:hb"
        await jobs.redis.set(key, f"1:{time.time() - 60}")
        assert not await _awaiting_delivery(jobs, waiting, set())
        await jobs.redis.set(key, f"1:{time.time()}")
        assert await _awaiting_delivery(jobs, waiting, set())
        assert not await _awaiting_delivery(jobs, dict(waiting, run_attempt=1), set())
    finally:
        await jobs.shutdown()
