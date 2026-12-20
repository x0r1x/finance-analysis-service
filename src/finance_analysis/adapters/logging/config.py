"""Настройка JSON- или консольного журнала процесса."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from typing import Any

import structlog

from finance_analysis.adapters.logging.redaction import redact_processor
from finance_analysis.domain.book import FAS_VERSION

_LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}


def _service_version(service: str, version: str) -> Callable:
    def add_service(
        _logger: object, _method: str, event_dict: dict[str, Any]
    ) -> dict[str, Any]:
        event_dict.setdefault("service", service)
        event_dict.setdefault("version", version)
        return event_dict

    add_service.__name__ = "add_service"
    return add_service


def shared_processors(
    service: str = "fas-api", version: str = FAS_VERSION
) -> list[Callable]:
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.ExtraAdder(),
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _service_version(service, version),
        structlog.processors.format_exc_info,
        redact_processor,
    ]


def _numeric_level(level: str) -> int:
    name = str(level).strip().upper()
    try:
        return _LEVELS[name]
    except KeyError as exc:
        raise ValueError(f"LOG_LEVEL {level!r} is not supported") from exc


def configure_logging(
    *,
    service: str,
    version: str,
    level: str = "INFO",
    fmt: str = "json",
) -> None:
    numeric = _numeric_level(level)
    processors = shared_processors(service, version)
    renderer: Any
    if fmt == "console":
        renderer = structlog.dev.ConsoleRenderer()
    else:
        renderer = structlog.processors.JSONRenderer()
    formatter = structlog.stdlib.ProcessorFormatter(
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ],
        foreign_pre_chain=processors,
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    handler._fas_logging = True  # type: ignore[attr-defined]
    root = logging.getLogger()
    root.handlers = [
        item for item in root.handlers if not getattr(item, "_fas_logging", False)
    ]
    root.addHandler(handler)
    root.setLevel(numeric)

    structlog.configure(
        processors=[
            *processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )

    for name in (
        "fas",
        "finance_analysis",
        "uvicorn",
        "uvicorn.error",
        "taskiq",
    ):
        logger = logging.getLogger(name)
        logger.setLevel(numeric)
        logger.propagate = True
        logger.handlers.clear()

    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)

    access = logging.getLogger("uvicorn.access")
    access.handlers.clear()
    access.propagate = False
    access.disabled = True
