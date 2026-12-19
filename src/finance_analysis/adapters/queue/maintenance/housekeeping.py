"""GC сборок и очистка следов (§4.13.5)."""

from __future__ import annotations

from datetime import UTC, datetime

from finance_analysis.adapters.queue.runtime import _rt
from finance_analysis.application.gc import gc_incomplete


async def sweep_traces(now: datetime | None = None) -> dict:
    """Снимает следы, у которых вышел retained_until. Планировщик ставит задачу по cron."""

    from finance_analysis.adapters.storage.trace_wiring import open_trace_tail
    from finance_analysis.application.trace_tail import sweep_expired_traces

    rt = _rt()
    moment = now or datetime.now(UTC)
    async with rt.locks.try_lock("trace-sweep", rt.settings.lock_ttl_ms) as fence:
        if fence is None:
            return {"removed": 0, "skipped": "locked"}
        pointer, _retainer = open_trace_tail(rt.settings)
        removed = await sweep_expired_traces(rt.store, pointer, now=moment)
    return {"removed": removed}

async def gc_builds() -> dict:
    rt = _rt()
    async with rt.locks.try_lock("gc", rt.settings.lock_ttl_ms) as fence:
        if fence is None:
            return {"skipped": "locked"}

        async def locked(job: str) -> bool:
            return bool(await rt.redis.exists(f"fas:lock:book:{job}"))

        return await gc_incomplete(
            rt.store,
            max_age_s=rt.settings.gc_age_seconds(),
            is_locked=locked,
        )
