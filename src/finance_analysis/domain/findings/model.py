"""Находка, ячейка связи и вход правил аудита."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING

from finance_analysis.domain.periods import GlossaryPackage, split_period_key

from .fingerprints import axis_ordinals, fingerprint
from .graph import strongly_connected
from .kinds import ERROR_CLASSES, check_finding_kind


@dataclass(frozen=True)
class Location:
    cell_id: str | None
    row_key: str | None
    axis_id: str | None
    period_id: str | None

    def as_dict(self) -> dict:
        return {
            "cell_id": self.cell_id,
            "row_key": self.row_key,
            "axis_id": self.axis_id,
            "period_id": self.period_id,
        }


@dataclass(frozen=True)
class Finding:
    code: str
    version: str
    error_class: str
    severity: str
    params: dict
    locations: tuple[Location, ...]
    fingerprint: str
    binding_key: str | None
    truncated: bool
    basis: tuple[str, ...]
    finding_kind: str
    # The comparison of two independent books can substitute the subject.
    # Keep the exact rule scope, which may differ from the first location.
    fingerprint_scope: tuple[str, str, str] = field(
        default=("", "", ""), compare=False, repr=False
    )

    def fingerprint_for(self, binding: str) -> str:
        return fingerprint(self.code, binding, *self.fingerprint_scope)

    def __post_init__(self) -> None:
        check_finding_kind(self.finding_kind)
        if self.error_class not in ERROR_CLASSES:
            raise ValueError(f"неизвестный error_class: {self.error_class!r}")

    def as_dict(self, builder_ref: dict | None = None) -> dict:
        return {
            "code": self.code,
            "version": self.version,
            "error_class": self.error_class,
            "severity": self.severity,
            "finding_kind": self.finding_kind,
            "params": self.params,
            "locations": [item.as_dict() for item in self.locations],
            "fingerprint": self.fingerprint,
            "binding_key": self.binding_key,
            "truncated": self.truncated,
            "builder_ref": builder_ref,
            "basis": list(self.basis),
        }


@dataclass(frozen=True)
class LinkCell:
    cell: str
    formula: str | None
    formula_class: str | None
    row_key: str | None
    period_id: str | None
    refs: tuple[str, ...]
    # Диапазон ссылок обрезан. Отсутствие ref_cell не доказывает, что в Excel зависимости нет.
    truncated: bool = False


@dataclass
class AuditInput:
    """Строки проекции сборки и счётчики R1 из manifest.

    Занятые ключи `__dict__`: `selected_rule_codes`, `_formula_shapes`,
    `_audit_cash_section_checks`, `_audit_cfo_bridges`,
    `_audit_gross_profit_checks`, `_audit_debt_rollforward_checks`.
    """

    rows: list[dict] = field(default_factory=list)
    periods: list[dict] = field(default_factory=list)
    facts: list[dict] = field(default_factory=list)
    links: list[dict] = field(default_factory=list)
    counters: dict = field(default_factory=dict)
    # Пустой список: правила коэффициентов молчат, отпечаток аудита не плывёт.
    bindings: list[dict] = field(default_factory=list)
    # `row_semantics` закреплённого состояния: знак, природа строки (§5.4).
    semantics: list[dict] = field(default_factory=list)
    # Проекция composed_of (§5.1): debt_service → interest, principal. В сумму метрики не входит.
    composed_of: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # Размерности понятий и каталог степеней. Пустые словари выключают проверку размерности.
    concept_dimensions: dict[str, str] = field(default_factory=dict)
    dimension_exponents: dict[str, dict[str, int]] = field(default_factory=dict)
    unit_dimensions: dict[str, str] = field(default_factory=dict)
    # Тарифная основа отдельно от показателей. Пустые словари выключают проверку основы.
    concept_pricing: dict[str, str] = field(default_factory=dict)
    concept_billing: dict[str, str] = field(default_factory=dict)
    dimension_pricing: dict[str, str] = field(default_factory=dict)
    unit_currency: dict[str, str] = field(default_factory=dict)
    unit_billing: dict[str, str] = field(default_factory=dict)
    # Параметры профиля, которые меняют только вариант расчёта (§5.7).
    profile: dict = field(default_factory=dict)
    # Понятия с записью `concept.absent` в журнале книги (§5.10.5).
    absent: frozenset[str] = frozenset()
    # Метрики, применимые к типу модели. None — фильтр выключен, правила видят весь каталог.
    applicable_metrics: frozenset[str] | None = None
    # Вариант DSCR подтверждённого типа. None — вызывающий не назвал вариант, формула базы.
    dscr_variant: str | None = None
    # Имена листов отчётных форм. Пустое множество оставляет сверку только у роли reference.
    statement_sheets: frozenset[str] = frozenset()
    # Явная граница факта из решения `actuals_end.set`: период или дата конца.
    actuals_end: str | None = None
    # Как graph_links_available у trace_metric: False — датасет не загружен.
    # Пустой links при True — книга без формул, не отсутствующий граф.
    graph_links_available: bool = True
    # Один план на метрику. Правила читают его и не выбирают строку заново.
    plans: dict | None = None
    # Точные метки явно названных строк отчёта без числового ряда.
    glossary: GlossaryPackage | None = None

    if TYPE_CHECKING:
        # Ставятся после создания: rule_engine и formula_shape. Не поля dataclass.
        selected_rule_codes: frozenset[str] = frozenset()
        _formula_shapes: object = None

    @cached_property
    def rows_by_key(self) -> dict[str, dict]:
        return {row["row_key"]: row for row in self.rows}

    @cached_property
    def facts_by_cell(self) -> dict[str, dict]:
        found: dict[str, dict] = {}
        for fact in self.facts:
            found.setdefault(fact["cell_id"], fact)
        return found

    @cached_property
    def facts_by_row(self) -> dict[str, list[dict]]:
        grouped: dict[str, list[dict]] = {}
        for fact in self.facts:
            grouped.setdefault(fact["row_key"], []).append(fact)
        return grouped

    @cached_property
    def link_cells(self) -> dict[str, LinkCell]:
        refs: dict[str, list[str]] = {}
        first: dict[str, dict] = {}
        cut: set[str] = set()
        for link in self.links:
            cell = link.get("cell")
            if not cell:
                continue
            first.setdefault(cell, link)
            if link.get("ref_cell"):
                refs.setdefault(cell, []).append(link["ref_cell"])
            if link.get("truncated"):
                cut.add(cell)
        return {
            cell: LinkCell(
                cell=cell,
                formula=link.get("formula"),
                formula_class=link.get("formula_class"),
                row_key=link.get("row_key"),
                period_id=link.get("period_id"),
                refs=tuple(refs.get(cell, ())),
                truncated=cell in cut,
            )
            for cell, link in first.items()
        }

    @cached_property
    def cycles(self) -> list[tuple[str, ...]]:
        """Сильно связные компоненты графа формул: ячейки циклов, по возрастанию."""

        edges = {
            cell: [ref for ref in link.refs if ref in self.link_cells]
            for cell, link in self.link_cells.items()
        }
        return strongly_connected(edges)

    @cached_property
    def ordinals(self) -> dict[str, int]:
        return axis_ordinals([period["axis_id"] for period in self.periods])

    @cached_property
    def period_keys(self) -> dict[tuple[str, str], tuple[str, str]]:
        keys = {}
        for period in self.periods:
            base = period.get("period_key_base")
            marker = period.get("period_marker")
            if base is None:
                base, marker = split_period_key(period["period_id"])
            keys[(period["axis_id"], period["period_id"])] = (base, marker or "")
        return keys

    def placed(self, cell: str) -> Location:
        """Ячейка → строка, ось и период. Ячейка вне серий — только `row_key` связи."""

        fact = self.facts_by_cell.get(cell)
        if fact is not None:
            return Location(cell, fact["row_key"], fact["axis_id"], fact["period_id"])
        link = self.link_cells.get(cell)
        row_key = link.row_key if link and link.row_key in self.rows_by_key else None
        return Location(cell, row_key, None, None)
