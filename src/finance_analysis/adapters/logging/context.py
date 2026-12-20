"""Корреляция запроса: X-Request-Id и W3C traceparent."""

from __future__ import annotations

import re
import uuid

import structlog

_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_TRACEPARENT = re.compile(
    r"^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$", re.IGNORECASE
)
_ZERO_TRACE = "0" * 32
_ZERO_SPAN = "0" * 16


def resolve_request_id(raw: str | None) -> str:
    if raw and _REQUEST_ID.fullmatch(raw):
        return raw
    return uuid.uuid4().hex


def parse_traceparent(raw: str | None) -> dict[str, str] | None:
    if not raw:
        return None
    text = raw.strip()
    match = _TRACEPARENT.fullmatch(text)
    if match is None:
        return None
    trace_id, span_id = match.group(1).lower(), match.group(2).lower()
    if trace_id == _ZERO_TRACE or span_id == _ZERO_SPAN:
        return None
    return {
        "traceparent": f"00-{trace_id}-{span_id}-{text.rsplit('-', 1)[-1].lower()}",
        "trace_id": trace_id,
        "span_id": span_id,
    }


def new_traceparent() -> dict[str, str]:
    trace_id = uuid.uuid4().hex
    span_id = uuid.uuid4().hex[:16]
    return {
        "traceparent": f"00-{trace_id}-{span_id}-01",
        "trace_id": trace_id,
        "span_id": span_id,
    }


def clear_contextvars() -> None:
    structlog.contextvars.clear_contextvars()


def bind_contextvars(**fields: object) -> None:
    clean = {key: value for key, value in fields.items() if value is not None}
    if clean:
        structlog.contextvars.bind_contextvars(**clean)


def get_context() -> dict:
    return dict(structlog.contextvars.get_contextvars())


def get_request_id() -> str | None:
    value = get_context().get("request_id")
    return str(value) if value else None


def get_traceparent() -> str | None:
    value = get_context().get("traceparent")
    return str(value) if value else None


def outbound_headers() -> dict[str, str]:
    headers: dict[str, str] = {}
    request_id = get_request_id()
    if request_id:
        headers["X-Request-Id"] = request_id
    traceparent = get_traceparent()
    if traceparent:
        headers["traceparent"] = traceparent
    return headers


def bind_incoming(request_id: str, traceparent: str | None) -> None:
    parsed = parse_traceparent(traceparent) or new_traceparent()
    bind_contextvars(request_id=request_id, **parsed)


def bind_payload(payload: dict) -> None:
    parsed = parse_traceparent(payload.get("traceparent")) or {}
    bind_contextvars(
        request_id=payload.get("request_id"),
        op_id=payload.get("op_id"),
        job_id=payload.get("job_id"),
        queue=payload.get("queue"),
        stage=payload.get("stage"),
        **parsed,
    )
