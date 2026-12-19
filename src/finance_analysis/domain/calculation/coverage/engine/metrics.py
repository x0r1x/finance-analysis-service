"""Коэффициенты покрытия (§5.7). Частное, окна и NPV считает Decimal, не DuckDB.

Периоды строк разных осей сопоставляются через `timeline_id` + `period_index`
(§5.7, инвариант основной строки): CFADS на листе CFS и обслуживание долга на
листе Debt одной шкалы — один период. Строка результата лежит на оси
знаменателя.
"""

from __future__ import annotations

from typing import Any

from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    CalculationOutcome,
    EvidenceBook,
)
from finance_analysis.domain.calculation.plan.metric_contract import (
    BoundInputs,
    implements,
)
from finance_analysis.domain.mapping import (
    HUMAN_SOURCES,
    absent_concepts,
    aligned_keys,
    declared_concept,
    unconfirmed_scale,
)
from finance_analysis.domain.mapping import assume_sheet_units as _assume_sheet_units
from finance_analysis.domain.mapping import axes_of as _axes_of
from finance_analysis.domain.mapping import flow_basis as _flow_basis
from finance_analysis.domain.mapping import home_period as _home_period
from finance_analysis.domain.mapping import primaries as _primaries
from finance_analysis.domain.mapping import scale_bundle as _scale_bundle
from finance_analysis.domain.mapping import scale_policy as _scale_policy
from finance_analysis.domain.mapping.rows.fact_reading import groups as _groups
from finance_analysis.domain.mapping.rows.fact_reading import payment as _payment

from .metrics_ltm import (
    basis_message,
    definition_ltm,
    explained,
    ltm_numerator,
    noted,
    numerator_misses_axis,
)
from .metrics_ltm import basis_message as _basis_message
from .metrics_ltm import definition_ltm as _definition_ltm
from .metrics_ltm import explained as _explained
from .metrics_ltm import ltm_numerator as _ltm_numerator
from .metrics_ltm import numerator_misses_axis as _numerator_misses_axis
from .metrics_methodology import (
    confirm_paid_interest,
    ebitda_definition,
    ebitda_definition_error,
    methodology_block,
    paid_interest_row,
    stated_digits,
)
from .metrics_methodology import methodology_message as _methodology_message
from .metrics_periods import coverage_period_rows
from .metrics_plan import COVERAGE_INPUTS as _COVERAGE_INPUTS
from .metrics_plan import (
    DSCR_INPUTS,
    ICR_EBIT_INPUTS,
    ICR_INPUTS,
    coverage_expression_supported,
    guard_declared,
    rows_from_slots,
    warnings_from_slots,
)
from .metrics_plan import NUMERATOR_RANK as _NUMERATOR_RANK
from .metrics_plan import coverage_from_plan as _coverage_from_plan
from .metrics_plan import not_computed as _not_computed
from .metrics_plan import plan_roles as _plan_roles
from .metrics_plan import roles_from_definition as _roles_from_definition
from .metrics_plan import rows_from_slots as _rows_from_slots
from .metrics_plan import warnings_from_slots as _warnings_from_slots
from .metrics_ratio import (
    INTEREST_BASIS_FALLBACK,
    MIXED_BASIS,
    MONEY,
    PARTIAL_DENOMINATOR,
    RATIO,
    SCALE_UNCONFIRMED,
    quantize_ratio,
)
from .metrics_sums import figure, groups, note, primaries, sums
from .metrics_sums import sums as _sums
from .metrics_trace import adopt, origin_refs, restate_step, step
from .metrics_trace import bound_rows as _bound_rows
from .metrics_trace import consider as _consider
from .metrics_trace import finish as _finish
from .metrics_trace import registered_version as _registered_version


def interest_choice(
    primaries: dict,
    order: tuple[str, ...] | list[str],
    *,
    row_fallbacks: dict | None = None,
) -> tuple[str | None, dict | None]:
    """Первое имя `interest_order`, у которого есть основная строка в primaries.

    Lookup — по id из порядка (concept или row_fallback id). Поля
    `binding_key` / `matching.rule` у fallback декларативны и сюда не входят.
    Предупреждение — когда выбраны уплаченные проценты, а строки начисления нет.
    """

    fallbacks = row_fallbacks or {}
    for name in order:
        if name not in primaries:
            continue
        canonical = None
        warn = False
        if name in fallbacks:
            canonical = getattr(fallbacks[name], "canonical", None)
            warn = canonical not in primaries
        elif name == "interest_paid":
            canonical = "interest"
            warn = "interest" not in primaries
        if warn:
            return name, {
                "code": "interest_basis_fallback",
                "params": {
                    "concept": name,
                    "canonical": canonical,
                    "fallback": name,
                    "message": INTEREST_BASIS_FALLBACK,
                },
            }
        return name, None
    return None, None

def choose_one_of(members: tuple[str, ...] | list[str], present: set[str]) -> str:
    """Член one_of, который берёт расчёт.

    Оба числителя ICR — EBITDA. Один доступный — он. Ни одного — EBITDA, если она
    в списке, иначе единственное имя. Порядок YAML сюда не входит.
    """

    pool = set(members)
    for name in _NUMERATOR_RANK:
        if name in pool and name in present:
            return name
    available = sorted(name for name in pool if name in present)
    if available:
        return available[0]
    for name in _NUMERATOR_RANK:
        if name in pool:
            return name
    return min(pool)

def dscr_denominator_plan(
    primaries: dict,
    interest_order: dict | None,
    row_fallbacks: dict | None = None,
) -> tuple[tuple[str, ...], str, tuple[str, str] | None, tuple[dict, ...]]:
    """Входы DSCR: понятия, имя знаменателя, части запаса, предупреждения.

    Нет debt_service и нет CFADS — ждём только CFADS. CFADS есть, тела нет —
    ждём CFADS и тело. Всё есть — CFADS, выбранные проценты и тело.
    """

    order = interest_order or {}
    if "debt_service" in primaries or not order.get("pf"):
        return ("cfads", "debt_service"), "debt_service", None, ()
    chosen, warning = interest_choice(primaries, order["pf"], row_fallbacks=row_fallbacks)
    if "cfads" not in primaries:
        return ("cfads",), "debt_service", None, ()
    if chosen is None:
        return ("cfads", "debt_service"), "debt_service", None, ()
    if "principal" not in primaries:
        return ("cfads", "principal"), "principal", None, ()
    warnings = (warning,) if warning else ()
    return ("cfads", chosen, "principal"), chosen, (chosen, "principal"), warnings

def _plan_rows(plan: Any, bindings: list[dict]) -> dict:
    from finance_analysis.domain.calculation.plan.resolved_plan import bound_rows

    return bound_rows(plan, bindings)

def coverage_from_definition(definition, plan, **kwargs):
    """Частное по определению. Нерешённый план оставляет прежний статус, не исключение."""

    return calculate_coverage(
        metric=definition.metric_id,
        plan=plan,
        definition=definition,
        evidence=False,
        **kwargs,
    ).result

@implements("dscr", "dscr", implementation_version="dscr@1", inputs=DSCR_INPUTS)
@implements("icr", "icr", implementation_version="icr@1", inputs=ICR_INPUTS)
@implements("icr_ebit", "icr_ebit", implementation_version="icr_ebit@1", inputs=ICR_EBIT_INPUTS)
def coverage_ratio(
    *,
    metric: str,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    period_phase: dict[tuple[str, str], str | None],
    explicit_phases: bool,
    sign_convention: str = "outflow_negative",
    marker_class: str | None = None,
    absent: frozenset[str] = frozenset(),
    interest_order: dict | None = None,
    row_fallbacks: dict | None = None,
    profile: dict | None = None,
    declared: tuple[str, ...] | None = None,
    plan: Any | None = None,
    definition: Any | None = None,
    slots: tuple | None = None,
) -> dict:
    """`absent` — понятия с записью `concept.absent` в журнале книги (§5.10.5).

    Такое понятие не берётся из автоматической привязки, только из явного
    `concept.set` человека, который отменяет отметку. Словарь — это ``result``
    одного прохода. План этого прохода читают ``_plan_rows`` и
    ``_coverage_from_plan``.
    """

    return calculate_coverage(
        evidence=False,
        metric=metric,
        facts=facts,
        bindings=bindings,
        periods=periods,
        period_phase=period_phase,
        explicit_phases=explicit_phases,
        sign_convention=sign_convention,
        marker_class=marker_class,
        absent=absent,
        interest_order=interest_order,
        row_fallbacks=row_fallbacks,
        profile=profile,
        declared=declared,
        plan=plan,
        definition=definition,
        slots=slots,
    ).result

def remembered(outcome: CalculationOutcome, collect: list | None) -> dict:
    """Кладёт улику в сбор анализа и возвращает прежний словарь результата."""

    if collect is not None and outcome.evidence is not None:
        collect.append(outcome.evidence)
    return outcome.result

def calculate_coverage(
    *,
    metric: str,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    period_phase: dict[tuple[str, str], str | None],
    explicit_phases: bool,
    sign_convention: str = "outflow_negative",
    marker_class: str | None = None,
    absent: frozenset[str] = frozenset(),
    interest_order: dict | None = None,
    row_fallbacks: dict | None = None,
    profile: dict | None = None,
    declared: tuple[str, ...] | None = None,
    plan: Any | None = None,
    evidence: bool = True,
    definition: Any | None = None,
    slots: tuple | None = None,
) -> CalculationOutcome:
    """Единственный проход. ``result`` — прежнее тело ``coverage_ratio``.

    ``evidence=False`` не собирает книгу улики. Число от этого не меняется.
    Переданные слоты — единственный выбор one_of и запаса. Второй раз он не делается.
    """


    book = None
    if evidence:
        book = EvidenceBook(
            metric=metric,
            sign_convention=sign_convention,
            marker_class=marker_class,
            explicit_phases=explicit_phases,
            plan_content_sha256=getattr(plan, "content_sha256", None) if plan is not None else None,
            semantic_model_version=(
                getattr(plan, "semantic_model_version", None)
                if plan is not None
                else getattr(definition, "semantic_model_version", None)
            ),
            bound_definition=definition,
        )
        if slots is not None:
            book.opened_inputs = []
    if metric in {"icr", "icr_ebit"}:
        blocked = methodology_block(profile, bindings, metric=metric)
        if blocked:
            return _finish(book, blocked)
    if plan is not None:
        early = _coverage_from_plan(metric, plan, bindings)
        if early is not None:
            return _finish(book, early)
        # Слоты уже несут ключ строки. plan.inputs здесь не читается.
        # https://www.w3.org/TR/prov-dm/#term-Plan
        primaries = _rows_from_slots(slots, bindings) if slots is not None else _plan_rows(plan, bindings)
        # Текст предупреждения уже на слоте. plan.warnings здесь не читается.
        # https://www.w3.org/TR/prov-dm/#term-Plan
        warnings = _warnings_from_slots(slots) if slots is not None else [item.as_dict() for item in plan.warnings]
        if slots is not None or definition is not None:
            derived = _roles_from_definition(definition, plan, slots)
            if isinstance(derived, str):
                return _finish(book, _not_computed(metric, derived))
            fallback_parts, needed, denominator_name, numerator_name = derived
        else:
            fallback_parts, needed, denominator_name, numerator_name = _plan_roles(metric, plan)
        missing = [name for name in (*needed, numerator_name) if name not in primaries]
        ambiguous = []
    else:
        primaries = _primaries(bindings, absent)
        confirm_paid_interest(primaries, bindings, absent)
        guarded = declared if declared is not None else _COVERAGE_INPUTS.get(metric)
        if guarded:
            primaries = BoundInputs(guarded, primaries)
        order = interest_order or {}
        warnings = []
        fallback_parts = None
        if metric == "dscr":
            needed, denominator_name, fallback_parts, plan_warnings = dscr_denominator_plan(
                primaries, order, row_fallbacks
            )
            warnings.extend(plan_warnings)
        elif metric in {"icr", "icr_ebit"}:
            slot = "icr_ebit" if metric == "icr_ebit" else "icr"
            chosen, warning = interest_choice(
                primaries, order.get(slot, ("interest",)), row_fallbacks=row_fallbacks
            )
            needed = (chosen or "interest",)
            denominator_name = chosen or "interest"
            if warning:
                warnings.append(warning)
        else:
            return _finish(
                book,
                {"metric": metric, "rows": [], "needs_input": [], "warnings": [], "status": "missing_input"},
            )
        missing = [name for name in needed if name not in primaries]
        numerator_name = None
        if metric == "icr_ebit":
            numerator_name = choose_one_of(("ebit",), {name for name in ("ebit",) if name in primaries})
            if numerator_name not in primaries:
                missing.append(numerator_name)
        elif metric == "icr":
            present = {name for name in ("ebitda", "ebit") if name in primaries}
            numerator_name = choose_one_of(("ebitda", "ebit"), present)
            if numerator_name == "ebitda" and "ebit" in present:
                warnings.append({"code": "icr_numerator", "params": {"concept": "ebitda"}})
            elif numerator_name not in present:
                missing.append(numerator_name)
        else:
            numerator_name = "cfads"
        watched = set(needed) | {"ebitda", "ebit"}
        ambiguous = [name for name, rows in _groups(bindings).items() if len(rows) > 1 and name in watched]
        if not ambiguous:
            ambiguous = [
                declared_concept(row)
                for row in bindings
                if row.get("status") == "ambiguous" and declared_concept(row) in watched
            ]
    if ambiguous:
        if book is not None:
            _consider(book, facts, _bound_rows(primaries, watched), periods, "input")
        return _finish(
            book,
            {
                "metric": metric,
                "rows": [],
                "needs_input": [{"kind": "concept", "reason": "ambiguous", "subject": ambiguous[0]}],
                "missing_inputs": missing or [ambiguous[0]],
                "warnings": warnings,
                "status": "needs_input",
            },
        )
    if missing:
        subject = missing[0]
        reason = "absent_in_book" if subject in absent_concepts(bindings, absent) else "concept_unknown"
        if book is not None:
            _consider(book, facts, _bound_rows(primaries, (*needed, numerator_name)), periods, "input")
        return _finish(
            book,
            {
                "metric": metric,
                "rows": [],
                "needs_input": [{"kind": "concept", "reason": reason, "subject": subject}],
                "missing_inputs": list(missing),
                "warnings": warnings,
                "status": "missing_input",
            },
        )
    numerator_basis = _flow_basis(primaries[numerator_name])
    denominator_basis = _flow_basis(primaries[denominator_name])
    formula_window = None
    if definition is not None:
        formula_window = definition.normalized_expression.window
    named = {numerator_name: primaries[numerator_name], denominator_name: primaries[denominator_name]}
    if fallback_parts is not None:
        named["principal"] = primaries["principal"]
    if unconfirmed_scale(facts, list(named.values())):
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
    if fallback_parts is not None and _flow_basis(primaries["principal"]) != denominator_basis:
        _consider(book, facts, named, periods, "basis")
        return _finish(book, _explained(metric, periods, "basis_mismatch", MIXED_BASIS, warnings))
    if numerator_basis != denominator_basis and not (numerator_basis == "ltm" and denominator_basis == "period"):
        message = MIXED_BASIS
        if metric in {"icr", "icr_ebit"}:
            message = _basis_message(numerator_name, primaries[numerator_name], primaries[denominator_name]) or MIXED_BASIS
        _consider(book, facts, named, periods, "basis")
        return _finish(book, _explained(metric, periods, "basis_mismatch", message, warnings))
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
        extra = []
        if fallback_parts is not None:
            extra.append(primaries["principal"])
        return _finish(
            book,
            _ltm_numerator(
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
            ),
        )
    aligned = aligned_keys(periods)
    numerator = _sums(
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
        denominator = _sums(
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
        paid = _sums(
            facts,
            primaries[fallback_parts[0]],
            aligned,
            periods,
            sheet=sheet,
            book=book,
            concept=fallback_parts[0],
            scale_policy=scale_policy,
        )
        repaid = _sums(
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
                        {"concept": fallback_parts[0], "before": paid[key], "after": left},
                        {"concept": "principal", "before": repaid[key], "after": right},
                    ),
                    "assembled": left + right,
                }
        home = _axes_of(facts, primaries[fallback_parts[0]]) | _axes_of(facts, primaries["principal"])
    if metric in {"icr", "icr_ebit"} and _numerator_misses_axis(numerator, denominator, periods, aligned, home):
        raw = _sums(facts, primaries[numerator_name], aligned, None, sheet=sheet)
        if not _numerator_misses_axis(raw, denominator, periods, aligned, home):
            message = (
                "Нарастающий итог числителя ICR не удалось перевести в значение за период. "
                "Коэффициент не рассчитан."
            )
        else:
            message = "Числитель ICR не содержит значений на оси процентов. Коэффициент не рассчитан."
        return _finish(book, _explained(metric, periods, "input_absent", message, warnings))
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
    return _finish(book, {"metric": metric, "rows": rows, "needs_input": [], "warnings": warnings, "status": "succeeded"})

@implements("dscr", "dscr.pf", implementation_version="dscr.pf@1", inputs=DSCR_INPUTS)
def dscr_pf(
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    period_phase: dict[tuple[str, str], str | None],
    explicit_phases: bool,
    sign_convention: str = "outflow_negative",
    marker_class: str | None = None,
    absent: frozenset[str] = frozenset(),
    interest_order: dict | None = None,
    row_fallbacks: dict | None = None,
    profile: dict | None = None,
    plan: Any | None = None,
    definition: Any | None = None,
    slots: tuple | None = None,
) -> dict:
    """Проектный DSCR. Те же числа, что coverage_ratio для metric=dscr. Книгу улики не собирает."""

    # Слоты уже выбраны. bindings_for_plan снова читал бы план.
    # https://www.w3.org/TR/prov-dm/#term-Plan
    if plan is not None and slots is None:
        from finance_analysis.domain.calculation.plan.resolved_plan import (
            bindings_for_plan,
        )

        bindings = list(bindings_for_plan(bindings, plan))
    return calculate_dscr_pf(
        facts=facts,
        bindings=bindings,
        periods=periods,
        period_phase=period_phase,
        explicit_phases=explicit_phases,
        sign_convention=sign_convention,
        marker_class=marker_class,
        absent=absent,
        interest_order=interest_order,
        row_fallbacks=row_fallbacks,
        profile=profile,
        plan=plan,
        definition=definition,
        slots=slots,
        evidence=False,
    ).result

def calculate_dscr_pf(
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    period_phase: dict[tuple[str, str], str | None],
    explicit_phases: bool,
    sign_convention: str = "outflow_negative",
    marker_class: str | None = None,
    absent: frozenset[str] = frozenset(),
    interest_order: dict | None = None,
    row_fallbacks: dict | None = None,
    profile: dict | None = None,
    plan: Any | None = None,
    evidence: bool = True,
    definition: Any | None = None,
    slots: tuple | None = None,
) -> CalculationOutcome:
    """Тот же проход, что у DSCR, с идентичностью ``dscr.pf@1`` на улике."""

    from dataclasses import replace

    if plan is not None and slots is None:
        from finance_analysis.domain.calculation.plan.resolved_plan import (
            bindings_for_plan,
        )

        bindings = list(bindings_for_plan(bindings, plan))
    outcome = calculate_coverage(
        metric="dscr",
        facts=facts,
        bindings=bindings,
        periods=periods,
        period_phase=period_phase,
        explicit_phases=explicit_phases,
        sign_convention=sign_convention,
        marker_class=marker_class,
        absent=absent,
        interest_order=interest_order,
        row_fallbacks=row_fallbacks,
        profile=profile,
        declared=DSCR_INPUTS,
        plan=plan,
        evidence=evidence,
        definition=definition,
        slots=slots,
    )
    if outcome.evidence is None:
        return outcome
    return CalculationOutcome(
        outcome.result,
        replace(
            outcome.evidence,
            metric="dscr.pf",
            implementation=_registered_version("dscr", "dscr.pf"),
        ),
    )

__all__ = [
    "DSCR_INPUTS",
    "HUMAN_SOURCES",
    "ICR_EBIT_INPUTS",
    "ICR_INPUTS",
    "INTEREST_BASIS_FALLBACK",
    "MIXED_BASIS",
    "MONEY",
    "PARTIAL_DENOMINATOR",
    "RATIO",
    "SCALE_UNCONFIRMED",
    "_methodology_message",
    "adopt",
    "basis_message",
    "calculate_coverage",
    "calculate_dscr_pf",
    "choose_one_of",
    "confirm_paid_interest",
    "coverage_expression_supported",
    "coverage_from_definition",
    "coverage_ratio",
    "definition_ltm",
    "dscr_denominator_plan",
    "dscr_pf",
    "ebitda_definition",
    "ebitda_definition_error",
    "explained",
    "figure",
    "groups",
    "guard_declared",
    "interest_choice",
    "ltm_numerator",
    "methodology_block",
    "note",
    "noted",
    "numerator_misses_axis",
    "origin_refs",
    "paid_interest_row",
    "primaries",
    "quantize_ratio",
    "remembered",
    "restate_step",
    "rows_from_slots",
    "stated_digits",
    "step",
    "sums",
    "warnings_from_slots",
]
