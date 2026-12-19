"""Сборка ряда покрытия после выбора числителя и знаменателя."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    CalculationOutcome,
)
from finance_analysis.domain.mapping import aligned_keys, unconfirmed_scale
from finance_analysis.domain.mapping import assume_sheet_units as _assume_sheet_units
from finance_analysis.domain.mapping import axes_of as _axes_of
from finance_analysis.domain.mapping import flow_basis as _flow_basis
from finance_analysis.domain.mapping import home_period as _home_period
from finance_analysis.domain.mapping import scale_bundle as _scale_bundle
from finance_analysis.domain.mapping import scale_policy as _scale_policy
from finance_analysis.domain.mapping.rows.fact_reading import payment as _payment

from .metrics_ltm import basis_message as _basis_message
from .metrics_ltm import definition_ltm as _definition_ltm
from .metrics_ltm import explained as _explained
from .metrics_ltm import ltm_numerator as _ltm_numerator
from .metrics_ltm import numerator_misses_axis as _numerator_misses_axis
from .metrics_periods import coverage_period_rows
from .metrics_ratio import MIXED_BASIS, SCALE_UNCONFIRMED
from .metrics_trace import consider as _consider
from .metrics_trace import finish as _finish


def _coverage_named(primaries, numerator_name, denominator_name, fallback_parts):
    named = {
        numerator_name: primaries[numerator_name],
        denominator_name: primaries[denominator_name],
    }
    if fallback_parts is not None:
        named["principal"] = primaries["principal"]
    return named


def _coverage_scale_stop(
    metric, facts, primaries, periods, named, warnings, book, numerator_name
):
    if not unconfirmed_scale(facts, list(named.values())):
        return None
    components, scales = _scale_bundle(facts, named)
    _consider(book, facts, named, periods, "scale")
    return _finish(
        book,
        _explained(
            metric,
            periods,
            "scale_unconfirmed",
            SCALE_UNCONFIRMED,
            warnings,
            home=_home_period(facts, primaries[numerator_name], periods),
            components=components,
            scales=scales,
        ),
    )


def _coverage_basis_stop(
    metric,
    facts,
    primaries,
    periods,
    named,
    warnings,
    book,
    numerator_name,
    denominator_name,
    numerator_basis,
    denominator_basis,
    fallback_parts,
):
    if (
        fallback_parts is not None
        and _flow_basis(primaries["principal"]) != denominator_basis
    ):
        _consider(book, facts, named, periods, "basis")
        return _finish(
            book, _explained(metric, periods, "basis_mismatch", MIXED_BASIS, warnings)
        )
    if numerator_basis != denominator_basis and not (
        numerator_basis == "ltm" and denominator_basis == "period"
    ):
        message = MIXED_BASIS
        if metric in {"icr", "icr_ebit"}:
            message = (
                _basis_message(
                    numerator_name,
                    primaries[numerator_name],
                    primaries[denominator_name],
                )
                or MIXED_BASIS
            )
        _consider(book, facts, named, periods, "basis")
        return _finish(
            book, _explained(metric, periods, "basis_mismatch", message, warnings)
        )
    return None


def _binding_ltm_result(
    metric,
    facts,
    primaries,
    periods,
    warnings,
    sign_convention,
    period_phase,
    explicit_phases,
    marker_class,
    sheet,
    fallback_parts,
    book,
    numerator_name,
    denominator_name,
    scale_policy,
):
    extra = []
    if fallback_parts is not None:
        extra.append(primaries["principal"])
    return _ltm_numerator(
        metric,
        facts,
        primaries[numerator_name],
        primaries[denominator_name],
        periods,
        warnings,
        sign_convention,
        period_phase=period_phase,
        explicit_phases=explicit_phases,
        marker_class=marker_class,
        sheet=sheet,
        extra_denominators=extra,
        book=book,
        numerator_name=numerator_name,
        denominator_name=denominator_name,
        scale_policy=scale_policy,
    )


def assemble_coverage(
    *,
    metric: str,
    facts: list[dict],
    primaries: Mapping[str, Any],
    periods: list[dict],
    period_phase: Mapping[tuple[str, str], str | None],
    explicit_phases: bool,
    sign_convention: str,
    marker_class: str | None,
    warnings: list,
    fallback_parts,
    numerator_name: str,
    denominator_name: str,
    definition: Any | None,
    book,
    sums,
) -> CalculationOutcome:
    """Базис, масштаб, LTM и ряд периодов. Выбор строк сюда уже не входит."""

    numerator_basis = _flow_basis(primaries[numerator_name])
    denominator_basis = _flow_basis(primaries[denominator_name])
    formula_window = None
    if definition is not None:
        formula_window = definition.normalized_expression.window
    named = _coverage_named(primaries, numerator_name, denominator_name, fallback_parts)
    if stopped := _coverage_scale_stop(
        metric,
        facts,
        primaries,
        periods,
        named,
        warnings,
        book,
        numerator_name,
    ):
        return stopped
    if stopped := _coverage_basis_stop(
        metric,
        facts,
        primaries,
        periods,
        named,
        warnings,
        book,
        numerator_name,
        denominator_name,
        numerator_basis,
        denominator_basis,
        fallback_parts,
    ):
        return stopped
    sheet = _assume_sheet_units(facts, list(named.values()), warnings)
    scale_policy = "sheet" if sheet else _scale_policy(facts, list(named.values()))
    if book is not None:
        book.sheet = sheet
    # Пустое окно оставляет выбор базе привязки. period считает один период.
    # LTM ниже суммирует обе стороны за двенадцать месяцев и не подменяет частное.
    binding_ltm = numerator_basis == "ltm" and denominator_basis == "period"
    if formula_window in {"period", "LTM"}:
        binding_ltm = False
    if binding_ltm:
        return _finish(
            book,
            _binding_ltm_result(
                metric,
                facts,
                primaries,
                periods,
                warnings,
                sign_convention,
                period_phase,
                explicit_phases,
                marker_class,
                sheet,
                fallback_parts,
                book,
                numerator_name,
                denominator_name,
                scale_policy,
            ),
        )
    aligned = aligned_keys(periods)
    numerator = sums(
        facts,
        primaries[numerator_name],
        aligned,
        periods,
        sheet=sheet,
        book=book,
        concept=numerator_name,
        scale_policy=scale_policy,
    )
    if fallback_parts is None:
        denominator = sums(
            facts,
            primaries[denominator_name],
            aligned,
            periods,
            sheet=sheet,
            book=book,
            concept=denominator_name,
            scale_policy=scale_policy,
        )
        home = _axes_of(facts, primaries[denominator_name])
    else:
        paid = sums(
            facts,
            primaries[fallback_parts[0]],
            aligned,
            periods,
            sheet=sheet,
            book=book,
            concept=fallback_parts[0],
            scale_policy=scale_policy,
        )
        repaid = sums(
            facts,
            primaries["principal"],
            aligned,
            periods,
            sheet=sheet,
            book=book,
            concept="principal",
            scale_policy=scale_policy,
        )
        # Платёж считается по каждой части отдельно и только потом складывается.
        # Сумма до знака уменьшает знаменатель, если у частей разные знаки.
        denominator = {}
        for key in paid.keys() & repaid.keys():
            left = _payment(paid[key], sign_convention)
            right = _payment(repaid[key], sign_convention)
            denominator[key] = left + right
            if book is not None:
                book.fallback[key] = {
                    "parts": (
                        {
                            "concept": fallback_parts[0],
                            "before": paid[key],
                            "after": left,
                        },
                        {"concept": "principal", "before": repaid[key], "after": right},
                    ),
                    "assembled": left + right,
                }
        home = _axes_of(facts, primaries[fallback_parts[0]]) | _axes_of(
            facts, primaries["principal"]
        )
    if metric in {"icr", "icr_ebit"} and _numerator_misses_axis(
        numerator, denominator, periods, aligned, home
    ):
        raw = sums(facts, primaries[numerator_name], aligned, None, sheet=sheet)
        if not _numerator_misses_axis(raw, denominator, periods, aligned, home):
            message = (
                "Нарастающий итог числителя ICR не удалось перевести в значение за период. "
                "Коэффициент не рассчитан."
            )
        else:
            message = "Числитель ICR не содержит значений на оси процентов. Коэффициент не рассчитан."
        return _finish(
            book, _explained(metric, periods, "input_absent", message, warnings)
        )
    if formula_window == "LTM":
        return _finish(
            book,
            _definition_ltm(
                metric,
                numerator,
                denominator,
                periods,
                aligned,
                home,
                sign_convention,
                warnings,
                book,
                period_phase,
                explicit_phases,
                marker_class,
                numerator_name,
                denominator_name,
                fallback_parts,
            ),
        )
    rows = coverage_period_rows(
        metric=metric,
        facts=facts,
        primaries=primaries,
        periods=periods,
        aligned=aligned,
        home=home,
        numerator=numerator,
        denominator=denominator,
        numerator_name=numerator_name,
        denominator_name=denominator_name,
        fallback_parts=fallback_parts,
        sign_convention=sign_convention,
        period_phase=period_phase,
        explicit_phases=explicit_phases,
        marker_class=marker_class,
        book=book,
    )
    return _finish(
        book,
        {
            "metric": metric,
            "rows": rows,
            "needs_input": [],
            "warnings": warnings,
            "status": "succeeded",
        },
    )
