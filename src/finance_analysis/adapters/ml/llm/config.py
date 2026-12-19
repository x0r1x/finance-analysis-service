"""Сборка клиента LLM из настроек. Внутри запроса LLM не повторяется."""

from __future__ import annotations

import ssl

from finance_analysis.adapters.ml.llm.client import HttpLlm
from finance_analysis.adapters.ml.transport.budget import RetryBudget
from finance_analysis.adapters.ml.transport.client import open_endpoint
from finance_analysis.settings import Settings


def build_llm(
    settings: Settings, *, budget: RetryBudget, tls_context: ssl.SSLContext | None
) -> HttpLlm | None:
    if not (settings.llm_base_url and settings.llm_model):
        return None
    headers = (
        {"Authorization": f"Bearer {settings.llm_api_key}"}
        if settings.llm_api_key
        else None
    )
    endpoint = open_endpoint(
        "llm",
        settings.llm_base_url,
        concurrency=settings.llm_max_concurrency,
        timeout=settings.llm_timeout_sec,
        retries=0,
        failures=settings.cb_failures,
        window_sec=settings.cb_window_sec,
        open_sec=settings.cb_open_sec,
        budget=budget,
        headers=headers,
        tls_context=tls_context,
    )
    return HttpLlm(endpoint, settings.llm_model)
