"""HTTP-клиент одного сервера модели: bulkhead, дедлайн, повторы."""

from __future__ import annotations

import asyncio
import random
import ssl
import time

import httpx

from finance_analysis.adapters.ml.transport.breaker import CircuitBreaker
from finance_analysis.adapters.ml.transport.budget import RetryBudget
from finance_analysis.adapters.ml.transport.metrics import MODEL_CALLS, MODEL_SECONDS
from finance_analysis.adapters.ml.transport.url import join_model_url
from finance_analysis.domain.kernel import Deadline, ModelDegraded


def build_tls_context(cert_path: str | None) -> ssl.SSLContext | None:
    if not cert_path:
        return None
    try:
        return ssl.create_default_context(cafile=cert_path)
    except (OSError, ValueError) as exc:
        raise ValueError("TLS_CERT_PATH: не удалось загрузить PEM-файл доверенных CA для моделей") from exc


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
    breaker = CircuitBreaker(stage, failures=failures, window_sec=window_sec, open_sec=open_sec)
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
        self._client = client or httpx.AsyncClient(
            verify=tls_context if tls_context is not None else True,
            limits=httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency),
            timeout=httpx.Timeout(timeout, connect=min(timeout, 2.0)),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def post(self, path: str, payload: dict, *, deadline: Deadline) -> dict:
        if deadline.budget(self.timeout) is None:
            MODEL_CALLS.labels(self.stage, "deadline").inc()
            raise ModelDegraded(self.stage, "deadline")
        if not self.breaker.allow():
            MODEL_CALLS.labels(self.stage, "circuit_open").inc()
            raise ModelDegraded(self.stage, "circuit_open")
        try:
            wait = deadline.budget(self.timeout)
            if wait is None:
                raise ModelDegraded(self.stage, "deadline")
            try:
                await asyncio.wait_for(self._semaphore.acquire(), timeout=wait)
            except TimeoutError:
                MODEL_CALLS.labels(self.stage, "bulkhead").inc()
                raise ModelDegraded(self.stage, "bulkhead") from None
            try:
                return await self._attempts(path, payload, deadline)
            finally:
                self._semaphore.release()
        finally:
            self.breaker.release_probe()

    async def _attempts(self, path: str, payload: dict, deadline: Deadline) -> dict:
        attempt = 0
        while True:
            budget = deadline.budget(self.timeout)
            if budget is None:
                MODEL_CALLS.labels(self.stage, "deadline").inc()
                raise ModelDegraded(self.stage, "deadline")
            started = time.monotonic()
            reason = None
            try:
                # Таймауты httpx — на фазу (connect/read), а нужен общий предел вызова: wait_for.
                response = await asyncio.wait_for(
                    self._client.post(
                        join_model_url(self.base_url, path), json=payload, headers=self._headers, timeout=budget
                    ),
                    timeout=budget,
                )
            except (httpx.TimeoutException, TimeoutError):
                reason = "timeout"
            except httpx.HTTPError:
                reason = "error"
            else:
                MODEL_SECONDS.labels(self.stage).observe(time.monotonic() - started)
                if response.status_code >= 500:
                    reason = f"http_{response.status_code}"
                elif response.status_code >= 400:
                    # Ответ сервера по существу: цепь не размыкаем, стадию пропускаем.
                    self.breaker.success()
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
            MODEL_CALLS.labels(self.stage, reason).inc()
            if attempt >= self._retries or self.breaker.state() != "closed":
                raise ModelDegraded(self.stage, reason)
            if self._budget is None or not self._budget.take():
                raise ModelDegraded(self.stage, f"{reason}_no_retry_budget")
            attempt += 1
            delay = random.random() * min(1.0, 0.05 * (2**attempt))
            if deadline.budget(self.timeout) is None or deadline.remaining() <= delay:
                raise ModelDegraded(self.stage, "deadline")
            await asyncio.sleep(delay)
