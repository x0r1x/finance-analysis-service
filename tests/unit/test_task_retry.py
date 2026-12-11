"""Полный jitter повтора задачи."""

from finance_analysis.adapters.queue.retry import full_jitter


def test_retry_delay_is_full_jitter():
    delays = [full_jitter(5, 300, 1) for _ in range(40)]
    assert min(delays) >= 0
    assert max(delays) <= 5
    assert len({round(item, 5) for item in delays}) > 1
    later = [full_jitter(5, 12, 4) for _ in range(20)]
    assert max(later) <= 12
