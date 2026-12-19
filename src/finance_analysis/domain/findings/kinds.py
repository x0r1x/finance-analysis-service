"""Наборы severity, error_class и finding_kind."""

from __future__ import annotations

SEVERITIES = ("info", "low", "medium", "high", "critical")


ERROR_CLASSES = frozenset(
    {"mechanical", "logic", "omission", "quantitative", "qualitative"}
)
# Виды находки (§6.1 / analytical-core-roadmap фаза 3): ортогональны severity и error_class.
FINDING_KINDS = ("error", "warning", "methodology", "insufficient_data", "ambiguity")


def check_finding_kind(kind: str) -> str:
    if kind not in FINDING_KINDS:
        raise ValueError(f"finding_kind вне набора: {kind!r}")
    return kind


def severity_rank(severity: str) -> int:
    return SEVERITIES.index(severity)
