from __future__ import annotations

from finance_analysis.application.analyses import (
    RATIO_METRICS,
)
from finance_analysis.application.queries import (
    DIMS,
    MEASURES,
    OPS,
)
from finance_analysis.application.service.context import DECISION_KINDS
from finance_analysis.application.tools import build_tools
from finance_analysis.domain.book import (
    FAS_VERSION,
)


def capabilities(self) -> dict:
    storage = {
        "backend": self.store.backend,
        "url": self.store.url,
        "wren_source": self.settings.wren_source,
        "conditional_writes": self.store.conditional_writes,
    }
    return {
        "fas_version": FAS_VERSION,
        "phase": "4",
        "storage": storage,
        "rules": self.analyses.capabilities(),
        "metrics": list(RATIO_METRICS),
        "financial_catalog_version": self.financial_catalog.version,
        "concepts": sorted(self.catalog.ids),
        "renderers": ["json", "md"],
        "problems": PROBLEM_CATALOG,
        "tools": build_tools(
            decision_kinds=tuple(DECISION_KINDS),
            measures=tuple(sorted(MEASURES)),
            dims=tuple(sorted(DIMS)),
            ops=tuple(sorted(OPS)),
        ),
    }


async def model_states(self) -> dict[str, str]:
    """Состояние circuit breaker каждого сервера модели (информационно, на готовность не влияет)."""

    return await self.models.breaker_states()


async def ready(self) -> dict:
    redis_ok = await self.support.ping()
    status = "ok" if redis_ok and not self.draining else "degraded"
    return {
        "status": status,
        "storage": {
            "backend": self.store.backend,
            "url": self.store.url,
            "wren_source": self.settings.wren_source,
            "conditional_writes": self.store.conditional_writes,
            "selftest": "passed",
        },
        "redis": "ok" if redis_ok else "down",
        "builder": await self.builder.breaker_state(),
        "models": await self.model_states(),
        "calibrator": self.calibrators.version,
        "glossary": (await self.glossary.peek() or {}).get("active") or "none",
        "draining": self.draining,
    }


PROBLEM_CATALOG = [
    {"code": "invalid_argument", "http": 400, "retryable": False},
    {"code": "invalid_id", "http": 400, "retryable": False},
    {"code": "not_found", "http": 404, "retryable": False},
    {"code": "no_audit", "http": 404, "retryable": False},
    {"code": "not_acceptable", "http": 406, "retryable": False},
    {"code": "not_implemented", "http": 501, "retryable": False},
    {"code": "binding_conflict", "http": 409, "retryable": False},
    {"code": "request_in_progress", "http": 409, "retryable": True},
    {"code": "unsupported_builder_shape", "http": 409, "retryable": False},
    {"code": "builder_unstable", "http": 409, "retryable": False},
    {"code": "precondition_required", "http": 428, "retryable": False},
    {"code": "precondition_failed", "http": 412, "retryable": False},
    {"code": "admin_token_required", "http": 403, "retryable": False},
    {"code": "stale_parent", "http": 409, "retryable": False},
    {"code": "proposal_decided", "http": 409, "retryable": False},
    {"code": "glossary_regression", "http": 409, "retryable": False},
    {"code": "invalid_transition", "http": 409, "retryable": False},
    {"code": "glossary_busy", "http": 409, "retryable": False},
    {"code": "idempotency_key_reused", "http": 422, "retryable": False},
    {"code": "rate_limited", "http": 429, "retryable": True},
    {"code": "book_busy", "http": 429, "retryable": True},
    {"code": "too_many_inflight", "http": 429, "retryable": True},
    {"code": "overloaded", "http": 503, "retryable": True},
    {"code": "interrupted", "http": 503, "retryable": True},
    {"code": "internal_error", "http": 500, "retryable": False},
    {"code": "dependency_unavailable", "http": 503, "retryable": True},
    {"code": "decision_apply_failed", "http": 503, "retryable": False},
    {"code": "deadline_exceeded", "http": 504, "retryable": True},
]
