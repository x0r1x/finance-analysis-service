"""Сборка клиента CLM из настроек. Внутри запроса CLM не повторяется."""

from __future__ import annotations

import ssl

from finance_analysis.adapters.ml.decision.client import HttpClm
from finance_analysis.adapters.ml.transport.budget import RetryBudget
from finance_analysis.adapters.ml.transport.client import open_endpoint
from finance_analysis.settings import Settings


def build_decision(
    settings: Settings, *, budget: RetryBudget, tls_context: ssl.SSLContext | None
) -> HttpClm | None:
    if not (settings.clm_base_url and settings.clm_model):
        return None
    headers = (
        {"Authorization": f"Bearer {settings.clm_api_key}"}
        if settings.clm_api_key
        else None
    )
    endpoint = open_endpoint(
        "clm",
        settings.clm_base_url,
        concurrency=settings.clm_max_concurrency,
        timeout=settings.clm_timeout_sec,
        retries=0,
        failures=settings.cb_failures,
        window_sec=settings.cb_window_sec,
        open_sec=settings.cb_open_sec,
        budget=budget,
        headers=headers,
        tls_context=tls_context,
    )
    return HttpClm(endpoint, settings.clm_model)
