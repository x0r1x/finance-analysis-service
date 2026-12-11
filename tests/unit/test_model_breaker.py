"""Состояния предохранителя не ходят в сеть."""

from datetime import UTC, datetime, timedelta

from finance_analysis.adapters.builder.http import HttpBuilder
from finance_analysis.settings import Settings


async def test_breaker_states_do_not_call_network():
    builder = HttpBuilder(Settings(BUILDER_BASE_URL="http://builder"))
    assert await builder.breaker_state() == "closed"
    builder._open_until = datetime.now(UTC) + timedelta(seconds=30)
    assert await builder.breaker_state() == "open"
    builder._open_until = datetime.now(UTC) - timedelta(seconds=1)
    assert await builder.breaker_state() == "half_open"
    builder._ok()
    assert await builder.breaker_state() == "closed"
