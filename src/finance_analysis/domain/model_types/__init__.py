"""Слой model_types. Типы модели, измерения и связи."""

from __future__ import annotations

import importlib
from typing import Any

__all__ = (
    "ACTIVE_RELATION_TYPES",
    "ADD_BACK",
    "BASE",
    "COMPARE_WITH",
    "EMPTY",
    "INCOMPATIBLE",
    "ONE_OF",
    "RATE",
    "RELATION_TYPES",
    "RESERVED_RELATION_TYPES",
    "RESULT",
    "TERMINAL",
    "UNKNOWN",
    "UNNAMED",
    "UNREAD_ONE_OF",
    "Composed",
    "DimensionCatalog",
    "DimensionRefusal",
    "Effective",
    "Expectation",
    "Inference",
    "MetricExpression",
    "MetricInputs",
    "ModelTypeCatalog",
    "RelationType",
    "RowFallback",
    "Scored",
    "Side",
    "Signal",
    "TypeSpec",
    "UnitSpec",
    "applicability",
    "applicable_metrics",
    "asks_for",
    "assignment_error",
    "build_report",
    "coarse_kind",
    "coarse_unit",
    "compile_dimension",
    "concept_metrics",
    "confirmed_variants",
    "constraint_errors",
    "contradicts_signals",
    "decision_labels",
    "decision_ranking",
    "default_aggregation",
    "effective",
    "infer",
    "open_concepts",
    "parse_catalog",
    "permits",
    "render_markdown",
    "resolve_axes",
    "resolve_trace_variant",
    "sheet_name_key",
    "weight_fits",
)

_EXPORTS = {
    "ACTIVE_RELATION_TYPES": "relations",
    "ADD_BACK": "dimensions",
    "BASE": "dimensions",
    "COMPARE_WITH": "dimensions",
    "Composed": "model_type",
    "DimensionCatalog": "dimensions",
    "DimensionRefusal": "dimensions",
    "EMPTY": "dimensions",
    "Effective": "model_type",
    "Expectation": "model_type_eval",
    "INCOMPATIBLE": "dimensions",
    "Inference": "model_type",
    "MetricExpression": "model_type",
    "MetricInputs": "model_type",
    "ModelTypeCatalog": "model_type",
    "ONE_OF": "dimensions",
    "RATE": "dimensions",
    "RELATION_TYPES": "relations",
    "RESERVED_RELATION_TYPES": "relations",
    "RESULT": "dimensions",
    "RelationType": "relations",
    "RowFallback": "model_type",
    "Scored": "model_type",
    "Side": "model_type",
    "Signal": "model_type",
    "TERMINAL": "dimensions",
    "TypeSpec": "model_type",
    "UNKNOWN": "dimensions",
    "UNNAMED": "dimensions",
    "UNREAD_ONE_OF": "dimensions",
    "UnitSpec": "dimensions",
    "applicability": "model_type",
    "applicable_metrics": "model_type",
    "asks_for": "model_type",
    "assignment_error": "model_type",
    "build_report": "model_type_eval",
    "coarse_kind": "dimensions",
    "coarse_unit": "dimensions",
    "compile_dimension": "dimensions",
    "concept_metrics": "model_type",
    "confirmed_variants": "model_type",
    "constraint_errors": "relations",
    "contradicts_signals": "model_type",
    "decision_labels": "model_type",
    "decision_ranking": "model_type",
    "default_aggregation": "dimensions",
    "effective": "model_type",
    "infer": "model_type",
    "open_concepts": "model_type",
    "parse_catalog": "dimensions",
    "permits": "relations",
    "render_markdown": "model_type_eval",
    "resolve_axes": "dimensions",
    "resolve_trace_variant": "model_type",
    "sheet_name_key": "model_type",
    "weight_fits": "dimensions",
}


_ALIASES: dict[str, str] = {}


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(f"{__name__}.{module_name}")
    return getattr(module, _ALIASES.get(name, name))


def __dir__() -> list[str]:
    return sorted(__all__)
