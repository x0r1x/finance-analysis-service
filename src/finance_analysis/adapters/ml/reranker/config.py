"""Сборка клиента rerank из настроек."""

from __future__ import annotations

import ssl

from finance_analysis.adapters.ml.reranker.client import HttpRerank
from finance_analysis.adapters.ml.transport.budget import RetryBudget
from finance_analysis.adapters.ml.transport.client import open_endpoint
from finance_analysis.settings import Settings


def build_reranker(
    settings: Settings, *, budget: RetryBudget, tls_context: ssl.SSLContext | None
) -> HttpRerank | None:
    if not (settings.rerank_base_url and settings.rerank_model):
        return None
    headers = (
        {"X-API-Key": settings.rerank_api_key} if settings.rerank_api_key else None
    )
    endpoint = open_endpoint(
        "rerank",
        settings.rerank_base_url,
        concurrency=settings.rerank_max_concurrency,
        timeout=settings.rerank_timeout_sec,
        retries=settings.retry_max,
        failures=settings.cb_failures,
        window_sec=settings.cb_window_sec,
        open_sec=settings.cb_open_sec,
        budget=budget,
        headers=headers,
        tls_context=tls_context,
    )
    return HttpRerank(endpoint, settings.rerank_model, settings.rerank_dialect)
