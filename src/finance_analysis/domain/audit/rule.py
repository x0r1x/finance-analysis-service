"""Правило аудита, прогон и нормативный finding_kind."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from finance_analysis.domain.calculation import CalculationEvidence
from finance_analysis.domain.findings import (
    ERROR_CLASSES as _ERROR_CLASSES,
)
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
    check_finding_kind as _check_finding_kind,
)
from finance_analysis.domain.findings import (
    fingerprint as _fingerprint,
)
from finance_analysis.domain.periods import split_period_key

# Наборы входов правила (`Rule.requires`): планировщик грузит только их.
ROWS = frozenset({"rows", "periods", "facts"})
ROWS_LINKS = ROWS | {"links"}
ROWS_COUNTERS = ROWS | {"counters"}
# Правила фазы 2: знак строки из `row_semantics` (§5.4).
ROWS_SEMANTICS = ROWS | {"semantics"}
LOCATIONS_MAX = 32


def default_finding_kind(error_class: str, severity: str) -> str:
    """Нормативный default по `error_class`+`severity`; `Rule.finding_kind` авторитетен.

    - mechanical / logic → error
    - quantitative high|critical → error; иначе warning
    - omission → insufficient_data как **кандидат** (только required-gap /
      обязательная проверка; optional → warning/methodology через override)
    - qualitative → warning (practice notes — override → methodology)

    Неизвестный `error_class` — ошибка конфигурации, не silent warning.
    """

    if error_class not in _ERROR_CLASSES:
        raise ValueError(f"неизвестный error_class: {error_class!r}")
    if error_class in {"mechanical", "logic"}:
        return "error"
    if error_class == "quantitative":
        return "error" if severity in {"high", "critical"} else "warning"
    if error_class == "omission":
        return "insufficient_data"
    return "warning"


@dataclass(frozen=True)
class RuleRunResult:
    """Прогон правил. Находки только в поле `findings`: сам объект списком не обходится."""

    findings: tuple[_Finding, ...]
    calculation_evidence: tuple[CalculationEvidence, ...] = ()
    sources: tuple[str, ...] = ()


def project_finance_dscr(data: _AuditInput) -> bool:
    """Правила CFADS ÷ debt service. Ковенантный вариант их не запускает."""

    if data.applicable_metrics is not None and "dscr" not in data.applicable_metrics:
        return False
    return data.dscr_variant in (None, "pf")


@dataclass(frozen=True)
class Rule:
    code: str
    version: str
    error_class: str
    severity: str
    basis: tuple[str, ...]
    title: str
    requires: frozenset[str]
    phase: int = 1
    # None — default_finding_kind(error_class, severity находки); иначе явный override.
    finding_kind: str | None = None

    def __post_init__(self) -> None:
        if self.error_class not in _ERROR_CLASSES:
            raise ValueError(f"неизвестный error_class: {self.error_class!r}")
        if self.finding_kind is not None:
            _check_finding_kind(self.finding_kind)

    def resolved_kind(self, severity: str | None = None) -> str:
        if self.finding_kind is not None:
            return _check_finding_kind(self.finding_kind)
        return default_finding_kind(self.error_class, severity or self.severity)

    def describe(self) -> dict:
        return {
            "code": self.code,
            "version": self.version,
            "error_class": self.error_class,
            "severity": self.severity,
            "finding_kind": self.resolved_kind(),
            "basis": list(self.basis),
            "title": self.title,
            "requires": sorted(self.requires),
            "phase": self.phase,
        }

    def run(self, data: _AuditInput) -> RuleRunResult:
        return RuleRunResult(tuple(self.check(data)))

    def check(self, data: _AuditInput) -> list[_Finding]:
        raise NotImplementedError

    def finding(
        self,
        data: _AuditInput,
        *,
        locations: Iterable[_Location] = (),
        row_key: str | None = None,
        axis_id: str | None = None,
        period_id: str | None = None,
        subject: str | None = None,
        params: dict | None = None,
        severity: str | None = None,
        finding_kind: str | None = None,
        truncated: bool = False,
    ) -> _Finding:
        """Отпечаток строится из `binding_key` строки, периода и номера оси.

        Находка уровня книги берёт вместо `binding_key` пустую строку или
        `subject` (номер цикла, ячейка вне строк книги).
        """

        located = list(locations)
        row = data.rows_by_key.get(row_key or "")
        binding = row["binding_key"] if row else None
        base, marker = ("", "")
        if axis_id is not None and period_id is not None:
            found_key = data.period_keys.get((axis_id, period_id))
            if found_key is None:
                base, split_marker = split_period_key(period_id)
                marker = split_marker or ""
            else:
                base, marker = found_key
        ordinal = "" if axis_id is None else str(data.ordinals.get(axis_id, ""))
        print_ = _fingerprint(
            self.code, binding or subject or "", base, marker, ordinal
        )
        if not located and (row_key or axis_id):
            located = [_Location(None, row_key, axis_id, period_id)]
        level = severity or self.severity
        kind = (
            _check_finding_kind(finding_kind)
            if finding_kind is not None
            else self.resolved_kind(level)
        )
        return _Finding(
            code=self.code,
            version=self.version,
            error_class=self.error_class,
            severity=level,
            params=params or {},
            locations=tuple(located[:LOCATIONS_MAX]),
            fingerprint=print_,
            fingerprint_scope=(base, marker, ordinal),
            binding_key=binding,
            truncated=truncated or len(located) > LOCATIONS_MAX,
            basis=self.basis,
            finding_kind=kind,
        )
