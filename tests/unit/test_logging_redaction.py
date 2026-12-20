"""Редакция секретов, PII и паролей в URL."""

from finance_analysis.adapters.logging.redaction import redact_event


def test_redacts_secret_keys_case_insensitively():
    event = redact_event(
        None,
        "info",
        {
            "event": "probe",
            "Authorization": "Bearer secret-token",
            "X-API-Key": "k",
            "password": "p",
            "prompt": "full prompt text",
            "raw_response": {"choices": []},
            "formula": "A1+B1",
            "cell": "12.5",
            "cached_value": "9",
            "content": "row text",
            "actor_id": "user-1",
            "safe": "ok",
        },
    )
    for key in (
        "Authorization",
        "X-API-Key",
        "password",
        "prompt",
        "raw_response",
        "formula",
        "cell",
        "cached_value",
        "content",
        "actor_id",
    ):
        assert event[key] == "[redacted]"
    assert event["safe"] == "ok"


def test_masks_password_in_url_and_caps_long_strings():
    event = redact_event(
        None,
        "info",
        {
            "event": "probe",
            "redis": "redis://:hunter2@127.0.0.1:6379/1",
            "note": "x" * 600,
        },
    )
    assert "hunter2" not in event["redis"]
    assert "://:" in event["redis"] or "***" in event["redis"]
    assert event["note"].endswith("…")
    assert len(event["note"]) < 600


def test_redacts_secret_key_substrings_without_touching_safe_fields():
    event = redact_event(
        None,
        "info",
        {
            "event": "probe",
            "db_password": "db-secret",
            "api_token": "tok-1",
            "access_token": "tok-2",
            "client_secret": "sec",
            "private_key": "pk",
            "dsn": "postgres://u:p@h/db",
            "credential": "c",
            "status": "ok",
            "service": "fas-api",
            "route": "/v1/books",
        },
    )
    for key in (
        "db_password",
        "api_token",
        "access_token",
        "client_secret",
        "private_key",
        "dsn",
        "credential",
    ):
        assert event[key] == "[redacted]"
    assert event["status"] == "ok"
    assert event["service"] == "fas-api"
    assert event["route"] == "/v1/books"


def test_masks_bearer_token_in_event_and_string_fields():
    event = redact_event(
        None,
        "info",
        {
            "event": "called with Bearer abc.def.ghi",
            "header": "Authorization: Bearer super-secret-token",
        },
    )
    assert "abc.def.ghi" not in event["event"]
    assert "super-secret-token" not in event["header"]
    assert "Bearer" in event["event"]
    assert "Bearer" in event["header"]


def test_redacts_secrets_inside_set_and_frozenset():
    event = redact_event(
        None,
        "info",
        {
            "event": "probe",
            "tags": {"Bearer set-token", "plain"},
            "frozen": frozenset({"redis://:frozen-pass@127.0.0.1:6379/1"}),
        },
    )
    tags = " ".join(str(item) for item in event["tags"])
    frozen = " ".join(str(item) for item in event["frozen"])
    assert "set-token" not in tags
    assert "plain" in tags
    assert "frozen-pass" not in frozen


def test_exception_fields_are_not_capped():
    trace = "Traceback (most recent call last):\n" + ("  File probe.py\n" * 80)
    trace += "RuntimeError: boom-trace\n"
    event = redact_event(
        None,
        "error",
        {"event": "task_failed", "exception": trace, "exc_info": trace},
    )
    assert event["exception"] == trace
    assert event["exc_info"] == trace
    assert len(event["exception"]) > 512


def test_keeps_numeric_token_counters_and_redacts_secret_tokens():
    event = redact_event(
        None,
        "info",
        {
            "event": "probe",
            "max_tokens": 256,
            "prompt_tokens": 10,
            "completion_tokens": 20,
            "total_tokens": 30,
            "token": "secret-token",
            "api_token": "api-secret",
            "access_token": "access-secret",
            "refresh_token": "refresh-secret",
        },
    )
    assert event["max_tokens"] == 256
    assert event["prompt_tokens"] == 10
    assert event["completion_tokens"] == 20
    assert event["total_tokens"] == 30
    assert event["token"] == "[redacted]"
    assert event["api_token"] == "[redacted]"
    assert event["access_token"] == "[redacted]"
    assert event["refresh_token"] == "[redacted]"
