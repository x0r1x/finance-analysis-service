"""Снимок книги, оси, ряды и связи графа."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


@dataclass(frozen=True)
class SnapshotPeriod:
    col: int
    text: str
    period_key: str
    index: int
    calendar_year: int | None = None
    start_date: date | None = None
    end_date: date | None = None
    flags: dict = field(default_factory=dict)
    hidden: bool = False
    row: int | None = None


@dataclass(frozen=True)
class SnapshotAxis:
    id: str
    sheet: str
    grain: str | None
    timeline_id: str | None
    axis_kind: str
    periods: tuple[SnapshotPeriod, ...]
    transposed: bool = False


@dataclass(frozen=True)
class SnapshotSeries:
    axis_id: str
    values: tuple[str | None, ...]
    value_statuses: tuple[str, ...]
    normalized_values: tuple[str | None, ...]
    formula: str | None = None
    formula_exceptions: tuple[str, ...] = ()


@dataclass(frozen=True)
class SnapshotRow:
    row_key: str
    sheet: str
    row: int
    label: str
    parent_label: str | None
    label_path: tuple[str, ...]
    kind: str
    unit: str | None
    formula: str | None
    indent: int
    hidden: bool
    check_row: bool
    hints: dict
    scale_factor: int | None
    series: tuple[SnapshotSeries, ...]
    values: tuple[str | None, ...]
    value_statuses: tuple[str, ...]
    normalized_values: tuple[str | None, ...]
    block_id: str
    block_kind: str
    formula_exceptions: tuple[str, ...] = ()
    line_code: str | None = None
    hidden_by_outline: bool | None = None
    axisless: bool = False
    value_col: int | None = None
    unit_cell: tuple[int, str] | None = None
    label_col: int | None = None


@dataclass(frozen=True)
class GraphLink:
    cell: str | None
    formula: str | None
    formula_class: str | None
    refs: tuple[str, ...]
    row_key: str | None
    period_id: str | None
    value_source_cell: str | None = None


@dataclass(frozen=True)
class WorkbookSnapshot:
    axes: dict[str, SnapshotAxis]
    rows: tuple[SnapshotRow, ...]
    links: tuple[GraphLink, ...] = ()
    used_range: dict[str, tuple[int, int]] = field(default_factory=dict)


def with_links(
    snapshot: WorkbookSnapshot, links: tuple[GraphLink, ...]
) -> WorkbookSnapshot:
    return WorkbookSnapshot(
        axes=snapshot.axes,
        rows=snapshot.rows,
        links=links,
        used_range=snapshot.used_range,
    )


def publication_aligned(snapshot: WorkbookSnapshot) -> bool:
    """Каждый непустой links[].row_key есть среди rows[].row_key (§4.3)."""

    keys = {row.row_key for row in snapshot.rows}
    for link in snapshot.links:
        if link.row_key and link.row_key not in keys:
            return False
    return True
