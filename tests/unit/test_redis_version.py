"""Нижняя версия Redis, которую принимает рантайм."""

from finance_analysis.adapters.redis.runtime import version_at_least


def test_redis_version_floor():
    assert version_at_least("8.6.5")
    assert version_at_least("8.6.7")
    assert version_at_least("8.10.0")
    assert not version_at_least("8.6.4")
    assert not version_at_least("7.0.15")
    assert not version_at_least(None)
