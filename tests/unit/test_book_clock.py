"""Часы снимка: aware UTC. Вызов нужен, пока функция не удалена."""

from datetime import UTC, timedelta

from finance_analysis.domain.book import utc_now


def test_utc_now_is_aware_utc():
    moment = utc_now()
    assert moment.tzinfo is UTC
    assert moment.utcoffset() == timedelta(0)
