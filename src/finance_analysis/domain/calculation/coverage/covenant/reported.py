"""Корпоративный и OCF DSCR по книге."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal
from types import MappingProxyType
from typing import Any

from finance_analysis.domain.calculation.composed_ratio import composed_ratio
from finance_analysis.domain.calculation.composed_ratio.calculation.escrow import (
    MISMATCH,
)
from finance_analysis.domain.calculation.composed_ratio.fold import line as _line
from finance_analysis.domain.calculation.coverage.covenant.profile import (
    named_variant,
    resolve_covenant,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    confirm_paid_interest,
    interest_choice,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import sums as _sums
from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    EvidenceBook,
    PeriodResult,
    TransformationStep,
    seal,
)
from finance_analysis.domain.calculation.plan.metric_contract import (
    implements,
)
from finance_analysis.domain.mapping import (
    aligned_keys,
    declared_concept,
)
from finance_analysis.domain.mapping import primaries as _primaries
from finance_analysis.domain.model_types import Composed, Side

_MISMATCH = MISMATCH

_REPORTED_READ = "dscr.reported"


# Договорный состав без имени варианта. interest_paid — отдельное понятие, не синоним interest.
_CORPORATE_PROFILE_INPUTS = (
    "ebitda",
    "cash_taxes",
    "capex",
    "operating_cash_flow",
    "interest",
    "interest_paid",
    "principal",
)


@implements(
    "dscr",
    "dscr.corporate_covenant",
    profile_inputs=_CORPORATE_PROFILE_INPUTS,
    mode="dynamic",
    reason="состав заменяет профиль",
    implementation_version="dscr.corporate_covenant@1",
    profile_field="dscr_definition",
    unnamed_profile=True,
)
def covenant_dscr(
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    default: Composed,
    concepts: frozenset[str],
    money: frozenset[str],
    profile: dict | None = None,
    profile_ref: str | None = None,
    sign_convention: str = "outflow_negative",
    marker_class: str | None = None,
    absent: frozenset[str] = frozenset(),
    interest_order: dict | None = None,
    row_fallbacks: dict | None = None,
    composed: dict[str, Composed] | None = None,
    aggregations: Mapping[str, str] | None = None,
    plan: Any | None = None,
    outflows: frozenset[str] | None = None,
    slots: tuple | None = None,
) -> dict:
    definition, source, ref, notes = resolve_covenant(
        profile, profile_ref, default, concepts=concepts, money=money, composed=composed
    )
    order_name = named_variant(profile) if source == "profile" else None
    orders = interest_order or {}
    order = orders.get(order_name or "corporate_covenant", ())
    if not order:
        order = orders.get("corporate_covenant", ())
    if plan is not None:
        definition, notes, bindings = _apply_plan(
            definition, notes, plan, bindings, slots
        )
    else:
        primaries = _primaries(bindings, absent)
        injected = confirm_paid_interest(primaries, bindings, absent)
        definition, fallback = _swap_interest(
            definition,
            primaries,
            order,
            row_fallbacks=row_fallbacks,
        )
        if injected is not None:
            bindings = [*bindings, injected]
        if fallback:
            notes = [*notes, fallback]
    result = composed_ratio(
        "dscr",
        definition,
        facts=facts,
        bindings=bindings,
        periods=periods,
        sign_convention=sign_convention,
        marker_class=marker_class,
        absent=absent,
        profile=profile,
        aggregations=aggregations,
        plan=plan,
        outflows=outflows,
        slots=slots,
    )
    if source == "default" and result["status"] == "succeeded":
        notes = [*notes, *_mismatch(result["rows"], facts, bindings, periods, absent)]
    return {
        **result,
        "warnings": _join_warnings(notes, result["warnings"]),
        "definition_source": source,
        "definition_ref": ref,
    }


def _join_warnings(notes: list, warnings: list) -> list:
    """Заметка _apply_plan и тот же текст со слота остаются одной строкой.

    Сначала заметки ковенанта, затем новые. Форма строки — code и params.
    https://www.w3.org/TR/prov-dm/#term-Plan
    """

    joined = list(notes)
    for item in warnings:
        if any(
            kept.get("code") == item.get("code")
            and kept.get("params") == item.get("params")
            for kept in joined
        ):
            continue
        joined.append(item)
    return joined


# Состав каталога dscr.ocf_covenant. interest_paid — запасной вход по interest_order, а не синоним interest: это разные понятия.
OCF_COVENANT_INPUTS = ("operating_cash_flow", "interest", "capex", "principal")


OCF_COVENANT_OPTIONAL = ("interest_paid",)


# resolve_covenant может подставить договор с понятиями корпоративного состава.
OCF_COVENANT_PROFILE = ("ebitda", "cash_taxes")


@implements(
    "dscr",
    "dscr.ocf_covenant",
    implementation_version="dscr.ocf_covenant@1",
    inputs=OCF_COVENANT_INPUTS,
    optional_inputs=OCF_COVENANT_OPTIONAL,
    profile_inputs=OCF_COVENANT_PROFILE,
    profile_field="dscr_definition",
    unnamed_profile=True,
)
def dscr_ocf_covenant(
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    default: Composed,
    concepts: frozenset[str],
    money: frozenset[str],
    profile: dict | None = None,
    profile_ref: str | None = None,
    sign_convention: str = "outflow_negative",
    marker_class: str | None = None,
    absent: frozenset[str] = frozenset(),
    interest_order: dict | None = None,
    row_fallbacks: dict | None = None,
    composed: dict[str, Composed] | None = None,
    aggregations: Mapping[str, str] | None = None,
    plan: Any | None = None,
    outflows: frozenset[str] | None = None,
    slots: tuple | None = None,
) -> dict:
    """OCF-ковенант по составу каталога. Нет входов состава — метрика не считается, CFADS не подставляется."""

    # Слоты уже выбраны. bindings_for_plan снова читал бы план.
    # https://www.w3.org/TR/prov-dm/#term-Plan
    if plan is not None and slots is None:
        from finance_analysis.domain.calculation.plan.resolved_plan import (
            bindings_for_plan,
        )

        bindings = list(bindings_for_plan(bindings, plan))
    return covenant_dscr(
        facts=facts,
        bindings=bindings,
        periods=periods,
        default=default,
        concepts=concepts,
        money=money,
        profile=profile,
        profile_ref=profile_ref,
        sign_convention=sign_convention,
        marker_class=marker_class,
        absent=absent,
        interest_order=interest_order,
        row_fallbacks=row_fallbacks,
        composed=composed,
        aggregations=aggregations,
        plan=plan,
        outflows=outflows,
        slots=slots,
    )


def _book_dscr_rows(
    facts, book, periods, reader: EvidenceBook | None = None
) -> list[dict]:
    aligned = aligned_keys(periods)
    cached = _sums(
        facts,
        book,
        aligned,
        periods,
        book=reader,
        concept="dscr" if reader is not None else None,
    )
    rows = []
    for period in periods:
        own = (period.get("axis_id"), period.get("period_id"))
        number = cached.get(aligned.get(own, own))
        if number is None:
            continue
        rows.append(
            _line(
                "dscr",
                period,
                number,
                "computed",
                "reported",
                ["dscr"],
                None,
                variant="reported",
            )
        )
    return rows


def _scale_key(axis, period, aligned: dict) -> tuple:
    own = (axis, period)
    return aligned.get(own, own)


def _publication_periods(
    rows: list[dict], reader: EvidenceBook, aligned: dict, row_key
) -> tuple[PeriodResult, ...]:
    """Чтение ячейки и публикация её числа. Деления здесь нет."""

    built = []
    observations = reader.observations or []
    for row in rows:
        key = _scale_key(row.get("axis_id"), row.get("period_id"), aligned)
        matched = [
            item
            for item in observations
            if item.considered in {None, "value"}
            and _scale_key(item.axis_id, item.period_id, aligned) == key
        ]
        refs = tuple(
            f"cell:{item.cell_id}"
            if item.cell_id
            else f"fact:{item.axis_id}:{item.period_id}"
            for item in matched
        )
        value = row.get("value")
        built.append(
            PeriodResult(
                axis_id=None if row.get("axis_id") is None else str(row.get("axis_id")),
                period_id=None
                if row.get("period_id") is None
                else str(row.get("period_id")),
                status="published",
                reason="reported",
                value=value if isinstance(value, Decimal) else None,
                numerator=None,
                denominator=None,
                steps=(
                    TransformationStep(
                        step_id=1,
                        operation="publication",
                        input_refs=refs,
                        output_value=value if isinstance(value, Decimal) else None,
                        parameters=MappingProxyType({"row_key": row_key}),
                    ),
                ),
            )
        )
    return tuple(built)


def _publish_reported_read(
    collect: list,
    attempt_evidence,
    reader: EvidenceBook,
    rows: list[dict],
    periods: list[dict],
    row_key,
) -> None:
    """Отдельная улика опубликованного числа. След попытки не переписывается."""

    ref = None if row_key is None else MappingProxyType({"row_key": str(row_key)})
    publication = seal(
        replace(
            reader.freeze(
                "published",
                _REPORTED_READ,
                calculation_origin="reported",
                definition_source="reported",
                definition_ref=ref,
            ),
            sums_additions=0,
            fact_uses=(),
            period_results=_publication_periods(
                rows, reader, aligned_keys(periods), row_key
            ),
        )
    )
    if attempt_evidence is not None:
        for index, item in enumerate(collect):
            if item is attempt_evidence:
                collect[index] = replace(
                    attempt_evidence, published_read=publication.implementation
                )
                break
    collect.append(publication)


def reported_book_dscr(
    attempt: dict,
    *,
    variant: str,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    absent: frozenset[str],
    plan: Any | None = None,
    collect: list | None = None,
    attempt_evidence=None,
    sign_convention: str = "outflow_negative",
    marker_class: str | None = None,
    explicit_phases: bool = False,
) -> dict:
    """Строка книги только у пустого результата со статусом missing_input или needs_input.

    Число формулы и любой другой статус, включая scale_unconfirmed и basis_mismatch,
    возвращаются как есть. Отказ не закрывается другим определением
    (https://arxiv.org/abs/1705.08500). Кэш строки читается через план:
    понятие, которое план уже разобрал, не сканируется второй раз.
    Опубликованное число — чтение ячейки, не частное. Его улика отдельно от попытки,
    а попытка хранит ссылку на это чтение.
    """

    if any(row.get("value") is not None for row in attempt.get("rows") or []):
        return attempt
    if attempt.get("status") not in {"missing_input", "needs_input"}:
        return attempt
    from finance_analysis.domain.calculation.plan.resolved_plan import bindings_for_plan

    book = _primaries(list(bindings_for_plan(bindings, plan)), absent).get("dscr")
    if book is None:
        return attempt
    reader = None
    if collect is not None:
        reader = EvidenceBook(
            metric="dscr",
            sign_convention=sign_convention,
            marker_class=marker_class,
            explicit_phases=explicit_phases,
            plan_content_sha256=(
                getattr(plan, "content_sha256", None) if plan is not None else None
            ),
            semantic_model_version=getattr(plan, "semantic_model_version", None)
            if plan is not None
            else None,
        )
    reported = _book_dscr_rows(facts, book, periods, reader)
    if not reported:
        return attempt
    if collect is not None and reader is not None:
        _publish_reported_read(
            collect, attempt_evidence, reader, reported, periods, book.get("row_key")
        )
    missing = [str(name) for name in attempt.get("missing_inputs") or [] if name]
    names = ", ".join(missing) if missing else "входы"
    return {
        "metric": "dscr",
        "rows": reported,
        "needs_input": attempt.get("needs_input") or [],
        "warnings": [
            {
                "code": "dscr_reported",
                "params": {
                    "variant": variant,
                    "inputs": missing,
                    "message": (
                        f"Вариант {variant} не посчитан: не хватает {names}. "
                        "Показан DSCR строки книги с пометкой reported."
                    ),
                },
            },
            *(attempt.get("warnings") or []),
        ],
        "status": "succeeded",
        "definition_source": "reported",
        "definition_ref": book.get("row_key"),
        "missing_inputs": missing,
    }


def _apply_plan(
    definition: Composed, notes: list, plan: Any, bindings: list[dict], slots=None
):
    """Подмена процентов и строка 4123 уже записаны в плане.

    На связанном пути слот уже выбрал замену. ``plan.fallbacks`` снова не читается.
    https://www.w3.org/TR/prov-dm/#term-Plan
    """

    if slots is not None:
        interest = next((slot for slot in slots if slot.slot_id == "interest"), None)
        chosen = (
            interest.resolved_terms[0]
            if interest is not None and interest.resolved_terms
            else None
        )
        code = None if interest is None else interest.warning_code
        # interest_paid может лежать на input:interest_paid, не только на слоте interest.
        # Ключи проверяет то же восстановление, что и покрытие. plan.inputs здесь не читается.
        # https://www.w3.org/TR/prov-dm/#term-Plan
        paid = _paid_from_slot(slots, bindings)
    else:
        interest = None
        fallback = next(
            (item for item in plan.fallbacks if item.replaced == "interest"), None
        )
        chosen = None if fallback is None else fallback.chosen
        code = None if fallback is None else fallback.warning_code
        paid = next(
            (item for item in plan.inputs if item.concept == "interest_paid"), None
        )
    if chosen is not None and chosen != "interest":
        definition = _rename(definition, chosen)
        warning = None
        if slots is not None:
            # Текст предупреждения уже на слоте. plan.warnings здесь не читается.
            # https://www.w3.org/TR/prov-dm/#term-Plan
            params = None if interest is None else interest.warning_params
            if code and params is not None:
                warning = {"code": code, "params": dict(params)}
        elif code:
            warning = next(
                (item.as_dict() for item in plan.warnings if item.code == code), None
            )
        if warning:
            notes = [*notes, warning]
    if paid is not None and not any(
        declared_concept(row) == "interest_paid" and row.get("is_primary")
        for row in bindings
    ):
        source = _row_for(bindings, paid)
        if source is not None and declared_concept(source) != "interest_paid":
            bindings = [
                *bindings,
                {**source, "effective_concept": "interest_paid", "is_primary": True},
            ]
    return definition, notes, bindings


def _rename(formula: Composed, chosen: str) -> Composed:
    def replace(side: Side) -> Side:
        return Side(
            tuple(chosen if name == "interest" else name for name in side.plus),
            tuple(chosen if name == "interest" else name for name in side.minus),
        )

    terms = frozenset(
        chosen if name == "interest" else name for name in formula.payment_terms
    )
    return Composed(
        replace(formula.numerator), replace(formula.denominator), formula.window, terms
    )


def _paid_from_slot(slots, bindings):
    from types import SimpleNamespace

    from finance_analysis.domain.calculation.coverage.engine.metrics import (
        rows_from_slots as _rows_from_slots,
    )

    paid = tuple(
        SimpleNamespace(
            term_rows=tuple(row for row in slot.term_rows if row[0] == "interest_paid")
        )
        for slot in slots
        if any(row[0] == "interest_paid" for row in slot.term_rows)
    )
    if not paid:
        return None
    source = _rows_from_slots(paid, bindings)["interest_paid"]
    return SimpleNamespace(
        binding_key=source.get("binding_key"), row_key=source.get("row_key")
    )


def _row_for(bindings: list[dict], item: Any) -> dict | None:
    from finance_analysis.domain.calculation.plan.resolved_plan import recover_row

    found = recover_row(bindings, item)
    return found if isinstance(found, dict) else None


def _swap_interest(
    formula: Composed,
    primaries: dict,
    order: tuple[str, ...] | list[str],
    *,
    row_fallbacks: dict | None = None,
) -> tuple[Composed, dict | None]:
    """Подменяет начисленные проценты следующим именем порядка, если основной строки нет."""

    names = (
        *formula.numerator.plus,
        *formula.numerator.minus,
        *formula.denominator.plus,
        *formula.denominator.minus,
    )
    if "interest" not in names or not order:
        return formula, None
    chosen, warning = interest_choice(primaries, order, row_fallbacks=row_fallbacks)
    if chosen is None or chosen == "interest":
        return formula, None

    def replace(side: Side) -> Side:
        return Side(
            tuple(chosen if name == "interest" else name for name in side.plus),
            tuple(chosen if name == "interest" else name for name in side.minus),
        )

    terms = frozenset(
        chosen if name == "interest" else name for name in formula.payment_terms
    )
    return Composed(
        replace(formula.numerator), replace(formula.denominator), formula.window, terms
    ), warning


def _mismatch(rows, facts, bindings, periods, absent) -> list[dict]:
    primaries = _primaries(bindings, absent)
    book = primaries.get("dscr_covenant")
    if book is None:
        return []
    aligned = aligned_keys(periods)
    cached = _sums(facts, book, aligned, periods)
    for row in rows:
        if row.get("value") is None:
            continue
        key = aligned.get(
            (row["axis_id"], row["period_id"]), (row["axis_id"], row["period_id"])
        )
        other = cached.get(key)
        if other is None or abs(Decimal(row["value"]) - other) <= _MISMATCH:
            continue
        return [
            {
                "code": "covenant_definition_mismatch",
                "params": {
                    "metric": "dscr",
                    "period_id": row["period_id"],
                    "fas": str(row["value"]),
                    "model": str(other),
                },
            }
        ]
    return []
