# Book lock timeout Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A second preparation of a busy book waits out `LOAD_SYNC_SEC` or returns `202` with a `book.load` operation that can still finish, and a timeout of work that already holds the lock stays a failure of that work.

**Architecture:** `TimeoutError` raised while entering `fas:lock:book:{job_id}` becomes `_LockTimeout`. The same preparation task retries that entry until `LOAD_SYNC_SEC` plus one lock TTL has been covered. Timeouts inside the acquired lock are not converted. If the budget is spent, the operation fails with `book_busy`, not `code: failed`. `_wait_preparation` catches `_LockTimeout` outside `except TimeoutError` and defers one more `book.load`.

**Tech Stack:** Python 3.12, pytest, existing `FasService` and Redis lock. No new settings and no new dependencies.

**Issue:** https://github.com/x0r1x/finance-analysis-service/issues/201

## Global Constraints

- Spec §4.3 step 2: if another process holds `fas:lock:book:{job_id}`, the request waits up to `LOAD_SYNC_SEC` or responds `202` plus `Operation-Location` of `book.load`.
- Do not change the Redis lock API. Callers outside book preparation still see `TimeoutError` from `lock()`.
- Do not treat a timeout of work inside an already acquired book lock as lock contention.
- Do not add a setting. The retry bound is `max(2, ceil(LOAD_SYNC_SEC / LOCK_TTL_SEC) + 1)` when TTL is positive, otherwise 2.
- shortcut: that bound is `LOAD_SYNC_SEC` plus one TTL; raise it if a holder can outlive it and the operation must still succeed.
- Exhaustion is `BookBusy` (`code: book_busy`), not `{"code":"failed","detail":"<job_id>"}`.
- Import direction stays adapters → application → domain. `BookBusy` already lives in `domain.errors`.
- Tests are written before the production change. Commit subjects are one imperative line.

---

### Task 1: Failing tests for both timings and for a timeout inside the lock

**Files:**
- Create: `tests/contract/test_book_lock_contention.py`
- Test: the same file

**Interfaces:**
- Consumes: `FasService._load_under_lock(job_id, actor, probe)`, `FasService._rederive_under_lock(job_id)`, `FasService.ensure_for_read`, `POST /v1/books/{job_id}:load`, `RedisRuntime.lock`
- Produces: tests that fail on current `main` because one acquire timeout becomes HTTP 500 or a `failed` operation, and because a body `TimeoutError` is wrapped in `_LockTimeout`

- [x] **Step 1: Write the failing tests**

Cover four behaviors:

1. A second `POST :load` whose first acquire raises `TimeoutError` and whose next acquire runs after the holder releases returns 200, not 500.
2. The same second load with `X-FAS-Deadline-Ms: 600` returns 202, and that `book.load` later `succeeded`.
3. `ensure_for_read` (the `POST /analyses` path) returns a head instead of raising `code: failed`.
4. `perform_load` raising `TimeoutError` while the lock is held propagates `TimeoutError` and enters the lock once. Acquire `TimeoutError` on `_load_under_lock` and `_rederive_under_lock` enters more than once and then raises `_LockTimeout`. `Prefer: respond-async` after instant acquire failures finishes the operation with `error.code == "book_busy"`.

The scripted lock fails only `book:{JOB}`. The first enter holds the real lock. The next enter raises `TimeoutError` once and signals an event. The enter after that waits for `release` and then takes the real lock. `perform_load` waits only on its first call.

- [x] **Step 2: Run the tests and confirm they fail**

Run: `uv run pytest tests/contract/test_book_lock_contention.py -v`

Expected: the 200/202/`ensure_for_read` tests fail with HTTP 500 or `code: failed`. The body-timeout test fails because the error is `_LockTimeout`. The retry test fails because the lock is entered once. The async exhaustion test fails because `error.code` is `failed`.

### Task 2: Retry acquire timeouts inside the same preparation

**Files:**
- Modify: `src/finance_analysis/application/service.py` (`_LockTimeout`, `_wait_preparation`, `_load_under_lock`, `_rederive_under_lock`, `_attach`, `_defer_load`, `_finish_preparation`)

**Interfaces:**
- Consumes: `support.lock(name, ttl_ms)` async context manager; `BookBusy`; `_operation_problem`
- Produces: `_book_lock_attempts() -> int`, `_under_book_lock(job_id, work)`, `_book_busy_error() -> dict`. `_LockTimeout` stays a bare `Exception` and is raised only after the acquire budget.

- [x] **Step 1: Implement the minimum**

```python
def _book_busy_error() -> dict:
    return _operation_problem(BookBusy("книга занята"))


class _LockTimeout(Exception):
    """Замок книги не взят за отведённое время. Это не таймаут уже взятого замка."""
```

```python
def _book_lock_attempts(self) -> int:
    # shortcut: LOAD_SYNC_SEC плюс один TTL; поднять, если держатель живёт дольше, а успех всё ещё обязателен
    ttl_sec = self.settings.lock_ttl_ms / 1000
    if ttl_sec <= 0:
        return 2
    return max(2, math.ceil(self.settings.load_sync_sec / ttl_sec) + 1)


async def _under_book_lock(self, job_id: str, work):
    last: BaseException | None = None
    for _ in range(self._book_lock_attempts()):
        held = self.support.lock(f"book:{job_id}", self.settings.lock_ttl_ms)
        try:
            fence = await held.__aenter__()
        except TimeoutError as exc:
            last = exc
            continue
        try:
            return await work(fence)
        finally:
            await held.__aexit__(None, None, None)
    raise _LockTimeout(job_id) from last
```

`_load_under_lock` and `_rederive_under_lock` call `_under_book_lock` and no longer wrap the whole `async with` in `except TimeoutError`. `_defer_load` loads through `_under_book_lock`. `_finish_preparation`, `_attach`, and `_defer_load` catch `_LockTimeout` before `Exception` and store `_book_busy_error()`. `_wait_preparation` catches `_LockTimeout` on its own and returns `_defer_load`. The old `_LockTimeout` branch inside `except TimeoutError` is removed.

- [x] **Step 2: Re-run the new tests**

Run: `uv run pytest tests/contract/test_book_lock_contention.py -v`

Expected: all pass.

- [x] **Step 3: Lint**

Run: `uv run ruff check src tests` and `uv run lint-imports`

Expected: both exit 0.

- [x] **Step 4: Commit**

```bash
git add src/finance_analysis/application/service.py tests/contract/test_book_lock_contention.py
git commit -m "Повторять захват замка книги вместо отказа подготовки."
```
