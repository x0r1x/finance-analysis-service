"""debt disclosure."""

from __future__ import annotations

from collections import defaultdict

from finance_analysis.domain.mapping import (
    HUMAN_SOURCES,
    declared_concept,
)

from .debt_dates import foreign_phase_candidates as _foreign_phase_candidates
from .debt_dates import on_date as _on_date
from .debt_lease_parse import historical_lease_kind as _historical_lease_kind
from .debt_measure import basis as _basis
from .debt_measure import disclosure_raw as _disclosure_raw
from .debt_measure import has_known_amount_unit as _has_known_amount_unit
from .debt_measure import measurement_fact as _measurement_fact
from .debt_measure import row_measure as _row_measure
from .debt_measure import scenario as _scenario
from .debt_measure import unit_scale as _unit_scale
from .debt_measure import verified_disclosure_amount as _verified_disclosure_amount
from .debt_scope import reporting_scope as _reporting_scope
from .debt_text import BOUND as _BOUND
from .debt_text import DATED_CONCEPTS as _DATED_CONCEPTS
from .debt_text import LEASE_CONCEPTS as _LEASE_CONCEPTS
from .debt_text import evidence as _evidence
from .debt_text import period_end as _period_end
from .debt_text import period_record as _period_record

# The proof may use several direct copies, but must finish at an observed value.
_MAX_DISCLOSURE_HOPS = 32


def _disclosure_measurements(facts, bindings, ends):
    """Use the source unit on this observation only, and only for the same debt component."""
    by_row = defaultdict(list)
    resolved_by_row = defaultdict(list)
    for row in bindings:
        concept = declared_concept(row)
        if not concept or row.get("status") not in _BOUND or row.get("stale"):
            continue
        resolved_by_row[row.get("row_key")].append(row)
        if concept in _DATED_CONCEPTS and (
            _evidence(row).get("role") != "component"
            or row.get("source") in HUMAN_SOURCES
        ):
            by_row[row.get("row_key")].append(row)
    disclosures = [
        index
        for index, fact in enumerate(facts)
        if fact.get("value_source_cell") and fact.get("row_key") in by_row
    ]
    if not disclosures:
        return facts
    targets = {
        fact["value_source_cell"] for fact in facts if fact.get("value_source_cell")
    }
    by_cell = defaultdict(list)
    for fact in facts:
        if fact.get("cell_id") in targets:
            by_cell[fact["cell_id"]].append(fact)
    measured = list(facts)
    for index in disclosures:
        measured[index] = _disclosure_measurement(
            facts[index], by_cell, by_row, resolved_by_row, ends
        )
    return measured


def _disclosure_source(fact, alias, candidates, by_row, ends):
    date = _period_record(ends, fact) or {
        "axis_id": fact.get("axis_id"),
        "period_id": fact.get("period_id"),
        "period_end": None,
    }
    sources = [source for source in candidates if _on_date(source, date, ends)]
    if len(sources) != 1:
        return None
    source = sources[0]
    rows = by_row.get(source.get("row_key"), ())
    if len(rows) != 1 or source["row_key"] == fact.get("row_key"):
        return None
    row = rows[0]
    if _disclosure_identity_mismatch(row, alias):
        return None
    raw, source_raw = _disclosure_raw(fact), _disclosure_raw(source)
    if (
        raw is None
        or source_raw is None
        or not source_raw.is_finite()
        or not raw.is_finite()
        or raw != source_raw
    ):
        return None
    return source, row


def _unrelated_disclosure_source(
    fact, alias, candidates, resolved_by_row, ends
) -> bool:
    """Prove that the first source does not identify this debt, not that it is missing."""
    if len(candidates) != 1:
        return False
    source = candidates[0]
    rows = resolved_by_row.get(source.get("row_key"), ())
    if len(rows) != 1 or source.get("row_key") == fact.get("row_key"):
        return False
    row = rows[0]
    own_end = _period_end(ends, fact.get("axis_id"), fact.get("period_id"))
    source_end = _period_end(ends, source.get("axis_id"), source.get("period_id"))
    return (
        own_end is not None and source_end is not None and own_end != source_end
    ) or _disclosure_identity_mismatch(row, alias, definitive=True)


def _disclosure_identity_mismatch(row, alias, *, definitive: bool = False) -> bool:
    """A first source is unrelated only if its mismatch is not caused by missing evidence."""
    concept = declared_concept(row)
    # Base scenario and period basis are effective defaults; explicit
    # diagnostic markers do not prove a different identity.
    dimensions = (
        (concept, declared_concept(alias)),
        (_scenario(row), _scenario(alias)),
        (_basis(row), _basis(alias)),
        *zip(_reporting_scope(row), _reporting_scope(alias), strict=True),
    )
    unknown = {"", "unknown", "ambiguous"}
    if any(
        a != b
        and (
            not definitive
            or (
                str(a or "").strip().casefold() not in unknown
                and str(b or "").strip().casefold() not in unknown
            )
        )
        for a, b in dimensions
    ):
        return True
    # A reference can represent the same debt as the total. Only an explicit
    # total proves that a known component belongs to a different row identity.
    role, alias_role = _evidence(row).get("role"), _evidence(alias).get("role")
    if (role == "component") != (alias_role == "component") and (
        not definitive or "total" in (role, alias_role)
    ):
        return True
    if concept not in _LEASE_CONCEPTS:
        return False
    kind, alias_kind = _historical_lease_kind(row), _historical_lease_kind(alias)
    if kind == alias_kind or not definitive:
        return kind != alias_kind
    # The lease parser defaults to "total" without a maturity qualifier.
    if kind == "ambiguous" or alias_kind == "ambiguous":
        return False
    return (kind != "total" or role == "total") and (
        alias_kind != "total" or alias_role == "total"
    )


def _disclosure_broken_edge(
    fact,
    alias,
    candidates,
    resolved_by_row,
    ends,
    proof,
    currency,
    local_scales,
    conflict,
):
    if _foreign_phase_candidates(fact, candidates, ends):
        # Формула из другой явной фазы не доказывает единицы этого компонента.
        return fact
    if (
        len(proof) == 1
        and currency
        and local_scales
        and _unrelated_disclosure_source(fact, alias, candidates, resolved_by_row, ends)
    ):
        # Do not borrow anything from the unrelated branch. Local
        # evidence must establish currency, multiplier and amount.
        if _verified_disclosure_amount(fact, next(iter(local_scales))) is None:
            return conflict
        return {**fact, "disclosure_currency": next(iter(currency))}
    # A source pointer can be a legitimate copy of an unrelated Excel
    # value. An inapplicable stand-alone link attests nothing about the
    # debt component. But a partial chain cannot attest a currency;
    # nor may an inapplicable origin justify scaled, unlabelled debt.
    if (
        len(proof) > 1
        or any(item.get("value_source_cell") for item in candidates)
        or (local_scales and not currency)
    ):
        return conflict
    return fact


def _disclosure_measurement(fact, by_cell, by_row, resolved_by_row, ends):
    aliases = by_row.get(fact.get("row_key"), ())
    if len(aliases) != 1:
        return fact
    alias = aliases[0]
    currency, local_scales, valid = _row_measure(alias, fact, explicit_currency=True)
    scales = set(local_scales)
    conflict = {**fact, "disclosure_unit_conflict": True}
    if not valid:
        return conflict
    seen = {fact.get("cell_id")}
    proof = [(fact, local_scales)]
    source_scale = None
    amount_unit_proved = False
    source, row = fact, alias
    while target := source.get("value_source_cell"):
        if target in seen or len(proof) > _MAX_DISCLOSURE_HOPS:
            return conflict
        candidates = by_cell.get(target, ())
        edge = _disclosure_source(source, row, candidates, by_row, ends)
        if edge is None:
            return _disclosure_broken_edge(
                fact,
                alias,
                candidates,
                resolved_by_row,
                ends,
                proof,
                currency,
                local_scales,
                conflict,
            )
        source, row = edge
        seen.add(target)
        known, factors, source_valid = _row_measure(row, source, explicit_currency=True)
        proof.append((source, factors))
        currency.update(known)
        scales.update(factors)
        if not source_valid or len(currency) > 1 or len(scales) > 1:
            return conflict
        if factors:
            source_scale = next(iter(factors))
        amount_unit_proved |= _has_known_amount_unit(row, source)

    if not currency and (scales or len(proof) > 2):
        return conflict
    # The proof belongs to this observation. Do not mutate the row, the other
    # periods of that row, or the original observations used in the citations.
    measured = {**fact, "disclosure_currency": next(iter(currency), None)}
    if not scales and len(proof) == 2:
        return measured
    factor = next(iter(scales), None)
    amount = _verified_disclosure_amount(
        fact, factor, locally_unscaled=not local_scales
    )
    if amount is None or any(
        _verified_disclosure_amount(item, factor, locally_unscaled=not local_factors)
        != amount
        for item, local_factors in proof[1:]
    ):
        return conflict
    if source_scale is None:
        return measured
    if declared_concept(alias) in _LEASE_CONCEPTS:
        # Lease selection has distinct total/maturity/subaccount rules. A copy
        # can attest the currency, but must not enable new lease compositions.
        if amount != 0 and source_scale != 1 and not local_scales:
            return conflict
        return measured
    if _unit_scale(alias) is None and amount_unit_proved:
        return {
            **_measurement_fact(measured, source_scale),
            "normalized_value": amount,
            "disclosure_scale": source_scale,
        }
    # A generic x1 does not make an otherwise unscaled component scaled.
    return measured


MAX_DISCLOSURE_HOPS = _MAX_DISCLOSURE_HOPS


disclosure_identity_mismatch = _disclosure_identity_mismatch


disclosure_measurement = _disclosure_measurement


disclosure_measurements = _disclosure_measurements


disclosure_source = _disclosure_source


unrelated_disclosure_source = _unrelated_disclosure_source

__all__ = [
    "MAX_DISCLOSURE_HOPS",
    "disclosure_identity_mismatch",
    "disclosure_measurement",
    "disclosure_measurements",
    "disclosure_source",
    "unrelated_disclosure_source",
]
