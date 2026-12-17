"""Находки аудита, отпечаток и вход правил (§6.1).

Модуль чистый: без I/O. Правила получают `AuditInput` со строками
проекции и счётчиками R1 и возвращают `Finding`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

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
from finance_analysis.domain.identities.cash_section_identity import check_sections
from finance_analysis.domain.identities.cfo_bridge import check_bridges
from finance_analysis.domain.identities.debt_rollforward_identity import (
    check_debt_rollforward,
)
from finance_analysis.domain.identities.gross_profit_identity import check_gross_profit
from finance_analysis.domain.periods import split_period_key

__all__ = (
    "ROWS",
    "ROWS_COUNTERS",
    "ROWS_LINKS",
    "ROWS_SEMANTICS",
    "Rule",
    "RuleRunResult",
    "actuals_end_from_journal",
    "actuals_end_value_error",
    "cash_section_checks",
    "cfo_bridges",
    "debt_rollforward_checks",
    "default_finding_kind",
    "gross_profit_checks",
    "group_cells",
    "grouped_finding",
    "project_finance_dscr",
    "promote_needs_findings",
)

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


def actuals_end_from_journal(events: list[dict], state_seq: int) -> str | None:
    """Последняя запись `actuals_end.set` не новее `state_seq`."""

    found = None
    seq = -1
    for event in events:
        if event.get("type") != "actuals_end.set":
            continue
        number = event.get("seq")
        if isinstance(number, bool) or not isinstance(number, int) or number > state_seq or number < seq:
            continue
        value = event.get("value")
        if isinstance(value, str) and value.strip():
            seq = number
            found = value.strip()
    return found


def actuals_end_value_error(value, periods: list[dict]) -> str | None:
    """Граница факта — дата ISO или период этой книги."""

    if not isinstance(value, str) or not value.strip():
        return "граница факта должна быть периодом или датой"
    text = value.strip()
    if _iso_date(text) is not None:
        return None
    names = {
        name
        for period in periods
        for name in (period.get("period_id"), period.get("period_key_base"))
        if name
    }
    if text in names:
        return None
    return "период границы факта не найден"


def _iso_date(text: str) -> date | None:
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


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
            base, marker = data.period_keys.get((axis_id, period_id), split_period_key(period_id))
            marker = marker or ""
        ordinal = "" if axis_id is None else str(data.ordinals.get(axis_id, ""))
        print_ = _fingerprint(self.code, binding or subject or "", base, marker, ordinal)
        if not located and (row_key or axis_id):
            located = [_Location(None, row_key, axis_id, period_id)]
        level = severity or self.severity
        kind = _check_finding_kind(finding_kind) if finding_kind is not None else self.resolved_kind(level)
        return _Finding(
            code=self.code,
            version=self.version,
            error_class=self.error_class,
            severity=level,
            params=params or {},
            locations=tuple(located[:LOCATIONS_MAX]),
            fingerprint=print_,
            binding_key=binding,
            truncated=truncated or len(located) > LOCATIONS_MAX,
            basis=self.basis,
            finding_kind=kind,
        )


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
            code, kind, error_class, severity = "binding_ambiguity", "ambiguity", "qualitative", "low"
        elif reason in {"concept_unknown", "no_binding", "stale"}:
            code, kind, error_class, severity = "insufficient_input", "insufficient_data", "omission", "medium"
        else:
            continue
        key = (code, subject)
        if key in seen:
            continue
        seen.add(key)
        raw_binding = item.get("binding_key")
        binding = raw_binding.strip() if isinstance(raw_binding, str) and raw_binding.strip() else None
        out.append(
            _Finding(
                code=code,
                version="1",
                error_class=error_class,
                severity=severity,
                params={"reason": reason, "subject": subject, "source": item.get("kind")},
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


def grouped_finding(rule: Rule, data: _AuditInput, key: tuple, cells: list[_Location], **kwargs) -> _Finding:
    ordered = sorted(cells, key=lambda item: item.cell_id or "")
    if key[0] == "cell":
        return rule.finding(data, locations=ordered, subject=f"cell:{key[1]}", **kwargs)
    return rule.finding(data, locations=ordered, row_key=key[1], axis_id=key[2], **kwargs)


def _memo(data: _AuditInput, key: str, build):
    """Кеш на экземпляре по наличию ключа.

    Занятые ключи `__dict__`: `selected_rule_codes`, `_formula_shapes`,
    `_audit_cash_section_checks`, `_audit_cfo_bridges`,
    `_audit_gross_profit_checks`, `_audit_debt_rollforward_checks`.
    """

    if key not in data.__dict__:
        data.__dict__[key] = build()
    return data.__dict__[key]


def cash_section_checks(data: _AuditInput):
    return _memo(data, "_audit_cash_section_checks", lambda: check_sections(data))


def cfo_bridges(data: _AuditInput):
    return _memo(data, "_audit_cfo_bridges", lambda: check_bridges(data))


def gross_profit_checks(data: _AuditInput):
    return _memo(data, "_audit_gross_profit_checks", lambda: check_gross_profit(data))


def debt_rollforward_checks(data: _AuditInput):
    return _memo(data, "_audit_debt_rollforward_checks", lambda: check_debt_rollforward(data))
