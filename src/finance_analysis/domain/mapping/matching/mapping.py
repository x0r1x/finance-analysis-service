"""Привязка строки к понятию: правила, признаки моделей, калибровка и NIL (§5.5, §5.6, §5.10.1)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from finance_analysis.domain.mapping.matching.calibration import (
    Calibrator,
    Thresholds,
    heuristic_probability,
)
from finance_analysis.domain.mapping.matching.candidates import (
    Candidate,
    RowEvidence,
)
from finance_analysis.domain.mapping.rows.structure import structure_pass
from finance_analysis.domain.periods import (
    GlossaryPackage,
    apply_block_titles,
)

from .mapping_cascade import by_basis as _by_basis
from .mapping_cascade import mark_basis as _mark_basis
from .mapping_cascade import mark_facets as _mark_facets
from .mapping_cascade import mark_references as _mark_references
from .mapping_choice import one as _one
from .mapping_codes import (
    MATERIAL_SHARE,
    debt_seniority,
    is_local_binding,
    many_primaries_ok,
    marked_line_code,
)
from .mapping_codes import financing_role_evidence as _financing_role_evidence
from .mapping_codes import not_a_line as _not_a_line
from .mapping_lexical import HUMAN as _HUMAN
from .mapping_lexical import (
    OPERATING_PROFIT_MEANING,
    label_id,
    lexical_hit,
    operating_profit_stamp,
)
from .mapping_primary import one_primary as _one_primary
from .mapping_schedule import bind_schedule_draws as _bind_schedule_draws
from .mapping_schedule import bind_schedule_repayments as _bind_schedule_repayments
from .mapping_types import (
    MODEL_LABEL,
    Assignment,
    SheetRoles,
)
from .mapping_types import stamp_compatibility as _stamp_compatibility
from .mapping_types import statement_filtered as _statement_filtered
from .mapping_verify import (
    AGREE_SHARE,
    absent_in_journal,
    verify_numeric,
)
from .mapping_verify import decisions as _decisions


# shortcut: scope=profile и прецеденты графа dscr не смотрятся (стадии 0 и 5–6)
def assign_rows(
    rows: list[dict],
    events: list[dict],
    glossary: GlossaryPackage,
    *,
    abs_by_row: dict[str, float] | None = None,
    evidence: dict[str, RowEvidence] | None = None,
    calibrator: Calibrator | None = None,
    roles: SheetRoles | None = None,
    periods: dict[str, dict[tuple[str, str], Decimal]] | None = None,
    links: list[dict] | None = None,
    calendar: dict | None = None,
    facts: list[dict] | None = None,
) -> dict[str, Assignment]:
    apply_block_titles(rows)
    human, ignored, absent, accepted, marks, automatic = _decisions(events)
    sheet_codes: dict[str, set[str]] = {}
    for row in rows:
        code = marked_line_code(row.get("line_code"))
        if code:
            sheet_codes.setdefault(str(row.get("sheet") or ""), set()).add(code)
    draft: list[tuple[dict, Assignment]] = []
    filtered: dict[str, list[dict]] = {}
    for row in rows:
        if row.get("kind") != "fact":
            continue
        item = _one(
            row,
            human,
            ignored,
            absent,
            glossary,
            accepted,
            sheet_codes.get(str(row.get("sheet") or ""), set()),
            marks,
            automatic,
        )
        # Заголовок раздела без чисел не становится итогом, даже если подпись есть в глоссарии.
        if item.source == "inferred" and _not_a_line(row, periods):
            item = Assignment(
                None,
                "not_applicable",
                "inferred",
                False,
                None,
                "peripheral",
                evidence={"exclusion": "not_a_line"},
            )
        missed = _statement_filtered(row, glossary, roles)
        if missed:
            filtered.setdefault(missed, []).append(row)
        found = (evidence or {}).get(row["binding_key"])
        if (
            item.source == "inferred"
            and item.status == "unknown"
            and found is not None
            and not row.get("excluded")
        ):
            item = decide(row, found, glossary, calibrator)
        elif found is not None and found.degraded:
            item = replace(
                item, evidence={**item.evidence, "degraded": list(found.degraded)}
            )
        if item.concept == "financing_inflows" and "flow_role" not in item.evidence:
            flow = _financing_role_evidence(row)
            if flow:
                item = replace(item, evidence={**item.evidence, **flow})
        draft.append((row, item))
    _bind_schedule_draws(draft, glossary)
    _bind_schedule_repayments(draft, glossary)
    _mark_references(draft, links, periods, roles)
    _mark_facets(draft, links)
    _mark_basis(draft, periods, calendar, links, facts)
    _one_primary(draft, roles, periods, filtered, calendar)
    total = sum((abs_by_row or {}).values()) or 0
    assigned = {}
    for row, item in draft:
        importance = item.importance
        if item.status == "unknown" and total:
            share = (abs_by_row or {}).get(row["row_key"], 0) / total
            importance = "material" if share >= MATERIAL_SHARE else "peripheral"
        assigned[row["binding_key"]] = replace(item, importance=importance)
    return assigned


def decide(
    row: dict,
    found: RowEvidence,
    glossary: GlossaryPackage,
    calibrator: Calibrator | None,
) -> Assignment:
    """Стадии 4, 7b и 9: структура, вероятность, NIL. source всегда inferred (§5.5)."""

    thresholds = calibrator.thresholds if calibrator else Thresholds()
    label = str(row.get("label") or "")
    scored: list[tuple[float, Candidate]] = []
    for item in found.candidates:
        concept = glossary.concepts.get(item.concept)
        if concept is None:
            continue
        passed = item.structure_pass and structure_pass(row, concept, label=label)
        candidate = replace(item, structure_pass=passed)
        p = (
            calibrator.probability(candidate)
            if calibrator
            else heuristic_probability(candidate)
        )
        scored.append((p, candidate))
    scored.sort(key=lambda pair: (-pair[0], pair[1].concept))
    evidence = {
        **found.as_dict(),
        "candidates": [
            {**candidate.as_dict(), "p": round(p, 6)} for p, candidate in scored
        ],
        "calibrator_version": calibrator.version if calibrator else "none",
    }
    alive = [(p, candidate) for p, candidate in scored if candidate.structure_pass]
    if not alive:
        reason = "structure_filtered" if scored else "no_candidates"
        if scored:
            dropped_p, dropped = scored[0]
            evidence = _stamp_compatibility(
                row,
                glossary,
                dropped.concept,
                evidence,
                probability=dropped_p,
                candidate=dropped,
            )
        return Assignment(
            None,
            "unknown",
            "inferred",
            False,
            None,
            "peripheral",
            None,
            {**evidence, "nil": reason},
        )
    top_p, top = alive[0]
    second_p = alive[1][0] if len(alive) > 1 else 0.0
    evidence = _stamp_compatibility(
        row, glossary, top.concept, evidence, probability=top_p, candidate=top
    )
    if (
        found.clm_choice == "none"
        and (found.clm_none_prob or 0.0) >= thresholds.clm_none
    ):
        return Assignment(
            None,
            "unknown",
            "inferred",
            False,
            None,
            "peripheral",
            top_p,
            {**evidence, "nil": "clm_none"},
        )
    nil_p = calibrator.nil_probability(found, top_p) if calibrator else None
    if nil_p is not None:
        if nil_p >= 0.5:
            return Assignment(
                None,
                "unknown",
                "inferred",
                False,
                None,
                "peripheral",
                top_p,
                {**evidence, "nil": "classifier", "nil_p": round(nil_p, 6)},
            )
    else:
        nearest = max(
            found.nearest_concept_cos or 0.0, found.nearest_example_cos or 0.0
        )
        if top_p < thresholds.tau_nil and nearest < thresholds.delta_nil:
            return Assignment(
                None,
                "unknown",
                "inferred",
                False,
                None,
                "peripheral",
                top_p,
                {**evidence, "nil": "threshold"},
            )
    gap = top_p - second_p
    if top_p < thresholds.accept or gap < thresholds.gap:
        return Assignment(
            top.concept, "ambiguous", "inferred", False, None, "normal", top_p, evidence
        )
    concept = glossary.concepts[top.concept]
    warnings = []
    if concept.sign_conflict(row.get("sign")):
        warnings.append("sign")
    if gap < thresholds.weak_gap:
        warnings.append("weak_gap")
    status = "bound_with_warning" if warnings else "bound"
    if warnings:
        evidence["warnings"] = warnings
    # Модельная привязка тоже попадает в индекс меток: при правке понятия её найдёт glossary.remap.
    matched = f"{MODEL_LABEL}{top.concept}"
    evidence["label"] = {"id": matched, "kind": "model", "text": None}
    return Assignment(
        top.concept, status, "inferred", True, matched, "normal", top_p, evidence
    )


__all__ = [
    "AGREE_SHARE",
    "MATERIAL_SHARE",
    "MODEL_LABEL",
    "OPERATING_PROFIT_MEANING",
    "_HUMAN",
    "Assignment",
    "SheetRoles",
    "_by_basis",
    "_decisions",
    "_mark_basis",
    "_one",
    "_one_primary",
    "absent_in_journal",
    "assign_rows",
    "debt_seniority",
    "decide",
    "is_local_binding",
    "label_id",
    "lexical_hit",
    "many_primaries_ok",
    "marked_line_code",
    "operating_profit_stamp",
    "verify_numeric",
]
