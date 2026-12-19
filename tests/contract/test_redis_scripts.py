"""Lua живёт в файлах и переживает SCRIPT FLUSH."""

from pathlib import Path

from finance_analysis.adapters.queue.broker.fairness import admit
from finance_analysis.domain.book import Actor

_ADAPTERS = (
    Path(__file__).resolve().parents[2] / "src" / "finance_analysis" / "adapters"
)


def test_python_adapters_have_no_inline_lua():
    offenders = [
        str(path)
        for path in _ADAPTERS.rglob("*.py")
        if "redis.call" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


async def test_scripts_reload_after_script_flush(redis_runtime):
    async with redis_runtime.lock("script-flush", 5_000):
        await redis_runtime.redis.script_flush()
    assert not await redis_runtime.held("script-flush")

    await redis_runtime.redis.script_flush()
    await redis_runtime.rate_limit(Actor(user_id="alex", client_id="desk"))
    admitted = await admit(redis_runtime.redis, "fas:interactive", "alex", 2, "01FLUSH")
    assert admitted == 1
