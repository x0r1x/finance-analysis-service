"""period formula."""

from __future__ import annotations

import re
from typing import Any

from .period_dates import as_date as _as_date
from .period_dates import sums_formula as _sums_formula
from .period_dates import year_of as _year_of

_QUARTER_DIFFERENCE = re.compile(
    r'^=IF\(R(?:\d+|\[-?\d+\])C(?:\[0\])?="1",'
    r"(?P<source>R(?:\d+|\[-?\d+\]))C(?:\[0\])?,"
    r"(?P=source)C(?:\[0\])?-(?P=source)C\[-1\]\)$"
)


_QUARTER_STATEMENT = re.compile(
    r"\b(?:за\s+(?:кв\.|квартал\b)|for the quarter\b|quarterly\b)", re.IGNORECASE
)


def _ltm_formula(
    row: dict,
    formulas: Any,
    calendar: dict | None,
    series: dict | None,
) -> bool:
    """Скользящая сумма последних четырёх кварталов или двенадцати месяцев.

    Полное окно требуется с той колонки, где уже есть четыре квартала или
    двенадцать месяцев. Более ранние колонки могут складывать более короткий
    префикс той же строки или одной строки-источника. Хотя бы одно полное окно
    переходит через границу года и не сбрасывается в январе.
    """

    if not calendar:
        return False
    grain, keys = _period_keys(series, calendar)
    width = {"quarter": 4, "month": 12}.get(grain or "")
    if not width or not keys:
        return False
    located = formulas.located
    by_period = formulas.formulas(str(row.get("row_key") or ""))
    crossed = False
    for axis, period_id in keys:
        order = _axis_order(calendar, axis)
        ids = [item[1] for item in order]
        if str(period_id) not in ids:
            return False
        index = ids.index(str(period_id))
        if index + 1 < width:
            expected = ids[: index + 1]
        else:
            expected = ids[index + 1 - width : index + 1]
        formulas = by_period.get(str(period_id)) or []
        if not any(_matches_window(formula, located, expected) for formula in formulas):
            return False
        if len(expected) < width:
            continue
        years = {_year_of(meta) for _index, pid, meta in order if pid in expected}
        years.discard(None)
        if len(years) >= 2:
            crossed = True
    return crossed


def _ytd_formula(
    row: dict,
    formulas: Any,
    calendar: dict | None,
    series: dict | None,
) -> bool:
    """Нарастающий итог по формуле этой строки или одной строки-источника.

    Либо каждый период после первого в году прибавляет предыдущую ячейку, либо
    колонка квартала k складывает первые k периодов одной строки-источника и
    в следующем году начинается заново. Номер квартала может стоять в заголовке
    колонки: ветка IF или CHOOSE, либо растущий диапазон SUM. Одной такой ячейки
    мало. Копирование предыдущей ячейки без сложения — перенос остатка или
    штопор, а не нарастающий итог.
    """

    if not calendar:
        return False
    grain, keys = _period_keys(series, calendar)
    if not grain or not keys:
        return False
    row_key = str(row.get("row_key") or "")
    located = formulas.located
    by_period = formulas.formulas(row_key)
    if _copies_previous(by_period, row_key, located, calendar):
        return False
    if _running_add(by_period, row_key, located, calendar, keys):
        return True
    return _prefix_sum(by_period, located, calendar, keys)


def _running_add(
    by_period: dict, row_key: str, located: dict, calendar: dict, keys: set[tuple]
) -> bool:
    """Каждый период после первого в году прибавляет предыдущую ячейку этой строки."""

    wanted = {(str(axis), str(period_id)) for axis, period_id in keys}
    by_axis: dict[str, list[tuple[int, str, dict]]] = {}
    for (axis, period_id), meta in calendar.items():
        if (str(axis), str(period_id)) not in wanted:
            continue
        by_axis.setdefault(str(axis), []).append(
            (int(meta.get("period_index") or 0), str(period_id), meta)
        )
    qualified = False
    for items in by_axis.values():
        items.sort()
        order = [period_id for _index, period_id, _meta in items]
        previous = {
            period_id: order[index - 1]
            for index, period_id in enumerate(order)
            if index
        }
        years: dict[int, list[str]] = {}
        for _index, period_id, meta in items:
            year = _year_of(meta)
            if year is None:
                continue
            years.setdefault(year, []).append(period_id)
        for period_ids in years.values():
            if len(period_ids) < 2:
                continue
            flags = [
                _adds_previous(
                    by_period.get(period_id) or [],
                    row_key,
                    previous.get(period_id),
                    located,
                )
                for period_id in period_ids
            ]
            if flags[0] or not all(flags[1:]):
                return False
            qualified = True
    return qualified


def _prefix_sum(
    by_period: dict, located: dict, calendar: dict, keys: set[tuple]
) -> bool:
    """Сумма с начала года по одной строке. Следующий год эту сумму не продолжает.

    Если в новом году есть число, его формула должна начинаться в этом году.
    Ссылка на прошлый год оставляет строку `period`.
    """

    by_axis: dict[str, list[str]] = {}
    for axis, period_id in keys:
        by_axis.setdefault(str(axis), []).append(str(period_id))
    qualified = False
    for axis, period_ids in by_axis.items():
        order = _axis_order(calendar, axis)
        years: dict[int, list[str]] = {}
        for period_id in period_ids:
            meta = next((meta for _index, pid, meta in order if pid == period_id), None)
            year = _year_of(meta) if meta else None
            if year is None:
                return False
            years.setdefault(year, []).append(period_id)
        for year, ids in years.items():
            year_ids = [pid for _index, pid, meta in order if _year_of(meta) == year]
            grew = False
            for period_id in ids:
                if period_id not in year_ids:
                    return False
                prefix = year_ids[: year_ids.index(period_id) + 1]
                formulas = by_period.get(period_id) or []
                current = next(
                    (item for _index, pid, item in order if pid == period_id), None
                )
                quarter = _quarter_number(current)
                matched = any(
                    _covers_prefix(
                        formula, located, prefix, calendar, quarter=quarter, year=year
                    )
                    for formula in formulas
                )
                if len(prefix) < 2:
                    if formulas and not matched:
                        return False
                    continue
                if not matched:
                    return False
                grew = True
            if grew:
                qualified = True
            elif len(ids) >= 2:
                return False
    return qualified


def _quarter_number(meta: dict | None) -> int | None:
    """Номер квартала по концу периода, иначе по тексту заголовка «N кв.»."""

    if not meta:
        return None
    grain = str(meta.get("grain") or "").lower()
    end = _as_date(meta.get("period_end"))
    if end is not None and grain == "quarter":
        return (end.month - 1) // 3 + 1
    match = re.match(r"\s*(\d+)\s*кв", str(meta.get("header_text") or "").casefold())
    if match is None:
        return None
    number = int(match.group(1))
    if 1 <= number <= 4:
        return number
    return None


def _quarter_slots(calendar: dict, year: int, quarter: int) -> list[tuple]:
    """Концы кварталов 1..`quarter` этого года. Ось значения не имеет."""

    found = []
    seen: set[tuple] = set()
    for meta in (calendar or {}).values():
        if _year_of(meta) != year:
            continue
        number = _quarter_number(meta)
        if number is None or not 1 <= number <= quarter:
            continue
        end = _as_date(meta.get("period_end"))
        if end is None:
            continue
        slot = ("end", end)
        if slot in seen:
            continue
        seen.add(slot)
        found.append(slot)
    return sorted(found)


def _covers_prefix(
    formula: dict,
    located: dict,
    prefix: list[str],
    calendar: dict,
    *,
    quarter: int | None = None,
    year: int | None = None,
) -> bool:
    """Колонка k складывает первые k периодов одной строки-источника.

    IF и CHOOSE, в том числе «ЕСЛИ» и «ВЫБОР», смотрят ветку номера квартала.
    Номер квартала может стоять в ячейке другой строки. Источник может быть
    на другом листе: периоды сравниваются по дате, а не по тексту ключа.
    Голая ссылка первого квартала — сумма из одного периода.
    """

    text = str(formula.get("formula") or "")
    number = quarter if quarter is not None else len(prefix)
    slots = (
        _quarter_slots(calendar, year, number)
        if year is not None and quarter is not None
        else None
    )
    if _is_choice(text):
        branch = _branch_for_quarter(text, number)
        refs = _branch_cells(branch, str(formula.get("cell") or "")) if branch else []
        if refs and _periods_are_prefix(refs, located, prefix, calendar, slots=slots):
            return True
        if refs:
            return False
    if len(prefix) > 1 and not _sums_formula(formula) and not _is_choice(text):
        return False
    return _periods_are_prefix(
        list(formula.get("refs") or []), located, prefix, calendar, slots=slots
    )


def _periods_are_prefix(
    refs: list[str],
    located: dict,
    prefix: list[str],
    calendar: dict,
    *,
    slots: list[tuple] | None = None,
) -> bool:
    by_row: dict[str, list[str]] = {}
    current = _slot(calendar, prefix[-1])
    for ref in refs:
        target = located.get(ref)
        if target is None:
            continue
        row_key, period_id = target
        by_row.setdefault(str(row_key), []).append(str(period_id))
    wanted = (
        list(slots)
        if slots
        else sorted(_slot(calendar, period_id) for period_id in prefix)
    )
    matched = [
        row
        for row, periods in by_row.items()
        if sorted(_slot(calendar, period_id) for period_id in periods) == wanted
    ]
    if len(matched) != 1:
        return False
    for row, periods in by_row.items():
        if row in matched:
            continue
        if any(_slot(calendar, period_id) != current for period_id in periods):
            return False
    return True


def _slot(calendar: dict, period_id: str) -> tuple:
    """Период для сравнения между листами: дата конца, иначе сам ключ."""

    for (_axis, pid), meta in (calendar or {}).items():
        if str(pid) != str(period_id):
            continue
        end = _as_date((meta or {}).get("period_end"))
        if end is not None:
            return ("end", end)
    return ("id", str(period_id))


def _is_choice(text: str) -> bool:
    folded = text.casefold().replace("ё", "е")
    return any(token in folded for token in ("if(", "choose(", "если(", "выбор("))


def _branch_for_quarter(text: str, quarter: int) -> str | None:
    """Ветка IF или CHOOSE для квартала с номером `quarter` внутри года."""

    body = text.strip()
    if body.startswith("="):
        body = body[1:].strip()
    choose = _call_args(body, "CHOOSE") or _call_args(body, "ВЫБОР")
    if choose is not None:
        if (
            quarter < 1
            or len(choose) <= quarter
            or not (_CELL_FIND.search(choose[0]) or _R1C1_FIND.search(choose[0]))
        ):
            return None
        return choose[quarter]
    return _if_branch(body, quarter)


def _if_branch(text: str, quarter: int) -> str | None:
    args = _call_args(text, "IF") or _call_args(text, "ЕСЛИ")
    if not args or len(args) < 2:
        return None
    number = _compared_number(args[0])
    if number == quarter:
        return args[1]
    if len(args) < 3:
        return None
    nested = _if_branch(args[2], quarter)
    if nested is not None:
        return nested
    if (
        number is not None
        and quarter == number + 1
        and _call_args(args[2], "IF") is None
    ):
        return args[2]
    return None


def _compared_number(condition: str) -> int | None:
    """Номер квартала в условии: `=1` или `="1"`."""

    match = re.search(r'=\s*"(\d+)"|=\s*(\d+)\b', condition)
    if match is None:
        return None
    return int(next(group for group in match.groups() if group is not None))


def _call_args(text: str, name: str) -> list[str] | None:
    match = re.match(rf"(?i){name}\s*\(", text.strip())
    if match is None:
        return None
    depth = 1
    args: list[str] = []
    buf: list[str] = []
    for char in text[match.end() :]:
        if char == "(":
            depth += 1
            buf.append(char)
        elif char == ")":
            depth -= 1
            if depth == 0:
                args.append("".join(buf).strip())
                return args
            buf.append(char)
        elif char in {",", ";"} and depth == 1:
            args.append("".join(buf).strip())
            buf = []
        else:
            buf.append(char)
    return None


_CELL_FIND = re.compile(
    r"(?:(?P<sheet>'(?:[^']|'')+'|[^'\s!=+()*/,;]+)!)?"
    r"\$?(?P<col>[A-Za-z]{1,3})\$?(?P<row>\d+)"
)


_R1C1_FIND = re.compile(
    r"(?:(?P<sheet>'(?:[^']|'')+'|[^'\s!=+()*/,;]+)!)?"
    r"R(?P<row>\d+)C(?P<col>\d+)",
    re.IGNORECASE,
)


_RANGE_FIND = re.compile(
    r"(?:(?P<sheet>'(?:[^']|'')+'|[^'\s!=+()*/,;]+)!)?"
    r"\$?(?P<c1>[A-Za-z]{1,3})\$?(?P<r1>\d+)\s*:\s*"
    r"\$?(?P<c2>[A-Za-z]{1,3})\$?(?P<r2>\d+)"
)


def _branch_cells(branch: str, origin: str) -> list[str]:
    """Адреса ячеек ветки. Диапазон раскрывается, лист берётся из формулы."""

    default_sheet = origin.split("!", 1)[0] if "!" in origin else ""
    found: list[str] = []
    covered: list[tuple[int, int]] = []
    for match in _RANGE_FIND.finditer(branch):
        covered.append((match.start(), match.end()))
        found.extend(_range_cells(match, default_sheet))
    for match in _R1C1_FIND.finditer(branch):
        if any(start <= match.start() < end for start, end in covered):
            continue
        covered.append((match.start(), match.end()))
        sheet = _sheet_of(match.group("sheet"), default_sheet)
        found.append(
            f"{sheet}!{_col_letters(int(match.group('col')))}{match.group('row')}"
        )
    for match in _CELL_FIND.finditer(branch):
        if any(start <= match.start() < end for start, end in covered):
            continue
        found.append(
            _cell_id(
                match.group("sheet"),
                match.group("col"),
                match.group("row"),
                default_sheet,
            )
        )
    return found


def _range_cells(match: re.Match[str], default_sheet: str) -> list[str]:
    sheet = _sheet_of(match.group("sheet"), default_sheet)
    c1, c2 = sorted((_col_index(match.group("c1")), _col_index(match.group("c2"))))
    r1, r2 = sorted((int(match.group("r1")), int(match.group("r2"))))
    if c2 - c1 > 64 or r2 - r1 > 64:
        return []
    return [
        f"{sheet}!{_col_letters(col)}{row}"
        for row in range(r1, r2 + 1)
        for col in range(c1, c2 + 1)
    ]


def _cell_id(sheet: str | None, col: str, row: str, default_sheet: str) -> str:
    return (
        f"{_sheet_of(sheet, default_sheet)}!{col.lstrip('$').upper()}{row.lstrip('$')}"
    )


def _sheet_of(sheet: str | None, default_sheet: str) -> str:
    if not sheet:
        return default_sheet
    return sheet[1:-1].replace("''", "'") if sheet.startswith("'") else sheet


def _col_index(letters: str) -> int:
    number = 0
    for char in letters.upper():
        number = number * 26 + ord(char) - 64
    return number


def _col_letters(number: int) -> str:
    letters = ""
    while number:
        number, rest = divmod(number - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def _matches_window(formula: dict, located: dict, expected: list[str]) -> bool:
    """Ссылки формулы — ровно эти периоды одной строки, без посторонних ячеек."""

    if not _sums_formula(formula):
        return False
    rows: set[str] = set()
    periods: list[str] = []
    for ref in formula["refs"]:
        target = located.get(ref)
        if target is None:
            return False
        rows.add(str(target[0]))
        periods.append(str(target[1]))
    if len(rows) != 1:
        return False
    return sorted(periods) == sorted(expected)


def _axis_order(calendar: dict, axis: str) -> list[tuple[int, str, dict]]:
    items = []
    for (found, period_id), meta in calendar.items():
        if str(found) != str(axis):
            continue
        items.append((int(meta.get("period_index") or 0), str(period_id), meta))
    items.sort()
    return items


def _adds_previous(
    formulas: list[dict], row_key: str, prior: str | None, located: dict
) -> bool:
    """Формула прибавляет предыдущую ячейку. Голая ссылка на неё сложением не считается."""

    if not prior:
        return False
    for formula in formulas:
        if not _sums_formula(formula):
            continue
        if any(located.get(ref) == (row_key, prior) for ref in formula["refs"]):
            return True
    return False


def _copies_previous(
    by_period: dict, row_key: str, located: dict, calendar: dict
) -> bool:
    """Копирование предыдущей ячейки без сложения — остаток или штопор."""

    by_axis: dict[str, list[str]] = {}
    ranked = sorted(
        calendar.items(),
        key=lambda item: (str(item[0][0]), int(item[1].get("period_index") or 0)),
    )
    for (axis, period_id), _meta in ranked:
        by_axis.setdefault(str(axis), []).append(str(period_id))
    previous: dict[str, str] = {}
    for period_ids in by_axis.values():
        for index, period_id in enumerate(period_ids):
            if index:
                previous[period_id] = period_ids[index - 1]
    for period_id, formulas in by_period.items():
        prior = previous.get(str(period_id))
        if not prior:
            continue
        for formula in formulas:
            if _sums_formula(formula):
                continue
            if any(located.get(ref) == (row_key, prior) for ref in formula["refs"]):
                return True
    return False


def _period_keys(
    series: dict | None, calendar: dict | None
) -> tuple[str | None, set[tuple]]:
    """Зерно и ключи колонок, в которых у строки есть число. Смешанное зерно пусто."""

    if not series or not calendar:
        return None, set()
    grouped: dict[str, set[tuple]] = {}
    for key in series:
        meta = calendar.get(key) or {}
        grain = str(meta.get("grain") or "").lower()
        if not grain:
            return None, set()
        grouped.setdefault(grain, set()).add(key)
    if len(grouped) != 1:
        return None, set()
    grain, keys = next(iter(grouped.items()))
    return grain, keys


CELL_FIND = _CELL_FIND


QUARTER_DIFFERENCE = _QUARTER_DIFFERENCE


QUARTER_STATEMENT = _QUARTER_STATEMENT


R1C1_FIND = _R1C1_FIND


RANGE_FIND = _RANGE_FIND


adds_previous = _adds_previous


axis_order = _axis_order


branch_cells = _branch_cells


branch_for_quarter = _branch_for_quarter


call_args = _call_args


cell_id = _cell_id


col_index = _col_index


col_letters = _col_letters


compared_number = _compared_number


copies_previous = _copies_previous


covers_prefix = _covers_prefix


if_branch = _if_branch


is_choice = _is_choice


ltm_formula = _ltm_formula


matches_window = _matches_window


period_keys = _period_keys


periods_are_prefix = _periods_are_prefix


prefix_sum = _prefix_sum


quarter_number = _quarter_number


quarter_slots = _quarter_slots


range_cells = _range_cells


running_add = _running_add


sheet_of = _sheet_of


slot = _slot


ytd_formula = _ytd_formula

__all__ = [
    "CELL_FIND",
    "QUARTER_DIFFERENCE",
    "QUARTER_STATEMENT",
    "R1C1_FIND",
    "RANGE_FIND",
    "adds_previous",
    "axis_order",
    "branch_cells",
    "branch_for_quarter",
    "call_args",
    "cell_id",
    "col_index",
    "col_letters",
    "compared_number",
    "copies_previous",
    "covers_prefix",
    "if_branch",
    "is_choice",
    "ltm_formula",
    "matches_window",
    "period_keys",
    "periods_are_prefix",
    "prefix_sum",
    "quarter_number",
    "quarter_slots",
    "range_cells",
    "running_add",
    "sheet_of",
    "slot",
    "ytd_formula",
]
