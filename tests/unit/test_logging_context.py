"""X-Request-Id, traceparent и изоляция contextvars."""

import asyncio
import re

from finance_analysis.adapters.logging.context import (
    bind_contextvars,
    clear_contextvars,
    get_request_id,
    get_traceparent,
    parse_traceparent,
    resolve_request_id,
)


def test_valid_request_id_is_kept():
    assert resolve_request_id("abc.DEF_09-") == "abc.DEF_09-"


def test_missing_or_invalid_request_id_is_replaced():
    generated = resolve_request_id(None)
    assert re.fullmatch(r"[0-9a-f]{32}", generated)
    assert resolve_request_id("bad id") != "bad id"
    assert resolve_request_id("x" * 129) != "x" * 129
    assert resolve_request_id("") != ""


def test_parse_traceparent_keeps_trace_and_span():
    raw = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    parsed = parse_traceparent(raw)
    assert parsed == {
        "traceparent": raw,
        "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
        "span_id": "00f067aa0ba902b7",
    }
    assert parse_traceparent("not-a-trace") is None
    assert parse_traceparent("00-" + "0" * 32 + "-" + "0" * 16 + "-01") is None


async def test_contextvars_are_isolated_across_coroutines():
    clear_contextvars()

    async def hold(request_id: str) -> str | None:
        bind_contextvars(request_id=request_id, traceparent=None)
        await asyncio.sleep(0.01)
        seen = get_request_id()
        clear_contextvars()
        return seen

    first, second = await asyncio.gather(hold("req-a"), hold("req-b"))
    assert {first, second} == {"req-a", "req-b"}
    assert get_request_id() is None
    assert get_traceparent() is None
