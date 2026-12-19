"""Слой periods. Оси, фазы, словарь, глоссарий и его выпуск."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .dictionaries import (
        clear_dictionaries_cache as clear_dictionaries_cache,
    )
    from .dictionaries import (
        load_dictionaries as load_dictionaries,
    )
    from .dictionaries import (
        marker_token_sets as marker_token_sets,
    )
    from .dictionaries import (
        plain_dictionaries as plain_dictionaries,
    )
    from .glossary import (
        Concept as Concept,
    )
    from .glossary import (
        ConceptRelation as ConceptRelation,
    )
    from .glossary import (
        GlossaryInvalid as GlossaryInvalid,
    )
    from .glossary import (
        GlossaryPackage as GlossaryPackage,
    )
    from .glossary import (
        LabelHit as LabelHit,
    )
    from .glossary import (
        build_package as build_package,
    )
    from .glossary import (
        fold as fold,
    )
    from .glossary import (
        generic_case_label as generic_case_label,
    )
    from .glossary import (
        inclusion_total_head as inclusion_total_head,
    )
    from .glossary import (
        label_features as label_features,
    )
    from .glossary import (
        label_keys as label_keys,
    )
    from .glossary import (
        label_phrase as label_phrase,
    )
    from .glossary import (
        label_scan as label_scan,
    )
    from .glossary import (
        label_surface as label_surface,
    )
    from .glossary import (
        normalize_label as normalize_label,
    )
    from .glossary import (
        parse_dictionary_groups as parse_dictionary_groups,
    )
    from .glossary import (
        peel as peel,
    )
    from .glossary import (
        stated_price_terms as stated_price_terms,
    )
    from .glossary import (
        with_profile as with_profile,
    )
    from .glossary_release import (
        apply_ops as apply_ops,
    )
    from .glossary_release import (
        canary_verdict as canary_verdict,
    )
    from .glossary_release import (
        glossary_for_job as glossary_for_job,
    )
    from .glossary_release import (
        label_diff as label_diff,
    )
    from .glossary_release import (
        package_of as package_of,
    )
    from .glossary_release import (
        summarize_stats as summarize_stats,
    )
    from .glossary_release import (
        version_for as version_for,
    )
    from .period_basis import (
        GRAIN_MONTHS as GRAIN_MONTHS,
    )
    from .period_basis import (
        PeriodBasisResolver as PeriodBasisResolver,
    )
    from .period_basis import (
        accumulated_quarter_sources as accumulated_quarter_sources,
    )
    from .period_basis import (
        apply_block_titles as apply_block_titles,
    )
    from .period_basis import (
        as_date as as_date,
    )
    from .period_basis import (
        basis_of as basis_of,
    )
    from .period_basis import (
        classify_period_basis as classify_period_basis,
    )
    from .period_basis import (
        covered_months as covered_months,
    )
    from .period_basis import (
        grain_span as grain_span,
    )
    from .period_basis import (
        keys_for_basis as keys_for_basis,
    )
    from .period_basis import (
        restate_series as restate_series,
    )
    from .period_basis import (
        year_of as year_of,
    )
    from .periods import (
        MARKER_ACTUAL as MARKER_ACTUAL,
    )
    from .periods import (
        MARKER_ESTIMATE as MARKER_ESTIMATE,
    )
    from .periods import (
        MARKER_PLAN as MARKER_PLAN,
    )
    from .periods import (
        expand_ref as expand_ref,
    )
    from .periods import (
        marker_class as marker_class,
    )
    from .periods import (
        resolve_period_dates as resolve_period_dates,
    )
    from .periods import (
        split_period_key as split_period_key,
    )
    from .phases import (
        PHASES as PHASES,
    )
    from .phases import (
        check_phase_order as check_phase_order,
    )
    from .phases import (
        check_phase_value as check_phase_value,
    )
    from .phases import (
        phase_target as phase_target,
    )
    from .phases import (
        split_phase_target as split_phase_target,
    )
    from .semantics import (
        empty_series as empty_series,
    )
    from .semantics import (
        exclusion as exclusion,
    )
    from .semantics import (
        facts_by_row as facts_by_row,
    )
    from .semantics import (
        infer_row as infer_row,
    )
    from .semantics import (
        series_is_empty as series_is_empty,
    )
    from .verdict import (
        Verdict as Verdict,
    )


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
    "MARKER_ACTUAL": "periods",
    "MARKER_ESTIMATE": "periods",
    "MARKER_PLAN": "periods",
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
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(f"{__name__}.{module_name}")
    return getattr(module, _ALIASES.get(name, name))


def __dir__() -> list[str]:
    return sorted(__all__)
