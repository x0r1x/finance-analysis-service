"""Прогон audit, ratios, impact и full."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from finance_analysis.application.analyses.evidence import RATIO_EXTRAS
from finance_analysis.application.analyses.target import (
    Target,
    now,
    prepare_analysis_body,
)
from finance_analysis.application.rule_engine import execute_rules, select_rules
from finance_analysis.domain.book import Head
from finance_analysis.domain.calculation import origin_view, plans_for, run_calculation
from finance_analysis.domain.kernel import FasError
from finance_analysis.domain.model_types import applicability, confirmed_variants

if TYPE_CHECKING:
    from finance_analysis.application.analyses._contracts import ExecutionContract

ANALYSIS_TYPES = ("audit", "ratios", "impact", "full")

COUNTER_RULES_INPUT = "counters"


def error_from_operation(error: dict) -> FasError:
    """Поднимает ту же ошибку, что воркер записал в операцию."""

    detail = str(error.get("detail") or error.get("title") or "операция не выполнена")
    exc = FasError(detail)
    exc.code = str(error.get("code") or "failed")
    exc.status = int(error.get("status") or 500)
    exc.title = str(error.get("title") or "Ошибка операции")
    exc.retryable = bool(error.get("retryable"))
    skip = {"type", "title", "status", "detail", "code", "retryable"}
    exc.extra = {key: value for key, value in error.items() if key not in skip}
    return exc


def ratio_stored(
    job_id: str, target: Target, analysis_id: str, head: Head, rows: list[dict]
) -> list[dict]:
    stored = []
    for row in rows:
        value = row.get("value")
        stored.append(
            {
                "analysis_id": analysis_id,
                "model_id": job_id,
                "build_key": target.build,
                "state_seq": head.state_seq,
                "glossary_version": head.versions.get("glossary"),
                "metric": row["metric"],
                "axis_id": row["axis_id"],
                "period_id": row["period_id"],
                "period_key_base": row.get("period_key_base"),
                "period_marker": row.get("period_marker"),
                "value": value,
                "value_f": None if value is None else float(value),
                "status": row["status"],
                "reason": row.get("reason"),
                "variant": row.get("variant"),
                "inputs_json": json.dumps(
                    {
                        "metric": row["metric"],
                        **{
                            name: row[name]
                            for name in RATIO_EXTRAS
                            if row.get(name) is not None
                        },
                    },
                    sort_keys=True,
                ),
            }
        )
    return stored


if TYPE_CHECKING:
    _ExecutionBase = ExecutionContract
else:
    _ExecutionBase = object


class ExecutionMixin(_ExecutionBase):
    """Прогон audit, ratios, impact и full."""


__all__ = [
    "ANALYSIS_TYPES",
    "COUNTER_RULES_INPUT",
    "ExecutionMixin",
    "applicability",
    "confirmed_variants",
    "error_from_operation",
    "execute_rules",
    "now",
    "origin_view",
    "plans_for",
    "prepare_analysis_body",
    "ratio_stored",
    "run_calculation",
    "select_rules",
]
