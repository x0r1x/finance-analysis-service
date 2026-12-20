"""Редакция секретов, PII и паролей в строках журнала."""

from __future__ import annotations

import re
from typing import Any

_SECRET_KEYS = frozenset(
    {
        "authorization",
        "x-api-key",
        "x-admin-token",
        "api_key",
        "token",
        "secret",
        "password",
        "cookie",
        "set-cookie",
        "prompt",
        "raw_response",
        "formula",
        "formula_raw",
        "cell",
        "cached_value",
        "content",
        "actor_id",
    }
)
_SECRET_PARTS = (
    "token",
    "secret",
    "password",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "credential",
    "private_key",
    "dsn",
)
_TRACE_KEYS = frozenset({"exception", "exc_info"})
_MAX_LEN = 512
_URL_PASSWORD = re.compile(r"(://[^:/?#]*:)([^@/]+)(@)")
_BEARER = re.compile(r"(?i)\b(bearer\s+)(\S+)")
_REDACTED = "[redacted]"


def _secret_key(key: object) -> bool:
    lowered = str(key).lower().replace("-", "_")
    if lowered.endswith("_tokens"):
        return False
    if lowered in _SECRET_KEYS:
        return True
    return any(part in lowered for part in _SECRET_PARTS)


def _mask_text(value: str) -> str:
    return _BEARER.sub(r"\1***", _URL_PASSWORD.sub(r"\1***\3", value))


def _cap(value: str) -> str:
    if len(value) <= _MAX_LEN:
        return value
    return value[: _MAX_LEN - 1] + "…"


def _clean(value: Any, *, cap: bool = True) -> Any:
    if isinstance(value, str):
        text = _mask_text(value)
        return _cap(text) if cap else text
    if isinstance(value, dict):
        return {
            key: _REDACTED if _secret_key(key) else _clean(item, cap=cap)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_clean(item, cap=cap) for item in value]
    if isinstance(value, tuple):
        return tuple(_clean(item, cap=cap) for item in value)
    if isinstance(value, set):
        return {_clean(item, cap=cap) for item in value}
    if isinstance(value, frozenset):
        return frozenset(_clean(item, cap=cap) for item in value)
    return value


def redact_event(_logger: object, _method: str, event_dict: dict) -> dict:
    cleaned: dict = {}
    for key, value in event_dict.items():
        if _secret_key(key):
            cleaned[key] = _REDACTED
        elif str(key).lower() in _TRACE_KEYS:
            cleaned[key] = _clean(value, cap=False)
        else:
            cleaned[key] = _clean(value)
    return cleaned


def redact_processor(logger: object, method: str, event_dict: dict) -> dict:
    return redact_event(logger, method, event_dict)
