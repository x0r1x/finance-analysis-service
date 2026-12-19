"""Группировка ячеек и продвижение needs_input в находки."""

from __future__ import annotations

from collections.abc import Iterable

from finance_analysis.domain.findings import (
    AuditInput as _AuditInput,
)
from finance_analysis.domain.findings import (
    Finding as _Finding,
)
from finance_analysis.domain.findings import (
    Location as _Location,
)
from finance_analysis.domain.findings import (
    fingerprint as _fingerprint,
)

from .rule import Rule


def promote_needs_findings(needs: list[dict]) -> list[_Finding]:
    """Выбранные `needs_input` / `missing_input` → поверхность аудита без дубля каждого вопроса.

    - `ambiguous` → `binding_ambiguity` / finding_kind=ambiguity
    - `concept_unknown` | `no_binding` | `stale` → `insufficient_input` / insufficient_data
    Один subject — одна находка. `binding_key` / `subject` переносятся для среза
    `scope.concepts` (без выдуманных sheet/row locations).
    """

    seen: set[tuple[str, str]] = set()
    out: list[_Finding] = []
    for item in needs:
        reason = str(item.get("reason") or "")
        subject = str(item.get("subject") or "").strip()
        if not subject:
            continue
        if reason == "ambiguous":
            code, kind, error_class, severity = (
                "binding_ambiguity",
                "ambiguity",
                "qualitative",
                "low",
            )
        elif reason in {"concept_unknown", "no_binding", "stale"}:
            code, kind, error_class, severity = (
                "insufficient_input",
                "insufficient_data",
                "omission",
                "medium",
            )
        else:
            continue
        key = (code, subject)
        if key in seen:
            continue
        seen.add(key)
        raw_binding = item.get("binding_key")
        binding = (
            raw_binding.strip()
            if isinstance(raw_binding, str) and raw_binding.strip()
            else None
        )
        out.append(
            _Finding(
                code=code,
                version="1",
                error_class=error_class,
                severity=severity,
                params={
                    "reason": reason,
                    "subject": subject,
                    "source": item.get("kind"),
                },
                locations=(),
                fingerprint=_fingerprint(code, binding or subject, "", "", ""),
                binding_key=binding,
                truncated=False,
                basis=(),
                finding_kind=kind,
            )
        )
    return out


def group_cells(locations: Iterable[_Location]) -> dict[tuple, list[_Location]]:
    """Ячейки по (строка, ось). Ячейка вне строк книги — своя группа."""

    grouped: dict[tuple, list[_Location]] = {}
    for location in locations:
        if location.row_key is None:
            key: tuple = ("cell", location.cell_id)
        else:
            key = ("row", location.row_key, location.axis_id)
        grouped.setdefault(key, []).append(location)
    return grouped


def grouped_finding(
    rule: Rule, data: _AuditInput, key: tuple, cells: list[_Location], **kwargs
) -> _Finding:
    ordered = sorted(cells, key=lambda item: item.cell_id or "")
    if key[0] == "cell":
        return rule.finding(data, locations=ordered, subject=f"cell:{key[1]}", **kwargs)
    return rule.finding(
        data, locations=ordered, row_key=key[1], axis_id=key[2], **kwargs
    )
