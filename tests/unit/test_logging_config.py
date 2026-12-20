"""Процессоры JSON-журнала и уровни сторонних логгеров."""

import json
import logging
from io import StringIO

import structlog
from structlog.testing import CapturingLoggerFactory, capture_logs

from finance_analysis.adapters.logging.config import (
    configure_logging,
    shared_processors,
)
from finance_analysis.adapters.logging.context import (
    bind_contextvars,
    clear_contextvars,
)
from finance_analysis.adapters.logging.redaction import redact_processor


def test_capture_logs_runs_redaction_processor():
    processors = [redact_processor]
    with capture_logs(processors=processors) as captured:
        structlog.get_logger("fas.test").info("probe", password="secret", ok=1)
    assert captured[0]["password"] == "[redacted]"
    assert captured[0]["ok"] == 1
    assert captured[0]["event"] == "probe"


def test_capturing_logger_factory_records_event():
    factory = CapturingLoggerFactory()
    structlog.configure(
        processors=[structlog.processors.JSONRenderer()],
        logger_factory=factory,
        cache_logger_on_first_use=False,
    )
    structlog.get_logger("fas.test").info("service_started")
    assert factory.logger.calls[0].method_name == "info"


def test_json_line_has_required_fields(monkeypatch):
    stream = StringIO()
    monkeypatch.setattr("sys.stdout", stream)
    configure_logging(service="fas-api", version="0.23.0", level="INFO", fmt="json")
    clear_contextvars()
    bind_contextvars(request_id="rid-1", trace_id="a" * 32, span_id="b" * 16)
    logging.getLogger("fas.main").info("service_started")
    line = stream.getvalue().strip().splitlines()[-1]
    payload = json.loads(line)
    assert payload["event"] == "service_started"
    assert payload["service"] == "fas-api"
    assert payload["version"] == "0.23.0"
    assert payload["level"] == "info"
    assert payload["logger"] == "fas.main"
    assert payload["request_id"] == "rid-1"
    assert payload["trace_id"] == "a" * 32
    assert "timestamp" in payload
    clear_contextvars()


def test_httpx_logger_is_warning_and_uvicorn_access_is_disabled():
    configure_logging(service="fas-api", version="0.23.0", level="INFO", fmt="json")
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING
    access = logging.getLogger("uvicorn.access")
    assert access.disabled or not access.propagate


def test_shared_processors_include_redaction():
    names = [
        getattr(item, "__name__", type(item).__name__) for item in shared_processors()
    ]
    assert "redact_processor" in names


def test_json_line_includes_formatted_traceback(monkeypatch):
    stream = StringIO()
    monkeypatch.setattr("sys.stdout", stream)
    configure_logging(service="fas-api", version="0.23.0", level="INFO", fmt="json")

    def boom() -> None:
        raise RuntimeError("boom-trace")

    try:
        boom()
    except RuntimeError:
        logging.getLogger("fas.main").exception("task_failed")
    line = stream.getvalue().strip().splitlines()[-1]
    payload = json.loads(line)
    trace = payload.get("exception") or payload.get("exc_info")
    assert isinstance(trace, str)
    assert "Traceback" in trace
    assert "boom" in trace or "RuntimeError" in trace
    assert "(<class" not in line
    assert "exc_info=(" not in line


def test_json_traceback_masks_secrets_and_is_not_truncated(monkeypatch):
    stream = StringIO()
    monkeypatch.setattr("sys.stdout", stream)
    configure_logging(service="fas-api", version="0.23.0", level="INFO", fmt="json")
    padding = "frame " * 120

    def boom() -> None:
        raise RuntimeError(
            "Bearer leak-token-xyz redis://:url-pass@127.0.0.1:6379/1 " + padding
        )

    try:
        boom()
    except RuntimeError:
        logging.getLogger("fas.main").exception("task_failed")
    line = stream.getvalue().strip().splitlines()[-1]
    payload = json.loads(line)
    trace = payload["exception"]
    assert isinstance(trace, str)
    assert "Traceback" in trace
    assert "leak-token-xyz" not in trace
    assert "url-pass" not in trace
    assert "Bearer" in trace
    assert len(trace) > 512
    assert not trace.endswith("…")
