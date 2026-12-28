"""Слой periods. Оси, фазы, словарь, глоссарий и его выпуск."""

from __future__ import annotations

import importlib
from typing import Any

__all__ = (
    "GRAIN_MONTHS",
    "PHASES",
    "Concept",
    "ConceptRelation",
    "GlossaryInvalid",
    "GlossaryPackage",
    "LabelHit",
    "PeriodBasisResolver",
    "Verdict",
    "accumulated_quarter_sources",
    "apply_block_titles",
    "apply_ops",
    "as_date",
    "basis_of",
    "build_package",
    "canary_verdict",
    "check_phase_order",
    "check_phase_value",
    "classify_period_basis",
    "clear_dictionaries_cache",
    "covered_months",
    "empty_series",
    "exclusion",
    "expand_ref",
    "facts_by_row",
    "fold",
    "generic_case_label",
    "glossary_for_job",
    "grain_span",
    "inclusion_total_head",
    "infer_row",
    "keys_for_basis",
    "label_diff",
    "label_features",
    "label_keys",
    "label_phrase",
    "label_scan",
    "label_surface",
    "load_dictionaries",
    "marker_class",
    "marker_token_sets",
    "normalize_label",
    "package_of",
    "parse_dictionary_groups",
    "peel",
    "phase_target",
    "phase_targets",
    "plain_dictionaries",
    "resolve_period_dates",
    "restate_series",
    "series_is_empty",
    "split_period_key",
    "split_phase_target",
    "stated_price_terms",
    "summarize_stats",
    "version_for",
    "with_profile",
    "year_of",
)

_EXPORTS = {
    "Concept": "glossary",
    "ConceptRelation": "glossary",
    "GRAIN_MONTHS": "period_basis",
    "GlossaryInvalid": "glossary",
    "GlossaryPackage": "glossary",
    "LabelHit": "glossary",
    "PHASES": "phases",
    "PeriodBasisResolver": "period_basis",
    "Verdict": "verdict",
    "accumulated_quarter_sources": "period_basis",
    "apply_block_titles": "period_basis",
    "apply_ops": "glossary_release",
    "as_date": "period_basis",
    "basis_of": "period_basis",
    "build_package": "glossary",
    "canary_verdict": "glossary_release",
    "check_phase_order": "phases",
    "check_phase_value": "phases",
    "classify_period_basis": "period_basis",
    "clear_dictionaries_cache": "dictionaries",
    "covered_months": "period_basis",
    "empty_series": "semantics",
    "exclusion": "semantics",
    "expand_ref": "periods",
    "facts_by_row": "semantics",
    "fold": "glossary",
    "generic_case_label": "glossary",
    "glossary_for_job": "glossary_release",
    "grain_span": "period_basis",
    "inclusion_total_head": "glossary",
    "infer_row": "semantics",
    "keys_for_basis": "period_basis",
    "label_diff": "glossary_release",
    "label_features": "glossary",
    "label_keys": "glossary",
    "label_phrase": "glossary",
    "label_scan": "glossary",
    "label_surface": "glossary",
    "load_dictionaries": "dictionaries",
    "marker_class": "periods",
    "marker_token_sets": "dictionaries",
    "normalize_label": "glossary",
    "package_of": "glossary_release",
    "parse_dictionary_groups": "glossary",
    "peel": "glossary",
    "phase_target": "phases",
    "phase_targets": "phases",
    "plain_dictionaries": "dictionaries",
    "resolve_period_dates": "periods",
    "restate_series": "period_basis",
    "series_is_empty": "semantics",
    "split_period_key": "periods",
    "split_phase_target": "phases",
    "stated_price_terms": "glossary",
    "summarize_stats": "glossary_release",
    "version_for": "glossary_release",
    "with_profile": "glossary",
    "year_of": "period_basis",
}


_ALIASES: dict[str, str] = {}


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        # MARKER_* живут в periods.periods и не входят в публичный __all__.
        if name in {"MARKER_ACTUAL", "MARKER_ESTIMATE", "MARKER_PLAN"}:
            module = importlib.import_module(f"{__name__}.periods")
            return getattr(module, name)
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(f"{__name__}.{module_name}")
    return getattr(module, _ALIASES.get(name, name))


def __dir__() -> list[str]:
    return sorted(__all__)
