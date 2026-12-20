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
_MAX_LEN = 512
_URL_PASSWORD = re.compile(r"(://[^:/?#]*:)([^@/]+)(@)")
_REDACTED = "[redacted]"


def _mask_url(value: str) -> str:
    return _URL_PASSWORD.sub(r"\1***\3", value)


def _cap(value: str) -> str:
    if len(value) <= _MAX_LEN:
        return value
    return value[: _MAX_LEN - 1] + "…"


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return _cap(_mask_url(value))
    if isinstance(value, dict):
        return {
            key: _REDACTED if str(key).lower() in _SECRET_KEYS else _clean(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_clean(item) for item in value)
    return value


def redact_event(_logger: object, _method: str, event_dict: dict) -> dict:
    cleaned: dict = {}
    for key, value in event_dict.items():
        if str(key).lower() in _SECRET_KEYS:
            cleaned[key] = _REDACTED
        else:
            cleaned[key] = _clean(value)
    return cleaned


def redact_processor(logger: object, method: str, event_dict: dict) -> dict:
    return redact_event(logger, method, event_dict)
