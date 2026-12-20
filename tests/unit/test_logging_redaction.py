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
