"""HTTP-клиент одного сервера модели: bulkhead, дедлайн, повторы."""

from __future__ import annotations

import asyncio
import logging
import math
import random
import ssl
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from finance_analysis.adapters.logging.context import outbound_headers
from finance_analysis.adapters.ml.transport.breaker import CircuitBreaker
from finance_analysis.adapters.ml.transport.budget import RetryBudget
from finance_analysis.adapters.ml.transport.metrics import MODEL_CALLS, MODEL_SECONDS
from finance_analysis.adapters.ml.transport.url import join_model_url
from finance_analysis.domain.kernel import Deadline, ModelDegraded

LOG = logging.getLogger("fas.ml")


async def _inject_correlation(request: httpx.Request) -> None:
    for key, value in outbound_headers().items():
        request.headers[key] = value


def build_tls_context(cert_path: str | None) -> ssl.SSLContext | None:
    if not cert_path:
        return None
    try:
        return ssl.create_default_context(cafile=cert_path)
    except (OSError, ValueError) as exc:
        raise ValueError(
            "TLS_CERT_PATH: не удалось загрузить PEM-файл доверенных CA для моделей"
        ) from exc


def _retry_after(header: str | None) -> float | None:
    """Секунды Retry-After или HTTP-date. Прошедшая дата — 0, мусор — None."""
    if header is None or not header.strip():
        return None
    text = header.strip()
    try:
        seconds = float(text)
    except ValueError:
        seconds = None
    if seconds is not None:
        if seconds < 0 or not math.isfinite(seconds):
            return None
        return seconds
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    delay = (when - datetime.now(UTC)).total_seconds()
    return 0.0 if delay < 0 else delay


def open_endpoint(
    stage: str,
    url: str,
    *,
    concurrency: int,
    timeout: float,
    retries: int,
    failures: int,
    window_sec: float,
    open_sec: float,
    budget: RetryBudget | None,
    headers: dict | None,
    tls_context: ssl.SSLContext | None,
) -> Endpoint:
    breaker = CircuitBreaker(
        stage, failures=failures, window_sec=window_sec, open_sec=open_sec
    )
    return Endpoint(
        stage,
        url,
        concurrency=concurrency,
        timeout=timeout,
        breaker=breaker,
        retries=retries,
        budget=budget,
        headers=headers,
        tls_context=tls_context,
    )


class Endpoint:
    """Свой httpx.AsyncClient и семафор на сервер: медленный LLM не съедает соединения embed."""

    def __init__(
        self,
        stage: str,
        base_url: str,
        *,
        concurrency: int,
        timeout: float,
        breaker: CircuitBreaker,
        retries: int,
        budget: RetryBudget | None,
        headers: dict | None = None,
        client: httpx.AsyncClient | None = None,
        tls_context: ssl.SSLContext | None = None,
    ) -> None:
        self.stage = stage
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.breaker = breaker
        self._retries = retries
        self._budget = budget
        self._headers = headers or {}
        self._semaphore = asyncio.Semaphore(concurrency)
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            verify=tls_context if tls_context is not None else True,
            follow_redirects=False,
            limits=httpx.Limits(
                max_connections=concurrency + 2,
                max_keepalive_connections=concurrency,
                keepalive_expiry=30.0,
            ),
            timeout=httpx.Timeout(timeout, connect=min(timeout, 2.0)),
            event_hooks={"request": [_inject_correlation]},
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def post(self, path: str, payload: dict, *, deadline: Deadline) -> dict:
        if deadline.budget(self.timeout) is None:
            MODEL_CALLS.labels(self.stage, "deadline").inc()
            raise ModelDegraded(self.stage, "deadline")
        allowed, owns_probe = self.breaker.allow()
        if not allowed:
            MODEL_CALLS.labels(self.stage, "circuit_open").inc()
            LOG.warning(
                "model_circuit_open",
                extra={"adapter": "ml", "model": self.stage, "reason": "circuit_open"},
            )
            raise ModelDegraded(self.stage, "circuit_open")
        try:
            wait = deadline.budget(self.timeout)
            if wait is None:
                MODEL_CALLS.labels(self.stage, "deadline").inc()
                raise ModelDegraded(self.stage, "deadline")
            try:
                await asyncio.wait_for(self._semaphore.acquire(), timeout=wait)
            except TimeoutError:
                MODEL_CALLS.labels(self.stage, "bulkhead").inc()
                LOG.warning(
                    "model_bulkhead",
                    extra={"adapter": "ml", "model": self.stage, "reason": "bulkhead"},
                )
                raise ModelDegraded(self.stage, "bulkhead") from None
            try:
                return await self._attempts(path, payload, deadline)
            finally:
                self._semaphore.release()
        finally:
            if owns_probe:
                self.breaker.release_probe()

    async def post_admitted(
        self, path: str, payload: dict, *, deadline: Deadline, reserve
    ) -> dict:
        """Очередь привязок живёт до дедлайна книги, HTTP-таймаут начинается в _attempts."""

        wait = deadline.budget(deadline.remaining())
        if wait is None:
            MODEL_CALLS.labels(self.stage, "deadline").inc()
            raise ModelDegraded(self.stage, "deadline")
        if self.breaker.state() == "open":
            MODEL_CALLS.labels(self.stage, "circuit_open").inc()
            raise ModelDegraded(self.stage, "circuit_open")
        try:
            await asyncio.wait_for(self._semaphore.acquire(), timeout=wait)
        except TimeoutError:
            MODEL_CALLS.labels(self.stage, "deadline").inc()
            raise ModelDegraded(self.stage, "deadline") from None
        owns_probe = False
        try:
            allowed, owns_probe = self.breaker.allow()
            if not allowed:
                MODEL_CALLS.labels(self.stage, "circuit_open").inc()
                raise ModelDegraded(self.stage, "circuit_open")
            try:
                await reserve()
                if not self.breaker.still_allowed():
                    MODEL_CALLS.labels(self.stage, "circuit_open").inc()
                    raise ModelDegraded(self.stage, "circuit_open")
                return await self._attempts(path, payload, deadline)
            finally:
                if owns_probe:
                    self.breaker.release_probe()
        finally:
            self._semaphore.release()

    async def _attempts(self, path: str, payload: dict, deadline: Deadline) -> dict:
        attempt = 0
        while True:
            budget = deadline.budget(self.timeout)
            if budget is None:
                MODEL_CALLS.labels(self.stage, "deadline").inc()
                raise ModelDegraded(self.stage, "deadline")
            started = time.monotonic()
            reason = None
            response = None
            headers = dict(self._headers)
            for key, value in outbound_headers().items():
                headers.setdefault(key, value)
            try:
                # Таймауты httpx — на фазу (connect/read), а нужен общий предел вызова: wait_for.
                response = await asyncio.wait_for(
                    self._client.post(
                        join_model_url(self.base_url, path),
                        json=payload,
                        headers=headers,
                        timeout=httpx.Timeout(budget, connect=min(budget, 2.0)),
                    ),
                    timeout=budget,
                )
            except (httpx.TimeoutException, TimeoutError):
                reason = "timeout"
            except httpx.HTTPError:
                reason = "error"
            finally:
                MODEL_SECONDS.labels(self.stage).observe(time.monotonic() - started)
            if reason is None:
                assert response is not None
                if response.status_code in {408, 429} or response.status_code >= 500:
                    reason = f"http_{response.status_code}"
                elif response.status_code >= 400:
                    # 4xx по существу: цепь не размыкаем и окно ошибок не сбрасываем.
                    MODEL_CALLS.labels(self.stage, "rejected").inc()
                    raise ModelDegraded(self.stage, f"http_{response.status_code}")
                else:
                    try:
                        body = response.json()
                    except ValueError:
                        self.breaker.success()
                        MODEL_CALLS.labels(self.stage, "schema").inc()
                        raise ModelDegraded(self.stage, "schema") from None
                    self.breaker.success()
                    MODEL_CALLS.labels(self.stage, "ok").inc()
                    return body
            self.breaker.failure()
            MODEL_CALLS.labels(self.stage, reason or "error").inc()
            latency_ms = int((time.monotonic() - started) * 1000)
            if attempt >= self._retries or self.breaker.state() != "closed":
                LOG.error(
                    "model_exhausted",
                    extra={
                        "adapter": "ml",
                        "model": self.stage,
                        "attempt": attempt + 1,
                        "latency_ms": latency_ms,
                        "reason": reason or "error",
                    },
                )
                raise ModelDegraded(self.stage, reason or "error")
            if self._budget is None or not self._budget.take():
                raise ModelDegraded(self.stage, f"{reason}_no_retry_budget")
            header = (
                response.headers.get("Retry-After")
                if response is not None and response.status_code in {408, 429}
                else None
            )
            delay = _retry_after(header)
            extra = {
                "adapter": "ml",
                "model": self.stage,
                "attempt": attempt + 1,
                "latency_ms": latency_ms,
                "reason": reason or "error",
            }
            if delay is not None:
                extra["reason"] = "retry_after"
                LOG.warning("model_retry_after", extra=extra)
            else:
                LOG.warning("model_retry", extra=extra)
            if delay is None:
                delay = random.random() * min(1.0, 0.05 * (2**attempt))
            if deadline.budget(self.timeout) is None or delay > deadline.remaining():
                MODEL_CALLS.labels(self.stage, "deadline").inc()
                raise ModelDegraded(self.stage, "deadline")
            attempt += 1
            await asyncio.sleep(delay)
