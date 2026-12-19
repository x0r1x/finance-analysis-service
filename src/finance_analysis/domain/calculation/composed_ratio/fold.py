"""Свёртка стороны и ссылки на факты."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal

from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    grain_months,
)
from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    window as _window,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import note as _note
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    origin_refs as _origin_refs,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    restate_step as _restate_step,
)
from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    FactUse,
    PeriodResult,
    TransformationStep,
)
from finance_analysis.domain.mapping import flow_basis as _flow_basis
from finance_analysis.domain.mapping.rows.fact_reading import payment as _payment
from finance_analysis.domain.model_types import Composed, Side

_KNOWN_FOLDS = frozenset({"sum", "last", "average", "none"})

STATEMENT_TRACE_METRICS = frozenset({"net_margin", "operating_margin", "quick_ratio"})


def _term_fold(
    name: str, aggregations: Mapping[str, str] | None, default: str
) -> str | None:
    if aggregations is None:
        return default
    fold = aggregations.get(name)
    if fold not in _KNOWN_FOLDS:
        return None
    return fold


term_fold = _term_fold


def _all_last(
    names: tuple[str, ...], aggregations: Mapping[str, str] | None, default: str
) -> bool:
    return bool(names) and all(
        _term_fold(name, aggregations, default) == "last" for name in names
    )


all_last = _all_last


def _series_present(keys, series: dict, names: tuple[str, ...]) -> bool:
    return any(key in (series.get(name) or {}) for name in names for key in keys)


series_present = _series_present


def _fold_side(
    keys,
    series: dict,
    side: Side,
    *,
    aggregations: Mapping[str, str] | None,
    default: str,
    pay_plus: bool,
    pay_names: frozenset[str],
    pay_terms: frozenset[str],
    convention: str,
    basis: dict,
    period: dict,
    periods: list[dict],
    aligned: dict,
    opening_end: date | None = None,
    opening_values: tuple[dict[tuple, Decimal], list[dict]] | None = None,
    terms: list[dict[str, str | int | Decimal]] | None = None,
) -> tuple[Decimal | None, str | None, tuple[tuple[str, tuple], ...]]:
    """Остаток берётся на дату или на обе границы оборота. Поток собирается за окно."""

    total = Decimal(0)
    used: list[tuple[str, tuple]] = []
    for name, sign, forced_pay in (
        *((item, 1, False) for item in side.plus),
        *((item, -1, True) for item in side.minus),
    ):
        fold = (
            "last"
            if opening_end is not None and aggregations is None
            else _term_fold(name, aggregations, default)
        )
        if fold is None:
            return None, "aggregation_unknown", ()
        if fold == "last":
            values = series.get(name) or {}
            value, problem, key = _stock_choice(period, periods, aligned, values)
            if problem:
                return None, problem, ()
            if opening_end is not None:
                before, problem, opening_key = _stock_choice(
                    period, periods, aligned, values, as_of=opening_end
                )
                if problem:
                    return None, problem, ()
                if before is None and value is not None and opening_values:
                    fallback_values, fallback_periods = opening_values
                    before, problem, opening_key = _stock_choice(
                        period,
                        fallback_periods,
                        aligned,
                        fallback_values,
                        as_of=opening_end,
                    )
                    if problem:
                        return None, problem, ()
                if before is None or value is None or opening_key is None:
                    return None, "stock_boundaries_absent", ()
                value = (before + value) / 2
                used.append((name, opening_key))
            if value is None or key is None:
                return None, None, ()
            used.append((name, key))
        else:
            pay = forced_pay or pay_plus or name in pay_names or name in pay_terms
            chosen, problem = _chosen_keys(keys, name, basis, aggregations)
            if problem:
                return None, problem, ()
            value, problem = _part(
                keys, series, name, convention, pay, basis, aggregations
            )
            if problem:
                return None, problem, ()
            if value is None:
                return None, None, ()
            used.extend((name, key) for key in chosen or ())
        total += sign * value
        if terms is not None:
            terms.append({"concept": name, "coefficient": sign, "value": value})
    return total, None, tuple(used)


fold_side = _fold_side


def _rolls(primaries: dict, formula: Composed) -> bool:
    """Числитель `ltm` и знаменатель за период: знаменатель собирается окном LTM.

    Привязка строк не меняется. Окно уже заданное как LTM здесь не подменяется.
    """

    numerator = [*formula.numerator.plus, *formula.numerator.minus]
    denominator = [*formula.denominator.plus, *formula.denominator.minus]
    if not numerator or not denominator:
        return False
    if any(_flow_basis(primaries[name]) != "ltm" for name in numerator):
        return False
    return all(_flow_basis(primaries[name]) == "period" for name in denominator)


rolls = _rolls


def _span(window: str, ordered: list[dict], period: dict, aligned: dict, axis: str):
    own = aligned.get((axis, period["period_id"]), (axis, period["period_id"]))
    if window == "period":
        return [own], [period["period_id"]], None
    months = grain_months(period.get("grain"))
    if months is not None and months >= 12:
        return [own], [period["period_id"]], None
    if months is None:
        return None, None, "grain_unknown"
    span = _window(ordered, period, "lookback")
    if span is None:
        return None, None, "partial_window"
    keys = [
        aligned.get((axis, item["period_id"]), (axis, item["period_id"]))
        for item in span
    ]
    return keys, [item["period_id"] for item in span], None


span = _span


def _stock_choice(
    period: dict,
    periods: list[dict],
    aligned: dict,
    values: dict,
    *,
    as_of: date | None = None,
) -> tuple[Decimal | None, str | None, tuple | None]:
    """Остаток на дату конца периода, без зависимости от порядка списка.

    Сначала берётся остаток той же оси. Если его нет, берётся единственный
    остаток той же зернистости. Несколько таких остатков не выбираются молча:
    метод возвращает причину `ambiguous_stock`. Ось без своей даты остаток не отдаёт.
    """

    axis = period["axis_id"]
    own = aligned.get((axis, period["period_id"]), (axis, period["period_id"]))
    if as_of is None and own in values:
        return values[own], None, own
    end = as_of or period.get("period_end")
    if end is None:
        return None, None, None
    seen: dict[tuple, dict] = {}
    for item in periods:
        if item.get("period_end") != end:
            continue
        key = aligned.get(
            (item["axis_id"], item["period_id"]), (item["axis_id"], item["period_id"])
        )
        if key in values:
            seen[key] = item
    if not seen:
        return None, None, None
    same_axis = {key: item for key, item in seen.items() if item.get("axis_id") == axis}
    grain = period.get("grain")
    pool = same_axis or (
        {
            key: item
            for key, item in seen.items()
            if grain and item.get("grain") == grain
        }
        if grain
        else {}
    )
    if len(pool) == 1:
        chosen = next(iter(pool))
        return values[chosen], None, chosen
    if len(pool) > 1:
        return None, "ambiguous_stock", None
    return None, None, None


stock_choice = _stock_choice


def _stock_numerator(
    period: dict, periods: list[dict], aligned: dict, series: dict, side: Side
) -> tuple[Decimal | None, str | None]:
    """Сумма остатков на одну дату. Пропуск слагаемого нулём не становится."""

    total = Decimal(0)
    for name, sign in (
        *((item, 1) for item in side.plus),
        *((item, -1) for item in side.minus),
    ):
        value, problem, _key = _stock_choice(
            period, periods, aligned, series.get(name) or {}
        )
        if problem:
            return None, problem
        if value is None:
            return None, None
        total += sign * value
    return total, None


def _total(
    keys,
    series: dict,
    side: Side,
    convention: str,
    *,
    pay_plus: bool,
    basis: dict | None = None,
    pay_names: frozenset[str] = frozenset(),
    aggregations: Mapping[str, str] | None = None,
) -> tuple[Decimal | None, str | None]:
    total = Decimal(0)
    for name in side.plus:
        part, problem = _part(
            keys,
            series,
            name,
            convention,
            pay_plus or name in pay_names,
            basis,
            aggregations,
        )
        if problem:
            return None, problem
        if part is None:
            return None, None
        total += part
    for name in side.minus:
        part, problem = _part(keys, series, name, convention, True, basis, aggregations)
        if problem:
            return None, problem
        if part is None:
            return None, None
        total -= part
    return total, None


def _chosen_keys(
    keys, name: str, basis: dict | None, aggregations: Mapping[str, str] | None
):
    """Ключи окна, которые входят в свёртку. `average` и `none` на нескольких ключах не сворачиваются."""

    fold = None if not aggregations else aggregations.get(name)
    if fold == "average" and len(keys) > 1:
        return None, "not_folded"
    if keys and ((basis and basis.get(name) == "ltm") or fold == "last"):
        return keys[-1:], None
    if fold == "none" and len(keys) > 1:
        return None, "not_folded"
    return list(keys), None


chosen_keys = _chosen_keys


def _missing_ytd_steps(
    book, keys, concepts, basis, aggregations
) -> list[TransformationStep]:
    steps: list[TransformationStep] = []
    for concept in concepts:
        chosen, _ = _chosen_keys(keys, concept, basis, aggregations)
        for key in chosen or ():
            note = _note(book, concept, key)
            if note is not None and note["reason"] == "previous_ytd_missing":
                _restate_step(steps, note, _origin_refs(book, concept, key))
    return steps


missing_ytd_steps = _missing_ytd_steps


def _assembly_refs(
    steps: list[TransformationStep],
    book,
    period: dict,
    aligned: dict,
    used: tuple[tuple[str, tuple], ...],
    operand: str,
    *,
    binding_key: str | None = None,
    binding_by_key: dict | None = None,
    key_alias: dict | None = None,
) -> tuple[str, ...]:
    if book is None:
        return ()
    if book.metric not in STATEMENT_TRACE_METRICS:
        sources = list(used)
        for concept, key in used:
            wanted = key_alias.get(key, key) if key_alias else key
            note = _note(book, concept, wanted)
            previous = (
                None
                if note is None or note.get("reason") is not None
                else note.get("previous_key")
            )
            if previous is not None:
                sources.append((concept, previous))
        _cite_used(
            book,
            period,
            aligned,
            tuple(sources),
            operand,
            binding_key=binding_key,
            binding_by_key=binding_by_key,
            key_alias=key_alias,
        )
        return _operand_refs(book, period, operand)

    refs: list[object] = []
    sources = list(used)
    for concept, key in used:
        current_refs = _origin_refs(book, concept, key)
        note = _note(book, concept, key)
        if note is None or note["reason"] is not None:
            refs.extend(current_refs)
            continue
        previous = note["previous_key"]
        sources.append((concept, previous))
        previous_refs = _origin_refs(book, concept, previous)
        _restate_step(steps, note, (*current_refs, *previous_refs))
        refs.append(f"step:{steps[-1].step_id}")
    _cite_used(
        book,
        period,
        aligned,
        tuple(sources),
        operand,
        binding_key=binding_key,
        binding_by_key=binding_by_key,
    )
    return tuple(dict.fromkeys(refs))


assembly_refs = _assembly_refs


def _cite_used(
    book,
    period: dict,
    aligned: dict,
    used: tuple[tuple[str, tuple], ...],
    operand: str,
    *,
    binding_key: str | None = None,
    binding_by_key: dict | None = None,
    key_alias: dict | None = None,
) -> None:
    if book is None:
        return
    result_axis = period.get("axis_id")
    result_period = period.get("period_id")
    taken = set()
    for concept, key in used:
        owner = (
            binding_by_key[key]
            if binding_by_key is not None and key in binding_by_key
            else binding_key
        )
        wanted = key_alias.get(key, key) if key_alias else key
        for obs in book.observations or []:
            if obs.concept != concept or (
                owner is not None and obs.binding_key != owner
            ):
                continue
            own = (obs.axis_id, obs.period_id)
            if aligned.get(own, own) != wanted:
                continue
            identity = (
                obs.cell_id,
                obs.concept,
                obs.axis_id,
                obs.period_id,
                result_period,
                operand,
            )
            if identity in taken:
                continue
            taken.add(identity)
            book.fact_uses.append(
                FactUse(
                    concept=obs.concept,
                    cell_id=obs.cell_id,
                    axis_id=obs.axis_id,
                    period_id=obs.period_id,
                    timeline_id=obs.timeline_id,
                    period_index=obs.period_index,
                    field=obs.field,
                    sheet=obs.sheet,
                    raw_value=obs.raw_value,
                    effective_value=obs.effective_value,
                    scale_factor=obs.scale_factor,
                    scale_policy=obs.scale_policy,
                    scale_applied=obs.scale_applied,
                    normalization_source=obs.normalization_source,
                    result_axis_id=None if result_axis is None else str(result_axis),
                    result_period_id=None
                    if result_period is None
                    else str(result_period),
                    operand=operand,
                    binding_key=obs.binding_key,
                )
            )


cite_used = _cite_used


def _operand_refs(book, period: dict, operand: str) -> tuple[str, ...]:
    if book is None:
        return ()
    period_id = (
        None if period.get("period_id") is None else str(period.get("period_id"))
    )
    axis_id = None if period.get("axis_id") is None else str(period.get("axis_id"))
    refs = []
    for item in book.fact_uses or []:
        if (
            item.result_axis_id != axis_id
            or item.result_period_id != period_id
            or item.operand != operand
        ):
            continue
        refs.append(
            f"cell:{item.cell_id}"
            if item.cell_id
            else f"fact:{item.axis_id}:{item.period_id}"
        )
    return tuple(refs)


operand_refs = _operand_refs


def _record_period(
    book, period, status, reason, value, numerator, denominator, steps, window
) -> None:
    if book is None:
        return
    book.periods.append(
        PeriodResult(
            axis_id=period.get("axis_id"),
            period_id=period.get("period_id"),
            status=status,
            reason=reason,
            value=value,
            numerator=numerator,
            denominator=denominator,
            steps=tuple(steps),
            window_periods=tuple(window or ()),
        )
    )


record_period = _record_period


def _part(
    keys,
    series: dict,
    name: str,
    convention: str,
    pay: bool,
    basis: dict | None = None,
    aggregations: Mapping[str, str] | None = None,
) -> tuple[Decimal | None, str | None]:
    """Складывает окно. `ltm` и `last` берутся на конец. `none` и `average` не сворачиваются."""

    chosen, problem = _chosen_keys(keys, name, basis, aggregations)
    if problem:
        return None, problem
    assert chosen is not None
    total = Decimal(0)
    for key in chosen:
        if key not in series[name]:
            return None, None
        value = series[name][key]
        total += _payment(value, convention) if pay else value
    return total, None


part = _part


def _refused(
    metric: str, periods: list[dict], status: str, message: str, inputs: list[str]
) -> dict:
    """Явный статус вместо числа, когда основания или масштаб нельзя свести."""

    period = periods[0] if periods else None
    if period is None:
        row = {
            "metric": metric,
            "axis_id": None,
            "period_id": None,
            "value": None,
            "status": status,
            "reason": status,
            "message": message,
            "inputs": inputs,
        }
    else:
        row = _line(metric, period, None, status, status, inputs, None, message=message)
    return {
        "metric": metric,
        "rows": [row],
        "needs_input": [],
        "warnings": [],
        "status": status,
        "message": message,
    }


refused = _refused


def _line(
    metric,
    period,
    value,
    status,
    reason,
    inputs,
    window,
    message: str | None = None,
    **extra,
) -> dict:
    row = {
        "metric": metric,
        "axis_id": period["axis_id"],
        "period_id": period["period_id"],
        "period_key_base": period.get("period_key_base"),
        "period_marker": period.get("period_marker"),
        "value": value,
        "status": status,
        "reason": reason,
        "inputs": inputs,
        "window": window,
    }
    if message:
        row["message"] = message
    row.update(extra)
    return row


line = _line
