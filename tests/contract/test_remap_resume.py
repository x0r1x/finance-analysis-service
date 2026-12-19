"""Хвост пересчёта глоссария не закрывается успехом, пока книги ещё остались."""

from __future__ import annotations

import asyncio

import pytest

from finance_analysis.application.service import FasService
from finance_analysis.domain.book import Actor
from finance_analysis.domain.kernel import GlossaryRegression
from tests.books import job_id
from tests.conftest import JOB

RVI = job_id("rvi")

pytestmark = pytest.mark.asyncio


def _install(local_service, fake) -> None:
    local_service.remap_glossary = fake
    local_service.settings.remap_batch_books = 1
    local_service.settings.remap_books_per_min = 6000


async def _wait_calls(calls: list, predicate, timeout: float = 2) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(calls)


async def test_remap_stays_running_with_heartbeat_until_the_tail_is_done(local_service):
    gate = asyncio.Event()
    calls: list[tuple] = []

    async def fake(*, limit=None, cursor=None):
        calls.append((limit, cursor))
        if limit is None:
            return {
                "jobs": ["job-a", "job-b", "job-c"],
                "remaining": [],
                "glossary": "g1",
                "cursor": "job-c",
            }
        if cursor is None:
            return {
                "jobs": ["job-a"],
                "remaining": ["job-b", "job-c"],
                "glossary": "g1",
                "cursor": "job-a",
            }
        if cursor == "job-a":
            await gate.wait()
            return {
                "jobs": ["job-b"],
                "remaining": ["job-c"],
                "glossary": "g1",
                "cursor": "job-b",
            }
        return {"jobs": ["job-c"], "remaining": [], "glossary": "g1", "cursor": "job-c"}

    _install(local_service, fake)
    started = await local_service.begin_remap()
    op_id = started["operation"]
    await _wait_calls(calls, lambda: (1, "job-a") in calls)

    current = await local_service.ops.get_op(op_id)
    assert current["status"] == "running"
    assert current["payload"]["stage"] == "glossary.remap"
    assert current["payload"]["stage_args"]["cursor"] == "job-a"
    assert current["payload"]["queue"] == "fas:glossary"
    assert await local_service.support.cache_get(f"fas:op:{op_id}:hb")
    assert (
        local_service.stages["glossary.remap"].__func__
        is FasService.perform_glossary_remap
    )
    assert local_service.stages["glossary.remap"].__self__ is local_service

    gate.set()
    done = await local_service.ops.wait_op(op_id, 5000)
    assert done["status"] == "succeeded", done
    assert any(limit is None for limit, _cursor in calls)
    assert (1, "job-b") in calls


async def test_remap_requeue_resumes_from_the_payload_cursor(local_service):
    gate = asyncio.Event()
    calls: list[tuple] = []

    async def fake(*, limit=None, cursor=None):
        calls.append((limit, cursor))
        if limit is None:
            return {
                "jobs": ["job-b"],
                "remaining": [],
                "glossary": "g1",
                "cursor": "job-b",
            }
        if cursor == "job-a":
            await gate.wait()
            return {
                "jobs": ["job-b"],
                "remaining": [],
                "glossary": "g1",
                "cursor": "job-b",
            }
        raise AssertionError(f"пересчёт начался не с курсора: {limit} {cursor}")

    _install(local_service, fake)
    op = await local_service.ops.create_op(
        "glossary.remap",
        None,
        Actor(user_id="system"),
        {
            "stage": "glossary.remap",
            "stage_args": {"cursor": "job-a"},
            "queue": "fas:glossary",
        },
    )
    task = asyncio.create_task(local_service.perform_glossary_remap(op_id=op["id"]))
    await _wait_calls(calls, lambda: calls == [(1, "job-a")])
    assert (await local_service.ops.get_op(op["id"]))["status"] == "running"
    assert await local_service.support.cache_get(f"fas:op:{op['id']}:hb")
    gate.set()
    result = await task
    assert result["remaining"] == []
    assert (await local_service.ops.get_op(op["id"]))["status"] == "running"
    assert any(limit is None for limit, _cursor in calls)


async def test_remap_batch_snapshot_and_rollback_restores_inferred(local_service):
    # Книга пинит глоссарий при загрузке. Голова должна уже существовать, иначе pin остаётся none.
    await local_service.glossary.bootstrap()
    await local_service.perform_load(JOB, actor=Actor(), fence=1)
    await local_service.perform_load(RVI, actor=Actor(), fence=1)
    state = await local_service.glossary.bootstrap()
    before = state["active"]
    released = await local_service.glossary.release(
        [
            {
                "op": "add_label",
                "concept": "cfads",
                "kind": "alt",
                "lang": "en",
                "text": "zz canary token",
            }
        ],
        f"h-{state['seq']}",
    )
    await local_service.glossary.transition(
        released["version"], "active", released["etag"]
    )
    moved = await local_service.remap_glossary(limit=1)
    first, second = sorted((JOB, RVI))
    assert moved["jobs"] == [first] and second in moved["remaining"]
    stayed = (await local_service.books.read_head(second))[0]
    shifted = (await local_service.books.read_head(first))[0]
    assert stayed.versions["glossary"] == before
    assert shifted.versions["glossary"] == released["version"]
    view = await local_service.describe(second, stayed, fresh=False)
    assert view.body["versions"]["glossary"] == before

    head = (await local_service.books.read_head(RVI))[0]
    rows = await local_service.books.dataset_rows(RVI, head, "dim_row")
    cfads = next(
        row for row in rows if row["label"] == "CFADS" and row["kind"] == "fact"
    )
    debt = next(
        row
        for row in rows
        if row["label"] == "Total debt service" and row["kind"] == "fact"
    )
    posted = await local_service.submit_decisions(
        RVI,
        {
            "decisions": [
                {
                    "kind": "concept.set",
                    "target": debt["binding_key"],
                    "value": "debt_service",
                    "expected_seq": None,
                }
            ]
        },
        Actor(user_id="alex", client_id="desk"),
        wait_sec=60,
    )
    assert posted["results"][0]["status"] == "accepted", posted
    state = await local_service.glossary.bootstrap()
    removed = await local_service.glossary.release(
        [
            {
                "op": "remove_label",
                "concept": "cfads",
                "kind": "alt",
                "lang": "en",
                "text": "CFADS",
            }
        ],
        f"h-{state['seq']}",
    )
    with pytest.raises(GlossaryRegression):
        await local_service.glossary.transition(
            removed["version"], "active", removed["etag"]
        )
    await local_service.glossary.transition(
        removed["version"],
        "active",
        removed["etag"],
        force=True,
        reason="тест отката метки",
    )
    await local_service.remap_glossary()
    fresh = (await local_service.books.read_head(RVI))[0]
    bindings = await local_service.books.dataset_rows(RVI, fresh, "bindings")
    dropped = next(
        row for row in bindings if row["binding_key"] == cfads["binding_key"]
    )
    kept = next(row for row in bindings if row["binding_key"] == debt["binding_key"])
    assert dropped["status"] == "unknown"
    assert kept["source"] == "confirmed" and kept["effective_concept"] == "debt_service"

    await local_service.glossary.rollback(
        f"h-{(await local_service.glossary.bootstrap())['seq']}"
    )
    await local_service.remap_glossary()
    restored_head = (await local_service.books.read_head(RVI))[0]
    restored = await local_service.books.dataset_rows(RVI, restored_head, "bindings")
    back = next(row for row in restored if row["binding_key"] == cfads["binding_key"])
    still = next(row for row in restored if row["binding_key"] == debt["binding_key"])
    # Стадия 6 поднимает лексическую строку до verified, когда cfads, debt_service и dscr сходятся.
    assert (
        back["status"] == "bound"
        and back["effective_concept"] == "cfads"
        and back["source"] in {"inferred", "verified"}
    )
    assert (
        still["source"] == "confirmed" and still["effective_concept"] == "debt_service"
    )
