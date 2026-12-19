"""Minimum published closing cash on one physical timeline, with cited cells."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Any

from finance_analysis.domain.book import parse_decimal_text
from finance_analysis.domain.calculation import signed_refs
from finance_analysis.domain.mapping import scenario_of
from finance_analysis.domain.periods import normalize_label

_Row = dict[str, Any]
_CLOSING_LABELS = frozenset(
    map(
        normalize_label,
        (
            "Closing cash balance",
            "Ending cash balance",
            "Cash balance at end of period",
            "Cash and cash equivalents at end of period",
            "Остаток денежных средств на конец периода",
            "Остаток денежных средств и денежных эквивалентов на конец отчетного периода",
            "Баланс денежных средств на конец периода",
        ),
    )
)
_NET_LABELS = frozenset(
    map(
        normalize_label,
        (
            "Net cash flow",
            "Чистый денежный поток",
            "ИТОГО - Чистый денежный поток",
            "Чистое изменение денежных средств",
        ),
    )
)
_SCOPE_WORDS = {
    "consolidated": r"(?<!\w)(?:консолидирован\w*|consolidated)(?!\w)",
    "standalone": r"(?<!\w)(?:отдельн\w*|standalone|separate)(?!\w)",
    "ifrs": r"(?<!\w)(?:мсфо|ifrs)(?!\w)",
    "ras": r"(?<!\w)(?:рсбу|ras)(?!\w)",
    "interim": r"(?<!\w)(?:промежуточн\w*|interim)(?!\w)",
    "condensed": r"(?<!\w)(?:сокращенн\w*|condensed)(?!\w)",
    "stress": r"(?<!\w)(?:стресс\w*|stress\w*)(?!\w)",
    "optimistic": r"(?<!\w)(?:оптимист\w*|optimist\w*|upside)(?!\w)",
    "pessimistic": r"(?<!\w)(?:пессимист\w*|pessimist\w*|downside)(?!\w)",
}
_VALUE_STATUSES = {"cached", "zero_explicit"}


@dataclass(frozen=True)
class CashProfileQuery:
    row_key: str | None = None
    before_row_key: str | None = None
    after_row_key: str | None = None
    axis_id: str | None = None
    start_period: str | None = None
    end_period: str | None = None


@dataclass(frozen=True)
class _Point:
    period: str
    cell: str
    raw: Decimal
    status: str


def cash_balance_profile(
    rows: Sequence[_Row],
    facts: Sequence[_Row],
    periods: Sequence[_Row],
    links: Sequence[_Row],
    query: CashProfileQuery,
) -> _Row:
    """Report the minimum at workbook scale; never infer financing from another row."""
    by_key = _closing_rows(rows)
    pairs, selected_keys, blocked = _requested_keys(query)
    if blocked is not None:
        return blocked
    if any(key not in by_key for key in selected_keys):
        return _unavailable("closing_cash_row_not_found")

    windows = _cash_windows(periods, query)
    if not windows:
        return _unavailable("window_not_found")
    by_series = _cash_series(facts, by_key, windows)
    chosen = _choose_cash_selection(selected_keys, by_key, by_series, windows)
    if isinstance(chosen, dict):
        return chosen
    selected_keys, axis = chosen

    window = windows[axis]
    selected = [by_key[key] for key in selected_keys]
    measures = [_measure(row) for row in selected]
    measure = measures[0]
    if measure is None or any(candidate != measure for candidate in measures):
        return _unavailable("incomparable_measure")
    if pairs and not _same_scope(
        selected,
        [by_series[key, axis] for key in selected_keys],
        rows,
        facts,
        links,
        axis,
    ):
        return _unavailable("incomparable_scope")

    roles = (
        ("before_adjustment_financing", "after_adjustment_financing")
        if pairs
        else ("reported",)
    )
    profiles = [
        _one_profile(role, row, by_series[key, axis], window)
        for role, row, key in zip(roles, selected, selected_keys, strict=True)
    ]
    any_min = any(profile["minimum"] is not None for profile in profiles)
    some_missing = any(profile["missing_periods"] for profile in profiles)
    status = (
        "insufficient_data"
        if not any_min
        else "partial"
        if some_missing
        else "computed"
    )
    currency, factor = measure
    return {
        "status": status,
        "reason": "values_unavailable" if not any_min else None,
        "axis_id": axis,
        "grain": window[0]["grain"],
        "period_ids": [item["period_id"] for item in window],
        "currency": currency,
        "scale_factor": _number(factor),
        "profiles": profiles,
    }


def _closing_rows(rows: Sequence[_Row]) -> dict[str, _Row]:
    return {
        row["row_key"]: row
        for row in rows
        if row.get("row_key")
        and row.get("kind") == "fact"
        and not row.get("check_row")
        and normalize_label(str(row.get("label") or "")) in _CLOSING_LABELS
    }


def _requested_keys(
    query: CashProfileQuery,
) -> tuple[bool, list[str], _Row | None]:
    pairs = query.before_row_key is not None or query.after_row_key is not None
    if pairs and (not query.before_row_key or not query.after_row_key or query.row_key):
        return pairs, [], _unavailable("both_financing_rows_required")
    if pairs and query.before_row_key == query.after_row_key:
        return pairs, [], _unavailable("distinct_financing_rows_required")
    selected_keys = (
        [str(query.before_row_key), str(query.after_row_key)]
        if pairs
        else ([query.row_key] if query.row_key else [])
    )
    return pairs, selected_keys, None


def _cash_windows(
    periods: Sequence[_Row], query: CashProfileQuery
) -> dict[str, list[_Row]]:
    time_periods: dict[str, list[_Row]] = defaultdict(list)
    for period in periods:
        if period.get("axis_id") and period.get("axis_kind") == "time":
            time_periods[period["axis_id"]].append(period)
    return {
        axis: window
        for axis, group in time_periods.items()
        if (not query.axis_id or axis == query.axis_id)
        and (window := _window(group, query)) is not None
    }


def _cash_series(
    facts: Sequence[_Row],
    by_key: dict[str, _Row],
    windows: dict[str, list[_Row]],
) -> dict[tuple[str, str], dict[str, list[_Row]]]:
    by_series: dict[tuple[str, str], dict[str, list[_Row]]] = defaultdict(
        lambda: defaultdict(list)
    )
    windows_keys = {
        axis: {item["period_id"] for item in window} for axis, window in windows.items()
    }
    for fact in facts:
        key, axis, period = (
            fact.get("row_key"),
            fact.get("axis_id"),
            fact.get("period_id"),
        )
        if (
            isinstance(key, str)
            and isinstance(axis, str)
            and isinstance(period, str)
            and key in by_key
            and fact.get("axis_kind") != "params"
            and period in windows_keys.get(axis, ())
        ):
            by_series[key, axis][period].append(fact)
    return by_series


def _choose_cash_selection(
    selected_keys: list[str],
    by_key: dict[str, _Row],
    by_series: dict[tuple[str, str], dict[str, list[_Row]]],
    windows: dict[str, list[_Row]],
) -> tuple[list[str], str] | _Row:
    comparable = {
        axis for axis, window in windows.items() if _comparable_window(window)
    }
    if not selected_keys:
        return _choose_unspecified_cash(by_key, by_series, comparable)
    eligible = [
        {axis for key, axis in by_series if key == selected}
        for selected in selected_keys
    ]
    common = set.intersection(*eligible)
    if not common:
        return _unavailable("incomparable_axis")
    common &= comparable
    if not common:
        return _unavailable("incomparable_window")
    if len(common) != 1:
        return _unavailable("ambiguous_axis")
    return selected_keys, next(iter(common))


def _choose_unspecified_cash(
    by_key: dict[str, _Row],
    by_series: dict[tuple[str, str], dict[str, list[_Row]]],
    comparable: set[str],
) -> tuple[list[str], str] | _Row:
    candidates = [
        (key, axis)
        for key, axis in sorted(by_series)
        if _measure(by_key[key]) is not None
        and any(
            _available(items)[0] is not None for items in by_series[key, axis].values()
        )
    ]
    if not candidates:
        return _unavailable("closing_cash_unavailable")
    candidates = [(key, axis) for key, axis in candidates if axis in comparable]
    if not candidates:
        return _unavailable("incomparable_window")
    if len(candidates) > 1:
        return {
            "status": "selection_required",
            "reason": "ambiguous_closing_cash",
            "profiles": [],
            "candidates": [
                {
                    "row_key": key,
                    "axis_id": axis,
                    "label": by_key[key]["label"],
                    "sheet": by_key[key].get("sheet"),
                    "label_path": by_key[key].get("label_path_text"),
                }
                for key, axis in candidates
            ],
        }
    key, axis = candidates[0]
    return [key], axis


def _unavailable(reason: str) -> _Row:
    return {"status": "insufficient_data", "reason": reason, "profiles": []}


def _measure(row: _Row) -> tuple[str, Decimal] | None:
    currency = str(row.get("currency") or "").strip().upper()
    scale = parse_decimal_text(row.get("scale_factor"))
    if (
        row.get("unit") != "money"
        or row.get("unit_per")
        or not currency
        or scale is None
        or not scale.is_finite()
        or scale <= 0
    ):
        return None
    return currency, scale


def _window(periods: list[_Row], query: CashProfileQuery) -> list[_Row] | None:
    if any(
        not isinstance(item.get("period_index"), int) or not item.get("period_id")
        for item in periods
    ):
        return None
    ordered = sorted(periods, key=lambda item: item["period_index"])
    ids = [item["period_id"] for item in ordered]
    if len(ids) != len(set(ids)):
        return None
    if (
        query.start_period is not None
        and query.start_period not in ids
        or query.end_period is not None
        and query.end_period not in ids
    ):
        return None
    start = ids.index(query.start_period) if query.start_period is not None else 0
    end = ids.index(query.end_period) if query.end_period is not None else len(ids) - 1
    return ordered[start : end + 1] or None


def _comparable_window(window: list[_Row]) -> bool:
    grain = {item.get("grain") for item in window}
    markers = {item.get("period_marker") or None for item in window}
    bases = {item.get("period_key_base") or item["period_id"] for item in window}
    return (
        len(grain) == 1
        and not grain & {None, "", "unknown"}
        and len(markers) == 1
        and len(bases) == len(window)
        and all(
            item.get("period_start") is not None
            and item.get("period_end") is not None
            and item["period_start"] <= item["period_end"]
            for item in window
        )
        and all(
            left["period_index"] + 1 == right["period_index"]
            and right["period_start"] - left["period_end"] == timedelta(days=1)
            for left, right in pairwise(window)
        )
    )


def _scope(row: _Row) -> set[str]:
    text = (
        " ".join(
            str(row.get(field) or "")
            for field in ("sheet", "label_path_text", "parent_label")
        )
        .casefold()
        .replace("ё", "е")
    )
    return {
        scenario_of(row),
        *(key for key, pattern in _SCOPE_WORDS.items() if re.search(pattern, text)),
    }


def _same_scope(
    selected: list[_Row],
    series: list[dict[str, list[_Row]]],
    rows: Sequence[_Row],
    facts: Sequence[_Row],
    links: Sequence[_Row],
    axis: str,
) -> bool:
    before, after = selected
    if (
        not before.get("sheet")
        or before["sheet"] != after.get("sheet")
        or _scope(before) != _scope(after)
    ):
        return False
    paths = [
        str(row.get("label_path_text") or "").rpartition(" › ")[0] for row in selected
    ]
    parents = [normalize_label(str(row.get("parent_label") or "")) for row in selected]
    if (
        before.get("block_id")
        and before["block_id"] == after.get("block_id")
        and paths[0] == paths[1]
        and parents[0] == parents[1]
    ):
        return True

    # Explicitly selected rows in separate blocks still need structural evidence.
    # Both closures can add the same original cash movement, possibly via a local
    # adjusted subtotal. Do not accept a mention used only as an IF condition.
    rows_by_key = {row.get("row_key"): row for row in rows}
    indexed: dict[str, list[_Row]] = defaultdict(list)
    for fact in facts:
        if fact.get("axis_id") == axis and fact.get("cell_id"):
            indexed[fact["cell_id"]].append(fact)
    edges: dict[str, list[_Row]] = defaultdict(list)
    for link in links:
        if link.get("cell") in indexed:
            edges[link["cell"]].append(link)
    witnessed = False
    for period in sorted(set(series[0]) & set(series[1])):
        left, _ = _available(series[0][period])
        right, _ = _available(series[1][period])
        if not left or not right:
            continue
        left_steps = _addends(left.cell, period, edges, indexed)
        right_steps = _addends(right.cell, period, edges, indexed)
        if left.cell in right_steps:
            witnessed = True
            continue
        via = set().union(
            *(_addends(cell, period, edges, indexed) for cell in right_steps)
        )
        for cell in left_steps & (right_steps | via):
            row = rows_by_key.get(indexed[cell][0].get("row_key"), {})
            if (
                normalize_label(str(row.get("label") or "")) in _NET_LABELS
                and _scope(row) == _scope(before)
                and _measure(row) == _measure(before)
                and row.get("sheet") == before.get("sheet")
            ):
                witnessed = True
                break
        else:
            return False
    return witnessed


def _addends(
    cell: str,
    period: str,
    edges: dict[str, list[_Row]],
    indexed: dict[str, list[_Row]],
) -> set[str]:
    links = edges.get(cell, [])
    forms = {edge.get("formula") for edge in links}
    if len(forms) != 1 or any(edge.get("truncated") for edge in links):
        return set()
    targets = {
        ref
        for edge in links
        if (ref := edge.get("ref_cell"))
        and len(indexed.get(ref, ())) == 1
        and indexed[ref][0].get("period_id") == period
    }
    result = set()
    for target in targets:
        if signed_refs(next(iter(forms)), cell, {target}) == ((target, 1),):
            result.add(target)
    return result


def _available(facts: list[_Row]) -> tuple[_Point | None, str | None]:
    if len(facts) != 1:
        return None, "ambiguous_value" if facts else "value_unavailable"
    fact = facts[0]
    raw = parse_decimal_text(fact.get("value_raw"))
    if (
        not fact.get("cell_id")
        or fact.get("value_status") not in _VALUE_STATUSES
        or raw is None
        or not raw.is_finite()
        or fact["value_status"] == "zero_explicit"
        and raw != 0
    ):
        return None, "value_unavailable"
    return _Point(fact["period_id"], fact["cell_id"], raw, fact["value_status"]), None


def _number(value: Decimal) -> str:
    return "0" if value == 0 else format(value, "f")


def _one_profile(
    role: str,
    row: _Row,
    series: dict[str, list[_Row]],
    window: list[_Row],
) -> _Row:
    points: list[_Point] = []
    missing = []
    for item in window:
        period = item["period_id"]
        point, reason = _available(series.get(period, []))
        if point is None:
            missing.append({"period_id": period, "reason": reason})
        else:
            points.append(point)
    minimum = min((point.raw for point in points), default=None)
    return {
        "role": role,
        "role_source": "row_label" if role == "reported" else "request",
        "row_key": row["row_key"],
        "label": row["label"],
        "label_path": row.get("label_path_text"),
        "sheet": row.get("sheet"),
        "binding_key": row.get("binding_key"),
        "minimum": _number(minimum) if minimum is not None else None,
        "shortfall_depth": _number(max(Decimal(0), minimum.copy_negate()))
        if minimum is not None
        else None,
        "observed_count": len(points),
        "missing_periods": missing,
        "citations": [
            {
                "period_id": point.period,
                "cell_id": point.cell,
                "value": _number(point.raw),
                "value_status": point.status,
            }
            for point in points
            if point.raw == minimum
        ],
    }
