"""Circuit breaker сервера модели (§4.13.4)."""

from __future__ import annotations

import logging
import time
from collections import deque

from finance_analysis.adapters.ml.transport.metrics import BREAKER_STATE

LOG = logging.getLogger("fas.ml")


class CircuitBreaker:
    """N ошибок или таймаутов за окно → open на open_sec, затем один пробный вызов (half-open)."""

    def __init__(
        self,
        name: str,
        *,
        failures: int,
        window_sec: float,
        open_sec: float,
        clock=time.monotonic,
    ) -> None:
        self.name = name
        self._limit = max(failures, 1)
        self._window = window_sec
        self._open_sec = open_sec
        self._clock = clock
        self._errors: deque[float] = deque()
        self._open_until: float | None = None
        self._probe: bool | None = None

    def state(self) -> str:
        if self._open_until is None:
            return "closed"
        if self._clock() < self._open_until:
            return "open"
        return "half_open"

    def allow(self) -> tuple[bool, bool]:
        """(можно вызвать, этот вызов владеет half-open пробой)."""
        state = self.state()
        if state == "closed":
            return True, False
        if state == "open" or self._probe:
            return False, False
        self._probe = True
        return True, True

    def success(self) -> None:
        self._errors.clear()
        self._open_until = None
        self._probe = None
        BREAKER_STATE.labels(self.name).set(0)

    def failure(self) -> None:
        now = self._clock()
        if self.state() == "half_open":
            self._trip(now)
            return
        self._errors.append(now)
        while self._errors and now - self._errors[0] > self._window:
            self._errors.popleft()
        if len(self._errors) >= self._limit:
            self._trip(now)

    def still_allowed(self) -> bool:
        """Пока шла бронь, цепь мог открыть соседний запрос."""

        state = self.state()
        return state == "closed" or (state == "half_open" and bool(self._probe))

    def release_probe(self) -> None:
        self._probe = None

    def _trip(self, now: float) -> None:
        self._open_until = now + self._open_sec
        self._probe = None
        self._errors.clear()
        BREAKER_STATE.labels(self.name).set(1)
        LOG.warning(
            "model_circuit_open",
            extra={"adapter": "ml", "model": self.name, "reason": "circuit_open"},
        )
