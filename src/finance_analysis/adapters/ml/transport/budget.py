"""Бюджет повторов на процесс (§4.13.4)."""

from __future__ import annotations

import time

from finance_analysis.adapters.ml.transport.metrics import RETRY_TOKENS


class RetryBudget:
    """Token bucket на процесс: RETRY_BUDGET_PER_MIN повторов в минуту на все серверы."""

    def __init__(self, per_minute: int, *, clock=time.monotonic) -> None:
        self._capacity = float(max(per_minute, 0))
        self._tokens = self._capacity
        self._rate = self._capacity / 60.0
        self._clock = clock
        self._at = clock()

    def take(self) -> bool:
        now = self._clock()
        self._tokens = min(self._capacity, self._tokens + (now - self._at) * self._rate)
        self._at = now
        if self._tokens < 1:
            RETRY_TOKENS.set(self._tokens)
            return False
        self._tokens -= 1
        RETRY_TOKENS.set(self._tokens)
        return True
