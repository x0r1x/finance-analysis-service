"""debt amounts."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from finance_analysis.domain.calculation.coverage.engine.metrics import (
    figure as _figure,
)
from finance_analysis.domain.mapping import declared_concept
from finance_analysis.domain.mapping import figure_taken as _figure_taken

from .debt_dates import foreign_source as _foreign_source
from .debt_dates import on_date as _on_date
from .debt_dates import same_date as _same_date
from .debt_lease_parse import REQUIRED_SUBACCOUNTS as _REQUIRED_SUBACCOUNTS
from .debt_lease_parse import confirmed_zero as _confirmed_zero
from .debt_lease_parse import historical_lease_kind as _historical_lease_kind
from .debt_lease_parse import lease_kind as _lease_kind
from .debt_lease_parse import lease_source as _lease_source
from .debt_lease_parse import lease_subaccount_net as _lease_subaccount_net
from .debt_lease_parse import part_of_total as _part_of_total
from .debt_measure import UNIT_CONFLICT as _UNIT_CONFLICT
from .debt_measure import any_unit as _any_unit
from .debt_measure import compatible_units as _compatible_units
from .debt_measure import has_known_amount_unit as _has_known_amount_unit
from .debt_measure import invalid_normalized_amount as _invalid_normalized_amount
from .debt_measure import measurement_fact as _measurement_fact
from .debt_measure import scaled as _scaled
from .debt_measure import unit_scale as _unit_scale
from .debt_text import BOUND as _BOUND
from .debt_text import FORM_CODES as _FORM_CODES
from .debt_text import LEASE_CONCEPTS as _LEASE_CONCEPTS
from .debt_text import code as _code
from .debt_text import evidence as _evidence
from .debt_text import label as _label
from .debt_text import text as _text

_DASH = frozenset({"-", "—", "–", "−"})


_CONFLICT = object()


def _dated_amount(
    row: dict, period: dict, by_row, ends: dict, *, lease_dash: bool = True
):
    """Число строки на дату. Прочерк — ноль только у аренды. Пустая ячейка — не ноль.

    Чтение не отмечает ячейку: в расчёт попадёт только выбранный состав.
    """

    found = []
    scale = _unit_scale(row)
    own = by_row.get(row.get("row_key"), ())
    for fact in own:
        if not _on_date(fact, period, ends) or _foreign_source(fact, period):
            continue
        if fact.get("disclosure_unit_conflict"):
            return _UNIT_CONFLICT
        number = _figure_taken(_measurement_fact(fact, scale))[0]
        if number is not None:
            if _invalid_normalized_amount(row, fact):
                return _UNIT_CONFLICT
            found.append(number)
    if len(set(found)) > 1:
        return _CONFLICT
    if found:
        return found[0]
    if not lease_dash or declared_concept(row) not in _LEASE_CONCEPTS:
        return None
    for fact in own:
        if not _on_date(fact, period, ends) or _foreign_source(fact, period):
            continue
        if str(fact.get("display") or "").strip() in _DASH:
            return Decimal(0)
    return None


def _borrowings(period, periods, facts, bindings):
    long_rows = _bound(bindings, "borrowings_lt")
    short_rows = _bound(bindings, "borrowings_st")
    total_rows = _bound(bindings, "borrowings_total")
    parts = []
    missing = []
    inferred = []
    conflict = False
    anomaly = False
    amount = Decimal(0)
    found_line = False
    for concept, rows in (("borrowings_lt", long_rows), ("borrowings_st", short_rows)):
        value, problem, flagged, cells, scaled = _stock(period, periods, facts, rows)
        if problem == "conflict":
            conflict = True
        if flagged:
            anomaly = True
        if value is None and not rows:
            zero = _inferred_zero(period, periods, facts, bindings, concept)
            if zero is not None:
                inferred.append(concept)
                parts.append(
                    {
                        "role": concept,
                        "value": "0",
                        "source": "inferred_zero",
                        "cells": [],
                        "scaled": False,
                    }
                )
                found_line = True
                continue
            missing.append(concept)
            continue
        if value is None:
            missing.append(concept)
            continue
        amount += value
        found_line = True
        parts.append(
            {
                "role": concept,
                "value": _text(value),
                "source": _code(rows),
                "cells": cells,
                "scaled": scaled,
            }
        )
    if (
        not found_line
        and total_rows
        and "borrowings_lt" in missing
        and "borrowings_st" in missing
    ):
        value, problem, flagged, cells, scaled = _stock(
            period, periods, facts, total_rows
        )
        if problem == "conflict":
            conflict = True
        anomaly = anomaly or flagged
        if value is not None:
            missing = [
                name
                for name in missing
                if name not in {"borrowings_lt", "borrowings_st"}
            ]
            amount += value
            parts.append(
                {
                    "role": "borrowings_total",
                    "value": _text(value),
                    "source": "total",
                    "cells": cells,
                    "granularity": "total",
                    "scaled": scaled,
                }
            )
    return amount if not missing else None, missing, inferred, conflict, anomaly, parts


def _inferred_zero(period, periods, facts, bindings, concept: str):
    total_concept = (
        "section_lt_total" if concept == "borrowings_lt" else "section_st_total"
    )
    marker = (
        "долгосрочные обязательства"
        if concept == "borrowings_lt"
        else "краткосрочные обязательства"
    )
    totals = _bound(bindings, total_concept)
    if not totals:
        return None
    total, problem, _flag, _cells, _scaled_amount = _stock(
        period, periods, facts, totals
    )
    if total is None or problem:
        return None
    others = Decimal(0)
    seen = False
    for row in bindings:
        if row.get("row_key") in {item.get("row_key") for item in totals}:
            continue
        blob = _label(row)
        if marker not in blob and "раздел iv" not in blob and "раздел v" not in blob:
            continue
        if (
            concept == "borrowings_lt"
            and "долгосроч" not in blob
            and "раздел iv" not in blob
        ):
            continue
        if (
            concept == "borrowings_st"
            and "краткосроч" not in blob
            and "раздел v" not in blob
        ):
            continue
        value, problem, _flag, _cells, _scaled_amount = _stock(
            period, periods, facts, [row]
        )
        if value is None or problem:
            return None
        others += value
        seen = True
    if seen and others == total:
        return Decimal(0)
    return None


def _lease(
    period,
    periods,
    facts,
    bindings,
    standard: str,
    flag: bool,
    *,
    historical: bool = False,
):
    if standard == "gaap":
        return _gaap_lease(period, periods, facts, bindings, flag)
    rows = _bound(bindings, "lease_liability")
    if not rows:
        if _confirmed_zero(bindings):
            part: dict[str, object] = {
                "role": "lease_liability",
                "value": "0",
                "source": "confirmed_zero",
                "measurement": None,
                "cells": [],
                "scaled": False,
            }
            return Decimal(0), [], False, part
        return None, ["lease_liability"], False, {}
    value, measurement, source, anomaly, conflict, cells, missing_subs = _lease_amount(
        period, periods, facts, rows, historical=historical
    )
    if missing_subs:
        return (
            None,
            missing_subs,
            anomaly,
            {
                "role": "lease_liability",
                "value": None,
                "source": source,
                "measurement": measurement,
                "cells": cells,
                "scaled": False,
                "missing_subaccounts": missing_subs,
            },
        )
    if conflict:
        return (
            None,
            [],
            anomaly,
            {
                "role": "lease_liability",
                "value": None,
                "source": source,
                "conflict": True,
                "cells": cells,
            },
        )
    if value is None:
        return None, ["lease_liability"], anomaly, {}
    part = {
        "role": "lease_liability",
        "value": _text(value),
        "source": source,
        "measurement": measurement,
        "cells": cells,
        "scaled": _scaled(rows),
    }
    return value, [], anomaly, part


def _gaap_lease(period, periods, facts, bindings, flag: bool):
    finance_rows = _bound(bindings, "finance_lease_liability")
    operating_rows = _bound(bindings, "operating_lease_liability")
    finance, fin_problem, fin_flag, fin_cells, _fin_scaled = _stock(
        period, periods, facts, finance_rows
    )
    operating, op_problem, op_flag, op_cells, _op_scaled = _stock(
        period, periods, facts, operating_rows
    )
    missing = []
    if finance is None:
        missing.append("finance_lease_liability")
    # Выключенная операционная аренда остаётся в разборе и не меняет статус, конфликт и знак.
    if flag and op_problem != "conflict" and operating is None:
        missing.append("operating_lease_liability")
    conflict = fin_problem == "conflict" or (flag and op_problem == "conflict")
    anomaly = fin_flag or (flag and op_flag)
    amount = None
    if not missing and not conflict and finance is not None:
        amount = finance
        if flag and operating is not None:
            amount += operating
    extra = []
    if finance is not None:
        extra.append(
            {
                "role": "finance_lease_liability",
                "value": _text(finance),
                "source": "asc_842",
                "cells": fin_cells,
                "scaled": _scaled(finance_rows),
            }
        )
    if operating_rows:
        extra.append(
            {
                "role": "operating_lease_liability",
                "value": None if operating is None else _text(operating),
                "source": "asc_842",
                "cells": op_cells,
                "included": flag,
                "scaled": _scaled(operating_rows),
            }
        )
    part = {
        "role": "lease_gaap",
        "value": None if amount is None else _text(amount),
        "source": "asc_842",
        "measurement": None,
        "cells": [*fin_cells, *op_cells] if flag else fin_cells,
        "conflict": conflict,
        "parts": extra,
    }
    return amount, missing, anomaly, part


def _take_lease_bucket(bucket, grouped, period, periods, facts, *, historical: bool):
    if historical:
        value, problem, flagged, cells, _scaled_amount = _stock(
            period, periods, facts, grouped[bucket]
        )
        if value in (None, Decimal(0)) and problem is None:
            dashes = [
                dash
                for row in grouped[bucket]
                if (dash := _dash_zero([row], period, periods, facts)) is not None
            ]
            if dashes:
                cells.extend(dash["cell_id"] for dash in dashes if dash.get("cell_id"))
                return Decimal(0), flagged, cells, False
        return value, flagged, cells, problem == "conflict"
    values = []
    cells = []
    flagged = False
    for row in grouped[bucket]:
        value, problem, flag, row_cells, _scaled_amount = _stock(
            period, periods, facts, [row]
        )
        if problem == "conflict":
            return None, True, row_cells, True
        if flag:
            flagged = True
        if value is not None:
            values.append(value)
            cells.extend(row_cells)
    if not values:
        return None, flagged, cells, False
    return sum(values, Decimal(0)), flagged, cells, False


def _lease_subaccounts(grouped, take, period, periods, facts):
    # shortcut: дебет 76.07.5 и 76.07.9 вычитается по модулю, живую книгу сверяет E1.
    # Все четыре субсчёта обязательны. Нет строки или нет числа — не ноль.
    pieces = {}
    cells = []
    conflict = False
    missing = []
    anomaly = False
    for key in _REQUIRED_SUBACCOUNTS:
        code = f"76.07.{key}"
        if not grouped[key]:
            missing.append(code)
            continue
        value, flagged, row_cells, row_conflict = take(key)
        anomaly = anomaly or flagged
        cells.extend(row_cells)
        if row_conflict:
            conflict = True
            continue
        if value is None:
            dash = _dash_zero(grouped[key], period, periods, facts)
            if dash is not None:
                value = Decimal(0)
                if cell := dash.get("cell_id"):
                    cells.append(cell)
        if value is None:
            missing.append(code)
            continue
        pieces[key] = value
    if missing:
        return None, "pv_hypothesis", "76", anomaly, False, cells, missing
    if conflict:
        return None, "pv_hypothesis", "76", anomaly, True, cells, []
    amount = _lease_subaccount_net(pieces[key] for key in _REQUIRED_SUBACCOUNTS)
    return amount, "pv_hypothesis", "76", anomaly, False, cells, []


def _lease_amount(period, periods, facts, rows, *, historical: bool = False):
    grouped = defaultdict(list)
    for row in rows:
        key = _historical_lease_kind(row) if historical else _lease_kind(row)
        grouped[key].append(row)
    anomaly = False

    def take(bucket: str):
        return _take_lease_bucket(
            bucket, grouped, period, periods, facts, historical=historical
        )

    if any(grouped[key] for key in _REQUIRED_SUBACCOUNTS):
        return _lease_subaccounts(grouped, take, period, periods, facts)
    if historical and not grouped["total"]:
        long, long_flag, long_cells, long_conflict = take("long")
        short, short_flag, short_cells, short_conflict = take("short")
        value = None if long is None or short is None else long + short
        return (
            value,
            "as_reported",
            _lease_source(rows),
            long_flag or short_flag,
            long_conflict or short_conflict,
            long_cells + short_cells,
            [],
        )
    if grouped["total"] and grouped["part"]:
        uncovered = [
            row
            for row in grouped["part"]
            if not any(_part_of_total(row, total) for total in grouped["total"])
        ]
        if not uncovered:
            value, flagged, cells, row_conflict = take("total")
            return (
                value,
                "as_reported",
                _lease_source(rows),
                anomaly or flagged,
                row_conflict,
                cells,
                [],
            )
        saved = grouped["part"]
        grouped["part"] = uncovered
        part_value, part_flag, part_cells, part_conflict = take("part")
        grouped["part"] = saved
        total_value, total_flag, total_cells, total_conflict = take("total")
        conflict = part_conflict or total_conflict
        present = [value for value in (total_value, part_value) if value is not None]
        value = None if conflict or not present else sum(present, Decimal(0))
        return (
            value,
            "as_reported",
            _lease_source(rows),
            anomaly or total_flag or part_flag,
            conflict,
            total_cells + part_cells,
            [],
        )
    bucket = "part" if grouped["part"] else "total"
    value, flagged, cells, row_conflict = take(bucket)
    return (
        value,
        "as_reported",
        _lease_source(rows),
        anomaly or flagged,
        row_conflict,
        cells,
        [],
    )


def _dash_zero(
    rows: list[dict], period: dict, periods: list[dict], facts: list[dict]
) -> dict | None:
    """Прочерк в существующей ячейке — подтверждённый ноль, не пропуск строки."""

    end = period.get("period_end")
    for row in rows:
        for fact in facts:
            if fact.get("row_key") != row.get("row_key"):
                continue
            if not _same_date(fact, period, periods, end):
                continue
            if _figure(fact) is not None:
                continue
            if str(fact.get("display") or "").strip() in _DASH:
                return fact
    return None


def _stock(period, periods, facts, rows):
    """Одно число на дату. Одинаковые значения схлопываются, разные — конфликт."""

    if not rows:
        return None, None, False, [], False
    end = period.get("period_end")
    found: list[tuple[Decimal, bool, str]] = []
    known_scale = _any_unit(rows)
    all_measured = True
    for row in rows:
        scale = _unit_scale(row)
        monetary = _compatible_units([row])
        for fact in facts:
            if fact.get("row_key") != row.get("row_key"):
                continue
            if not _same_date(fact, period, periods, end):
                continue
            measured = _measurement_fact(fact, scale)
            number = _figure_taken(measured)[0]
            if number is None:
                continue
            if not monetary or _invalid_normalized_amount(row, fact):
                return None, "unit", False, [], False
            display = str(fact.get("display") or "")
            anomaly = number < 0 or display.strip().startswith(("(", "-"))
            copied_scale = fact.get("disclosure_scale") is not None
            if scale is None and known_scale and not copied_scale:
                return None, "unit", False, [], False
            all_measured &= copied_scale or _has_known_amount_unit(row)
            _figure(measured)
            cell = str(fact.get("cell_id") or "")
            found.append((number, anomaly, cell))
    if not found:
        if known_scale and any(_unit_scale(row) is None for row in rows):
            return None, "unit", False, [], False
        return None, None, False, [], False
    amounts = {item[0] for item in found}
    if len(amounts) > 1:
        return (
            None,
            "conflict",
            any(item[1] for item in found),
            [item[2] for item in found if item[2]],
            False,
        )
    return (
        found[0][0],
        None,
        any(item[1] for item in found),
        [item[2] for item in found if item[2]],
        all_measured,
    )


def _bound(bindings: list[dict], concept: str) -> list[dict]:
    return [
        row
        for row in bindings
        if declared_concept(row) == concept and row.get("status") in _BOUND
    ]


def _form_seen(bindings: list[dict]) -> bool:
    for row in bindings:
        code = _evidence(row).get("line_code")
        if code in _FORM_CODES:
            return True
        text = _label(row)
        if any(
            needle in text
            for needle in (
                "0710001",
                "долгосрочные обязательства",
                "краткосрочные обязательства",
                "раздел iv",
                "раздел v",
            )
        ):
            return True
    return False


CONFLICT = _CONFLICT


DASH = _DASH


borrowings = _borrowings


bound = _bound


dash_zero = _dash_zero


dated_amount = _dated_amount


form_seen = _form_seen


gaap_lease = _gaap_lease


inferred_zero = _inferred_zero


lease = _lease


lease_amount = _lease_amount


stock = _stock

__all__ = [
    "CONFLICT",
    "DASH",
    "borrowings",
    "bound",
    "dash_zero",
    "dated_amount",
    "form_seen",
    "gaap_lease",
    "inferred_zero",
    "lease",
    "lease_amount",
    "stock",
]
