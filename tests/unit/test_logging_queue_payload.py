"""create_op кладёт request_id и traceparent из contextvars."""

from finance_analysis.adapters.logging.context import (
    bind_contextvars,
    clear_contextvars,
)
from finance_analysis.application.operations import create_op
from finance_analysis.domain.book import Actor


class _Store:
    def __init__(self) -> None:
        self.saved: dict[str, bytes] = {}

    async def put_if_absent(self, key: str, data: bytes) -> None:
        self.saved[key] = data


async def test_create_op_stores_correlation_fields():
    store = _Store()
    clear_contextvars()
    bind_contextvars(
        request_id="rid-op",
        traceparent="00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
    )
    try:
        body = await create_op(store, "analysis", "job-1", Actor(), {"type": "full"})
    finally:
        clear_contextvars()
    assert body["request_id"] == "rid-op"
    assert body["traceparent"].startswith("00-")
