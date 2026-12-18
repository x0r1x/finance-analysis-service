"""Сборка Models: общий TLS и бюджет повторов. Безопасное закрытие клиентов."""

from __future__ import annotations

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


def breaker_states(models: Models) -> dict[str, str]:
    out = {}
    for name in ("embed", "rerank", "clm", "llm"):
        client = getattr(models, name)
        endpoint = getattr(client, "endpoint", None)
        out[name] = "absent" if endpoint is None else endpoint.breaker.state()
    return out


async def close_models(models: Models) -> None:
    for name in ("embed", "rerank", "clm", "llm"):
        endpoint = getattr(getattr(models, name), "endpoint", None)
        if endpoint is not None:
            await endpoint.aclose()
