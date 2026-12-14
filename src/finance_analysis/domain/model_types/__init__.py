"""Слой model_types. Типы модели, измерения и связи."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .dimensions import (
        ADD_BACK as ADD_BACK,
    )
    from .dimensions import (
        BASE as BASE,
    )
    from .dimensions import (
        COMPARE_WITH as COMPARE_WITH,
    )
    from .dimensions import (
        EMPTY as EMPTY,
    )
    from .dimensions import (
        INCOMPATIBLE as INCOMPATIBLE,
    )
    from .dimensions import (
        ONE_OF as ONE_OF,
    )
    from .dimensions import (
        RATE as RATE,
    )
    from .dimensions import (
        RESULT as RESULT,
    )
    from .dimensions import (
        TERMINAL as TERMINAL,
    )
    from .dimensions import (
        UNKNOWN as UNKNOWN,
    )
    from .dimensions import (
        UNNAMED as UNNAMED,
    )
    from .dimensions import (
        UNREAD_ONE_OF as UNREAD_ONE_OF,
    )
    from .dimensions import (
        DimensionCatalog as DimensionCatalog,
    )
    from .dimensions import (
        DimensionRefusal as DimensionRefusal,
    )
    from .dimensions import (
        UnitSpec as UnitSpec,
    )
    from .dimensions import (
        coarse_kind as coarse_kind,
    )
    from .dimensions import (
        coarse_unit as coarse_unit,
    )
    from .dimensions import (
        compile_dimension as compile_dimension,
    )
    from .dimensions import (
        default_aggregation as default_aggregation,
    )
    from .dimensions import (
        parse_catalog as parse_catalog,
    )
    from .dimensions import (
        resolve_axes as resolve_axes,
    )
    from .dimensions import (
        weight_fits as weight_fits,
    )
    from .model_type import (
        Composed as Composed,
    )
    from .model_type import (
        Effective as Effective,
    )
    from .model_type import (
        Inference as Inference,
    )
    from .model_type import (
        MetricExpression as MetricExpression,
    )
    from .model_type import (
        MetricInputs as MetricInputs,
    )
    from .model_type import (
        ModelTypeCatalog as ModelTypeCatalog,
    )
    from .model_type import (
        RowFallback as RowFallback,
    )
    from .model_type import (
        Scored as Scored,
    )
    from .model_type import (
        Side as Side,
    )
    from .model_type import (
        Signal as Signal,
    )
    from .model_type import (
        TypeSpec as TypeSpec,
    )
    from .model_type import (
        applicability as applicability,
    )
    from .model_type import (
        applicable_metrics as applicable_metrics,
    )
    from .model_type import (
        asks_for as asks_for,
    )
    from .model_type import (
        assignment_error as assignment_error,
    )
    from .model_type import (
        concept_metrics as concept_metrics,
    )
    from .model_type import (
        confirmed_variants as confirmed_variants,
    )
    from .model_type import (
        contradicts_signals as contradicts_signals,
    )
    from .model_type import (
        decision_labels as decision_labels,
    )
    from .model_type import (
        decision_ranking as decision_ranking,
    )
    from .model_type import (
        effective as effective,
    )
    from .model_type import (
        infer as infer,
    )
    from .model_type import (
        open_concepts as open_concepts,
    )
    from .model_type import (
        resolve_trace_variant as resolve_trace_variant,
    )
    from .model_type import (
        sheet_name_key as sheet_name_key,
    )
    from .model_type_eval import (
        Expectation as Expectation,
    )
    from .model_type_eval import (
        build_report as build_report,
    )
    from .model_type_eval import (
        render_markdown as render_markdown,
    )
    from .relations import (
        ACTIVE_RELATION_TYPES as ACTIVE_RELATION_TYPES,
    )
    from .relations import (
        RELATION_TYPES as RELATION_TYPES,
    )
    from .relations import (
        RESERVED_RELATION_TYPES as RESERVED_RELATION_TYPES,
    )
    from .relations import (
        RelationType as RelationType,
    )
    from .relations import (
        constraint_errors as constraint_errors,
    )
    from .relations import (
        permits as permits,
    )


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
    "relations",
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


def __getattr__(name: str):
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(f"{__name__}.{module_name}")
    return getattr(module, _ALIASES.get(name, name))


def __dir__() -> list[str]:
    return sorted(__all__)
