"""mapping choice."""

from __future__ import annotations

from finance_analysis.domain.periods import GlossaryPackage

from .mapping_codes import line_code_assignment as _line_code_assignment
from .mapping_codes import marked_line_code
from .mapping_codes import needs_page_mark as _needs_page_mark
from .mapping_codes import registry_digits as _registry_digits
from .mapping_lexical import ambiguous_label as _ambiguous_label
from .mapping_lexical import label_id, lexical_hit
from .mapping_lexical import nearest_heading as _nearest_heading
from .mapping_lexical import operating_profit_review as _operating_profit_review
from .mapping_lexical import price_terms as _price_terms
from .mapping_schedule import schedule_assignment as _schedule_assignment
from .mapping_types import Assignment
from .mapping_types import stamp_compatibility as _stamp_compatibility


def _held_assignment(key, human, ignored, absent, accepted, marks, automatic):
    if key in ignored:
        return Assignment(None, "ignored", "confirmed", False, None, "normal")
    if key in human:
        concept = human[key]
        if concept in absent:
            return Assignment(concept, "unknown", "confirmed", False, None, "normal")
        evidence = _operating_profit_review(concept, accepted.get(key))
        mark = (marks or {}).get(key)
        if mark:
            evidence = {**evidence, **mark}
        return Assignment(
            concept,
            "bound",
            "confirmed",
            True,
            None,
            "normal",
            evidence=evidence,
        )
    if key in (automatic or {}):
        concept = automatic[key]
        if concept in absent:
            return Assignment(
                concept, "unknown", "auto_confirmed", False, None, "normal"
            )
        return Assignment(concept, "bound", "auto_confirmed", True, None, "normal")
    return None


def _unmatched_assignment(row, glossary):
    scheduled = _schedule_assignment(row, glossary, home=False)
    if scheduled is not None:
        return scheduled
    digits = (
        None
        if _needs_page_mark(row.get("line_code"))
        else _registry_digits(row.get("line_code"))
    )
    if digits and len(glossary.concepts_for_code(digits)) > 1:
        return Assignment(
            None,
            "ambiguous",
            "inferred",
            False,
            None,
            "normal",
            None,
            {"match_strength": "ambiguous", "line_code": digits},
        )
    return Assignment(None, "unknown", "inferred", False, None, "peripheral")


def _one(
    row,
    human,
    ignored,
    absent,
    glossary: GlossaryPackage,
    accepted: dict[str, str],
    sheet_codes: set[str] | None = None,
    marks: dict[str, dict] | None = None,
    automatic: dict[str, str] | None = None,
) -> Assignment:
    key = row["binding_key"]
    chosen = _held_assignment(key, human, ignored, absent, accepted, marks, automatic)
    if chosen is not None:
        return chosen
    if row.get("excluded"):
        return Assignment(None, "not_applicable", "inferred", False, None, "normal")
    coded = _line_code_assignment(row, glossary)
    if coded is not None:
        return coded
    shared = _ambiguous_label(row, glossary, sheet_codes or set())
    if shared is not None:
        return shared
    found = lexical_hit(row, glossary)
    if found is None:
        return _unmatched_assignment(row, glossary)
    hit, strength, origin = found
    concept = glossary.concepts[hit.concept]
    warning = concept.sign_conflict(row.get("sign"))
    status = "bound_with_warning" if warning else "bound"
    evidence = {
        "label": {
            "id": label_id(hit.concept, hit.kind, hit.text),
            "kind": hit.kind,
            "text": hit.text,
        },
        "match_strength": strength,
    }
    code = marked_line_code(row.get("line_code"))
    if code:
        evidence["line_code"] = code
    if hit.concept == "depreciation_notes":
        if origin == "line_code":
            evidence["depreciation_match"] = "line_code_fallback"
        elif origin == "row_label":
            label = hit.text.strip()
            evidence["depreciation_match"] = (
                "code_alias"
                if label.isdecimal() or marked_line_code(label)
                else "disclosure_label"
            )
    if hit.concept == "borrowings_total":
        evidence["granularity"] = "total"
    notes: tuple[str, ...] = ()
    if strength == "section_heading":
        evidence["match_provenance"] = "section_heading"
        heading = _nearest_heading(row)
        if heading is not None:
            evidence["section_heading"] = heading
        notes = ("section",)
    terms, source = _price_terms(row, strength)
    if terms and source:
        evidence["price_terms"] = terms
        evidence["price_terms_source"] = source
    evidence = _stamp_compatibility(
        row,
        glossary,
        hit.concept,
        evidence,
        probability=None,
        lexical=True,
        notes=notes,
    )
    return Assignment(
        hit.concept, status, "inferred", True, hit.text, "normal", None, evidence
    )


one = _one

__all__ = [
    "one",
]
