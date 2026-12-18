"""Сборка Models: общий TLS и бюджет повторов. Безопасное закрытие клиентов."""

from __future__ import annotations

from contextlib import AsyncExitStack

from finance_analysis.adapters.ml.decision.config import build_decision
from finance_analysis.adapters.ml.embed.config import build_embed
from finance_analysis.adapters.ml.llm.config import build_llm
from finance_analysis.adapters.ml.reranker.config import build_reranker
from finance_analysis.adapters.ml.transport import RetryBudget, build_tls_context
from finance_analysis.application.ports import Models
from finance_analysis.settings import Settings


def build_models(settings: Settings) -> Models:
    """Повторы — только embed и rerank (идемпотентны); LLM и CLM внутри запроса не повторяются."""

    budget = RetryBudget(settings.retry_budget_per_min)
    tls_context = build_tls_context(settings.tls_cert_path)
    return Models(
        embed=build_embed(settings, budget=budget, tls_context=tls_context),
        rerank=build_reranker(settings, budget=budget, tls_context=tls_context),
        clm=build_decision(settings, budget=budget, tls_context=tls_context),
        llm=build_llm(settings, budget=budget, tls_context=tls_context),
    )


async def close_models(models: Models) -> None:
    async with AsyncExitStack() as stack:
        for name in ("llm", "clm", "rerank", "embed"):
            endpoint = getattr(getattr(models, name), "endpoint", None)
            if endpoint is not None:
                stack.push_async_callback(endpoint.aclose)
