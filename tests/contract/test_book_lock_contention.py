"""Занятый замок книги не обрывает подготовку отказом."""

# ruff: noqa: F811

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest

from finance_analysis.application.ports import Fence
from finance_analysis.application.service.context import _LockTimeout
from finance_analysis.domain.book import Actor, Head
from tests.conftest import JOB
from tests.contract.test_decisions_deadline import BOOK, http, operation  # noqa: F401

_LOCK = f"book:{JOB}"


def _headers(key: str, **extra: str) -> dict[str, str]:
    return {"X-User-Id": "alex", "X-Client-Id": "desk", "Idempotency-Key": key, **extra}


class _BusyLock:
    """Первый вход держит настоящий замок. Следующий сразу даёт таймаут, ещё один ждёт release."""

    def __init__(self, real) -> None:
        self.real = real
        self.holder = False
        self.timed_out = asyncio.Event()
        self.release = asyncio.Event()

    def __call__(self, name, ttl_ms):
        if name != _LOCK:
            return self.real(name, ttl_ms)
        script = self

        @asynccontextmanager
        async def book():
            if not script.holder:
                script.holder = True
                async with script.real(name, ttl_ms) as fence:
                    yield fence
                return
            if not script.timed_out.is_set():
                script.timed_out.set()
                raise TimeoutError(name)
            await script.release.wait()
            async with script.real(name, ttl_ms) as fence:
                yield fence

        return book()


def _install(local_service, redis_runtime, monkeypatch):
    script = _BusyLock(redis_runtime.lock)
    monkeypatch.setattr(redis_runtime, "lock", script)
    started = asyncio.Event()
    finish = asyncio.Event()
    real = local_service.perform_load
    calls = 0

    async def held(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            started.set()
            await finish.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(local_service, "perform_load", held)
    return script, started, finish


def _always_busy(real):
    class Busy:
        async def __aenter__(self):
            raise TimeoutError("book")

        async def __aexit__(self, *_exc):
            return False

    def lock(name, ttl_ms):
        if name != _LOCK:
            return real(name, ttl_ms)
        return Busy()

    return lock


async def test_second_load_survives_acquire_timeout(
    http, local_service, redis_runtime, monkeypatch
):
    script, started, finish = _install(local_service, redis_runtime, monkeypatch)
    first = asyncio.create_task(
        http.post(f"{BOOK}:load", headers=_headers("holder-sync"))
    )
    try:
        await asyncio.wait_for(started.wait(), 5)
        second = asyncio.create_task(
            http.post(f"{BOOK}:load", headers=_headers("contender-sync"))
        )
        await asyncio.wait_for(script.timed_out.wait(), 5)
        finish.set()
        holder = await first
        script.release.set()
        contender = await second
    finally:
        finish.set()
        script.release.set()
        await local_service.settle()
    assert holder.status_code == 200, holder.text
    assert contender.status_code == 200, contender.text


async def test_second_load_after_sync_budget_finishes_the_operation(
    http,
    local_service,
    redis_runtime,
    monkeypatch,
):
    script, started, finish = _install(local_service, redis_runtime, monkeypatch)
    first = asyncio.create_task(
        http.post(f"{BOOK}:load", headers=_headers("holder-budget"))
    )
    try:
        await asyncio.wait_for(started.wait(), 5)
        second = asyncio.create_task(
            http.post(
                f"{BOOK}:load",
                headers=_headers("contender-budget", **{"X-FAS-Deadline-Ms": "600"}),
            ),
        )
        await asyncio.wait_for(script.timed_out.wait(), 5)
        contender = await second
        assert contender.status_code == 202, contender.text
        assert contender.json()["kind"] == "book.load"
        finish.set()
        await first
        script.release.set()
        done = await operation(http, contender, wait_ms=10000)
    finally:
        finish.set()
        script.release.set()
        await local_service.settle()
    assert done["status"] == "succeeded", done


async def test_ensure_for_read_retries_a_busy_book(
    local_service, redis_runtime, monkeypatch
):
    script, started, finish = _install(local_service, redis_runtime, monkeypatch)
    actor = Actor("alex", "desk")
    wait = local_service.settings.load_sync_sec
    first = asyncio.create_task(local_service.ensure(JOB, actor, wait_sec=wait))
    try:
        await asyncio.wait_for(started.wait(), 5)
        second = asyncio.create_task(
            local_service.ensure_for_read(JOB, actor, wait_sec=wait)
        )
        await asyncio.wait_for(script.timed_out.wait(), 5)
        finish.set()
        await first
        script.release.set()
        ensured = await second
    finally:
        finish.set()
        script.release.set()
        await local_service.settle()
    assert isinstance(ensured, Head)


async def test_timeout_inside_the_held_lock_is_the_work_error(
    local_service, monkeypatch
):
    enters = 0

    @asynccontextmanager
    async def taken(_name, _ttl_ms):
        nonlocal enters
        enters += 1
        yield Fence(token="t", fence=1)

    async def boom(*_args, **_kwargs):
        raise TimeoutError("stage")

    monkeypatch.setattr(local_service.support, "lock", taken)
    monkeypatch.setattr(local_service, "perform_load", boom)
    with pytest.raises(TimeoutError) as caught:
        await local_service._load_under_lock(JOB, Actor(), object())
    assert type(caught.value) is TimeoutError
    assert enters == 1


@pytest.mark.parametrize("entry", ["load", "rederive"])
async def test_acquire_timeout_is_retried(local_service, monkeypatch, entry):
    enters = 0
    real = local_service.support.lock

    class Busy:
        async def __aenter__(self):
            nonlocal enters
            enters += 1
            raise TimeoutError("book")

        async def __aexit__(self, *_exc):
            return False

    def lock(name, ttl_ms):
        if name != _LOCK:
            return real(name, ttl_ms)
        return Busy()

    monkeypatch.setattr(local_service.support, "lock", lock)
    with pytest.raises(_LockTimeout):
        if entry == "load":
            await local_service._load_under_lock(JOB, Actor(), object())
        else:
            await local_service._rederive_under_lock(JOB)
    assert enters > 1


async def test_exhausted_acquire_fails_the_operation_as_book_busy(
    http, local_service, monkeypatch
):
    monkeypatch.setattr(
        local_service.support, "lock", _always_busy(local_service.support.lock)
    )
    accepted = await http.post(
        f"{BOOK}:load",
        headers=_headers("exhausted", Prefer="respond-async"),
    )
    try:
        assert accepted.status_code == 202, accepted.text
        done = await operation(http, accepted, wait_ms=5000)
    finally:
        await local_service.settle()
    assert done["status"] == "failed", done
    assert done["error"]["code"] == "book_busy"
