"""Сборка клиента эмбеддингов из настроек."""

from __future__ import annotations

import ssl

from finance_analysis.adapters.ml.embed.client import HttpEmbed
from finance_analysis.adapters.ml.transport.budget import RetryBudget
from finance_analysis.adapters.ml.transport.client import open_endpoint
from finance_analysis.settings import Settings


def build_embed(
    settings: Settings, *, budget: RetryBudget, tls_context: ssl.SSLContext | None
) -> HttpEmbed | None:
    if not (settings.embed_base_url and settings.embed_model):
        return None
    headers = None
    if settings.embed_api_key:
        if settings.embed_auth_mode == "bearer":
            headers = {"Authorization": f"Bearer {settings.embed_api_key}"}
        else:
            headers = {"X-API-Key": settings.embed_api_key}
    endpoint = open_endpoint(
        "embed",
        settings.embed_base_url,
        concurrency=settings.embed_max_concurrency,
        timeout=settings.embed_timeout_sec,
        retries=settings.retry_max,
        failures=settings.cb_failures,
        window_sec=settings.cb_window_sec,
        open_sec=settings.cb_open_sec,
        budget=budget,
        headers=headers,
        tls_context=tls_context,
    )
    return HttpEmbed(endpoint, settings.embed_model)
