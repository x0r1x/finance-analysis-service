"""Настройки журнала."""

from finance_analysis.settings import Settings


def test_log_settings_defaults():
    settings = Settings(_env_file=None)
    assert settings.log_level == "INFO"
    assert settings.log_format == "json"
    assert settings.log_health_access is False
