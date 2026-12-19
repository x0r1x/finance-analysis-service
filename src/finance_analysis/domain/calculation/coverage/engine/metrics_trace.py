"""metrics trace."""

from __future__ import annotations

from datetime import (
    date,
    timedelta,
)
from types import MappingProxyType

from finance_analysis.domain.calculation.coverage.engine.window import (
    WINDOW_MONTHS,
    add_months,
)
from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    BasisSide,
    CalculationOutcome,
    EvidenceBook,
    FactUse,
    PeriodResult,
    TransformationStep,
    definition_fields,
)
from finance_analysis.domain.mapping import aligned_keys
from finance_analysis.domain.mapping import scale_policy as _scale_policy
from finance_analysis.domain.periods import basis_of

from .metrics_sums import note as _note
from .metrics_sums import sums as _sums

_TRACE_METRICS = {"dscr", "icr", "icr_ebit"}


def _registered_version(metric: str, formula: str) -> str:
    """Версия берётся из ``@implements``. Второй карты здесь нет."""

    from finance_analysis.domain.calculation.plan.metric_contract import REGISTRY

    return REGISTRY[(metric, formula)].implementation_version


def _step(steps: list, operation: str, refs, output, **parameters) -> None:
    steps.append(
        TransformationStep(
            step_id=len(steps) + 1,
            operation=operation,
            input_refs=tuple(refs),
            output_value=output,
            parameters=MappingProxyType(parameters),
        )
    )


step = _step


def _finish(book: EvidenceBook | None, result: dict) -> CalculationOutcome:
    if book is None:
        return CalculationOutcome(result, None)
    return _seal(book, result)


def _remember(
    book: EvidenceBook | None,
    period: dict,
    status: str,
    reason: str | None,
    steps,
    value=None,
    numerator=None,
    denominator=None,
    window_periods=(),
    window_missing=(),
    missing_concepts=(),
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
            window_periods=tuple(window_periods),
            window_missing=tuple(window_missing),
            missing_concepts=tuple(missing_concepts),
        )
    )


def _seal(book: EvidenceBook, result: dict) -> CalculationOutcome:
    if book.metric not in _TRACE_METRICS:
        return CalculationOutcome(result, None)
    status = result.get("status")
    if status in {"scale_unconfirmed", "basis_mismatch", "input_absent"}:
        execution = "refused"
    elif status in {"needs_input", "missing_input", "not_computed"}:
        execution = "not_run"
    else:
        execution = "succeeded"
    if not book.periods:
        for row in result.get("rows") or []:
            book.periods.append(
                PeriodResult(
                    axis_id=row.get("axis_id"),
                    period_id=row.get("period_id"),
                    status=str(row.get("status")),
                    reason=row.get("reason"),
                    value=row.get("value"),
                    numerator=None,
                    denominator=None,
                    steps=(),
                )
            )
    opened = () if book.opened_inputs is None else tuple(book.opened_inputs)
    # Использование — принятый факт. Наблюдение отказа (considered) в fact_uses не входит.
    # https://www.w3.org/TR/prov-dm/#term-Usage
    used: tuple[str, ...] = ()
    if book.opened_inputs is not None:
        used = tuple(
            dict.fromkeys(
                item.cell_id
                if item.cell_id
                else f"fact:{item.axis_id}:{item.period_id}"
                for item in book.fact_uses or ()
            )
        )
    return CalculationOutcome(
        result,
        book.freeze(
            execution,
            _registered_version(book.metric, book.metric),
            calculation_origin="calculated",
            actual_inputs=opened,
            actual_fact_uses=used,
            **definition_fields(book.bound_definition),
        ),
    )


def _exclusion(book: EvidenceBook | None, key) -> dict | None:
    if book is None:
        return None
    for item in book.notes or []:
        if item.get("key") == key and item.get("reason") == "previous_ytd_missing":
            return item
    return None


def _uses(book: EvidenceBook | None, concept: str | None, key, aligned: dict) -> tuple:
    if book is None or concept is None:
        return ()
    found = []
    for item in book.observations or []:
        if item.concept != concept:
            continue
        own = (item.axis_id, item.period_id)
        if aligned.get(own, own) == key:
            found.append(item)
    return tuple(found)


def _restate_step(steps: list, note: dict, refs=None) -> None:
    cells = tuple(note["current_cells"]) + tuple(note["previous_cells"])
    cited = tuple(refs) if refs else tuple(f"cell:{cell}" for cell in cells)
    _step(
        steps,
        "period_restatement",
        cited,
        note["difference"],
        current_cells=note["current_cells"],
        previous_cells=note["previous_cells"],
        current_raw=note["current_raw"],
        previous_raw=note["previous_raw"],
        current_effective=note["current_effective"],
        previous_effective=note["previous_effective"],
        difference=note["difference"],
        year=note["year"],
        reset_rule=note["reset_rule"],
        reason=note["reason"],
    )


restate_step = _restate_step


def _scale_steps(steps: list, uses) -> None:
    for item in uses:
        if item.effective_value == item.raw_value:
            continue
        ref = (
            f"cell:{item.cell_id}"
            if item.cell_id
            else f"fact:{item.axis_id}:{item.period_id}"
        )
        _step(
            steps,
            "scale_normalization",
            (ref,),
            item.effective_value,
            field=item.field,
            raw=item.raw_value,
        )


def _fact_ref(item) -> str:
    return (
        f"cell:{item.cell_id}"
        if item.cell_id
        else f"fact:{item.axis_id}:{item.period_id}"
    )


def _direct_inputs(steps, start: int, uses, source: tuple[str, ...]) -> tuple[str, ...]:
    """Шаг масштаба заменяет свою ячейку. Ячейка без шага остаётся входом."""

    changed = [
        _fact_ref(item) for item in uses if item.effective_value != item.raw_value
    ]
    produced = tuple(f"step:{item.step_id}" for item in steps[start:])
    if len(produced) != len(changed):
        return produced or source
    changed_set = set(changed)
    return produced + tuple(ref for ref in source if ref not in changed_set)


def _scale_index(steps) -> dict[str, str]:
    found: dict[str, str] = {}
    for item in steps:
        if item.operation != "scale_normalization" or not item.input_refs:
            continue
        found.setdefault(item.input_refs[0], f"step:{item.step_id}")
    return found


def _rewrite(refs, scale_of: dict[str, str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(scale_of.get(ref, ref) for ref in refs))


def _scale_missing(steps, observations) -> None:
    known = _scale_index(steps)
    pending = tuple(
        item
        for item in observations
        if item.effective_value != item.raw_value and _fact_ref(item) not in known
    )
    _scale_steps(steps, pending)


def _cell_observations(book, concept, cells) -> tuple:
    if book is None or concept is None or not cells:
        return ()
    wanted = {str(cell) for cell in cells}
    found = []
    seen = set()
    for item in book.observations or []:
        if (
            item.concept != concept
            or item.cell_id not in wanted
            or item.considered is not None
        ):
            continue
        ref = _fact_ref(item)
        if ref in seen:
            continue
        seen.add(ref)
        found.append(item)
    return tuple(found)


def _part_terminal(
    steps, book, concept, key, aligned, *, before=None, after=None, rule=None
) -> tuple[str, ...]:
    """Узел части: последний шаг, если значение изменилось, иначе исходные ссылки.

    Масштаб прошлого периода — свой узел в этом же графе. Чужой ``step_id`` не цитируется.
    """

    uses = _uses(book, concept, key, aligned)
    source = _origin_refs(book, concept, key)
    known = _scale_index(steps)
    pending = tuple(
        item
        for item in uses
        if item.effective_value != item.raw_value and _fact_ref(item) not in known
    )
    start = len(steps)
    _scale_steps(steps, pending)
    direct = _rewrite(
        _direct_inputs(steps, start, pending, source), _scale_index(steps)
    )
    note = _note(book, concept, key)
    if note is not None and note.get("reason") is None:
        _scale_missing(
            steps, _cell_observations(book, concept, note.get("previous_cells"))
        )
        previous = tuple(f"cell:{cell}" for cell in note.get("previous_cells") or ())
        cited = _rewrite((*direct, *previous), _scale_index(steps))
        _restate_step(steps, note, cited or direct)
        direct = (f"step:{steps[-1].step_id}",)
    if before is not None and after is not None and before != after:
        _step(
            steps,
            "sign_conversion",
            direct,
            after,
            before=before,
            after=after,
            rule=rule,
        )
        direct = (f"step:{steps[-1].step_id}",)
    return direct


def _bound_rows(primaries, names) -> dict:
    """Строки, которые формула имеет право прочитать. Чужое имя пропускается."""

    from finance_analysis.domain.calculation.plan.metric_contract import UndeclaredInput

    found = {}
    for name in names:
        if not isinstance(name, str):
            continue
        try:
            if name in primaries:
                found[name] = primaries[name]
        except UndeclaredInput:
            continue
    return found


def _consider(book, facts, named: dict, periods, check: str) -> None:
    """Факты, которые отказ прочитал до ряда. Использованием это не становится."""

    if book is None or not named:
        return
    if check == "basis":
        for concept, binding in named.items():
            basis, source = basis_of(binding)
            book.basis_sides.append(BasisSide(concept, basis, source))
    policy = _scale_policy(facts, list(named.values()))
    aligned = aligned_keys(periods) if periods else {}
    for concept, binding in named.items():
        _sums(
            facts,
            binding,
            aligned,
            None,
            book=book,
            concept=concept,
            scale_policy=policy,
            considered=check,
        )


def _adopt_side(book, period, aligned, names, keys, operand: str) -> None:
    if book is None or not names:
        return
    chosen = set(keys)
    roles = {name: operand for name in names}
    slots = tuple((operand, name, chosen) for name in names)
    _adopt(book, period, aligned, slots, _cell_roles(book, roles, chosen))


def _skipped_restatement(steps, book, note, aligned) -> None:
    """Пересчёт пропущенного периода цитирует масштаб, если значение уже умножено."""

    concept = note.get("concept")
    _scale_missing(steps, _uses(book, concept, note.get("key"), aligned))
    _scale_missing(steps, _cell_observations(book, concept, note.get("previous_cells")))
    current = tuple(f"cell:{cell}" for cell in note.get("current_cells") or ())
    previous = tuple(f"cell:{cell}" for cell in note.get("previous_cells") or ())
    cited = _rewrite((*current, *previous), _scale_index(steps))
    _restate_step(steps, note, cited or None)


def _denominator_names(denominator_name, fallback_parts) -> tuple[str, ...]:
    if fallback_parts is None:
        return (denominator_name,)
    return (fallback_parts[0], "principal")


def _period_steps(
    book, *, key, aligned, denominator_name, den, payment, sign_convention
):
    steps: list = []
    info = None if book is None else (book.fallback or {}).get(key)
    if info is not None:
        terminals: list[str] = []
        for part in info["parts"]:
            terminals.extend(
                _part_terminal(
                    steps,
                    book,
                    part["concept"],
                    key,
                    aligned,
                    before=part["before"],
                    after=part["after"],
                    rule=sign_convention,
                )
            )
        _step(steps, "denominator_assembly", tuple(terminals), info["assembled"])
        if payment != info["assembled"]:
            _step(
                steps,
                "sign_conversion",
                (f"step:{steps[-1].step_id}",),
                payment,
                before=info["assembled"],
                after=payment,
                rule=sign_convention,
            )
        return steps
    direct = _part_terminal(steps, book, denominator_name, key, aligned)
    if len(direct) != 1:
        _step(steps, "aggregation", direct, den, side="denominator")
        direct = (f"step:{steps[-1].step_id}",)
    if payment != den:
        _step(
            steps,
            "sign_conversion",
            direct,
            payment,
            before=den,
            after=payment,
            rule=sign_convention,
        )
    return steps


def _origin_refs(book, concept, key) -> tuple[str, ...]:
    if book is None or concept is None:
        return ()
    origin = (book.origins or {}).get(concept, {}).get(key) or {}
    return tuple(origin.get("refs") or ())


origin_refs = _origin_refs


def _numerator_steps(steps, book, concept, key, aligned, value) -> None:
    direct = _part_terminal(steps, book, concept, key, aligned)
    if len(direct) > 1:
        _step(steps, "numerator_assembly", direct, value, side="numerator")


def _cell_roles(book, roles: dict[str, str], keys) -> dict[tuple[str, str], str]:
    found: dict[tuple[str, str], str] = {}
    if book is None:
        return found
    for concept, operand in roles.items():
        for key in keys:
            note = _note(book, concept, key)
            if note is None:
                continue
            cells = tuple(note.get("current_cells") or ()) + tuple(
                note.get("previous_cells") or ()
            )
            for cell in cells:
                found[(concept, cell)] = operand
    return found


def _adopt(book, period, aligned, slots, extra_cells) -> None:
    if book is None:
        return
    result_axis = period.get("axis_id")
    result_period = period.get("period_id")
    taken = set()
    for obs in book.observations or []:
        own = (obs.axis_id, obs.period_id)
        key = aligned.get(own, own)
        operand = extra_cells.get((obs.concept, obs.cell_id))
        if operand is None:
            for role, concept, keys in slots:
                if obs.concept == concept and key in keys:
                    operand = role
                    break
        if operand is None:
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
                result_period_id=None if result_period is None else str(result_period),
                operand=operand,
                binding_key=obs.binding_key,
            )
        )


adopt = _adopt


def _window_gap(ordered, period) -> tuple[tuple[str, ...], tuple[str, ...]]:
    end = period.get("period_end")
    if not isinstance(end, date):
        return (), ()
    start = add_months(end + timedelta(days=1), -WINDOW_MONTHS)
    found = [
        item
        for item in ordered
        if item.get("period_start")
        and item.get("period_end")
        and item["period_start"] >= start
        and item["period_end"] <= end
    ]
    missing = []
    cursor = start
    for item in found:
        if item["period_start"] != cursor:
            missing.append(cursor.isoformat())
        cursor = item["period_end"] + timedelta(days=1)
    if cursor <= end:
        missing.append(cursor.isoformat())
    return tuple(item["period_id"] for item in found), tuple(missing)


TRACE_METRICS = _TRACE_METRICS

adopt = _adopt

adopt_side = _adopt_side

bound_rows = _bound_rows

cell_observations = _cell_observations

cell_roles = _cell_roles

consider = _consider

denominator_names = _denominator_names

direct_inputs = _direct_inputs

exclusion = _exclusion

fact_ref = _fact_ref

finish = _finish

numerator_steps = _numerator_steps

origin_refs = _origin_refs

part_terminal = _part_terminal

period_steps = _period_steps

registered_version = _registered_version

remember = _remember

restate_step = _restate_step

rewrite = _rewrite

scale_index = _scale_index

scale_missing = _scale_missing

scale_steps = _scale_steps

seal = _seal

skipped_restatement = _skipped_restatement

step = _step

uses = _uses

window_gap = _window_gap
