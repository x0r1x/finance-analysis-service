"""GC сборок и очистка следов (§4.13.5)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from finance_analysis.adapters.queue.runtime import rt as _rt
from finance_analysis.application.gc import gc_incomplete

LOG = logging.getLogger("fas.queue")


async def sweep_traces(now: datetime | None = None) -> dict:
    """Снимает следы, у которых вышел retained_until. Планировщик ставит задачу по cron."""

    from finance_analysis.adapters.storage import open_trace_tail
    from finance_analysis.application.trace_tail import sweep_expired_traces

    rt = _rt()
    moment = now or datetime.now(UTC)
    async with rt.locks.try_lock("trace-sweep", rt.settings.lock_ttl_ms) as fence:
        if fence is None:
            LOG.info(
                "sweep_traces_summary",
                extra={"removed": 0, "skipped_locked": 1},
            )
            return {"removed": 0, "skipped": "locked"}
        pointer, _retainer = open_trace_tail(rt.settings)
        removed = await sweep_expired_traces(rt.store, pointer, now=moment)
    LOG.info("sweep_traces_summary", extra={"removed": removed, "skipped_locked": 0})
    return {"removed": removed}


async def gc_builds() -> dict:
    rt = _rt()
    async with rt.locks.try_lock("gc", rt.settings.lock_ttl_ms) as fence:
        if fence is None:
            LOG.info("gc_builds_summary", extra={"skipped_locked": 1})
            return {"skipped": "locked"}

        async def locked(job: str) -> bool:
            return bool(await rt.redis.exists(f"fas:lock:book:{job}"))

        result = await gc_incomplete(
            rt.store,
            max_age_s=rt.settings.gc_age_seconds(),
            is_locked=locked,
        )
        LOG.info(
            "gc_builds_summary",
            extra={
                "skipped_locked": 0,
                **{
                    key: result[key]
                    for key in result
                    if key in {"removed", "closed", "skipped"}
                },
            },
        )
        return result
