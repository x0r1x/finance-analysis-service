"""Находка, вход аудита и граф формул (§6.1).

Здесь не только находка: `AuditInput`, `LinkCell` и сильно связные
компоненты графа формул (`cycles`, `strongly_connected`).
"""

from __future__ import annotations

from finance_analysis.domain.findings.fingerprints import axis_ordinals, fingerprint
from finance_analysis.domain.findings.kinds import (
    ERROR_CLASSES,
    FINDING_KINDS,
    check_finding_kind,
    severity_rank,
)
from finance_analysis.domain.findings.model import AuditInput, Finding, Location

__all__ = (
    "ERROR_CLASSES",
    "FINDING_KINDS",
    "AuditInput",
    "Finding",
    "Location",
    "axis_ordinals",
    "check_finding_kind",
    "fingerprint",
    "severity_rank",
)
