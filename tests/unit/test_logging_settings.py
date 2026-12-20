"""Настройки журнала."""

import pytest
from pydantic import ValidationError

from finance_analysis.settings import Settings


def test_log_settings_defaults():
    settings = Settings(_env_file=None)
    assert settings.log_level == "INFO"
    assert settings.log_format == "json"
    assert settings.log_health_access is False


def test_log_level_normalizes_case():
    settings = Settings(_env_file=None, LOG_LEVEL="warning")
    assert settings.log_level == "WARNING"


@pytest.mark.parametrize("value", ["FOO", "BASIC_FORMAT"])
def test_invalid_log_level_is_rejected(value):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, LOG_LEVEL=value)
