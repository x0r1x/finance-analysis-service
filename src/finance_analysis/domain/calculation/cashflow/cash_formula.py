"""Доказательства аддитивного участия ячеек в формулах сверки ДДС."""

from __future__ import annotations

import re

from finance_analysis.domain.book import parse_decimal_text
from finance_analysis.domain.mapping import cell_address as _cell_address
from finance_analysis.domain.mapping import column_number as _column_number

_A1 = r"\$?[A-Za-z]{1,3}\$?[1-9]\d*(?![\w.(])"
_SHEET = r"(?:'(?:[^']|'')+'|[\w.]+)!"
_REF = re.compile(rf"(?:{_SHEET})?{_A1}(?::(?:{_SHEET})?{_A1})?")
_TOKEN = re.compile(
    rf'"(?:[^"]|"")*"|{_REF.pattern}|'
    r"(?:\d+\.?\d*|\.\d+)(?:[Ee][+-]?\d+)?|[\w.]+|[^\s]"
)


def signed_refs(
    formula: str | None,
    source: str,
    targets: set[str],
    *,
    complete: bool = False,
) -> tuple[tuple[str, int], ...] | None:
    """Знаки и повторения целевых ссылок в числовой части формулы.

    None означает, что участие хотя бы одной ссылки подтвердить не удалось.
    Текстовая ветка IF и IFERROR не может объяснить числовой кэш.
    complete=True требует перечислить все числовые слагаемые, кроме условий IF.
    Текст, который FAS читает как число, в этом режиме не считается пустой веткой.
    """

    if not targets:
        return None if complete else ()
    sheet = source.rsplit("!", 1)[0]
    tokens = _TOKEN.findall((formula or "").lstrip().removeprefix("="))
    addresses = {}
    for cell in targets:
        target_sheet, _, ref = cell.rpartition("!")
        addresses[cell] = _address(ref, target_sheet or sheet)
    hits = [_matches(token, sheet, addresses) for token in tokens]
    if set().union(*hits) != targets:
        return None
    return _signed(tokens, hits, complete=complete, sheet=sheet)


def condition_only_refs(
    formula: str | None, source: str, targets: set[str]
) -> set[str]:
    """Graph targets seen in IF predicates but never in any value expression."""
    tokens = _TOKEN.findall((formula or "").lstrip().removeprefix("="))
    if not any(token.upper() == "IF" for token in tokens):
        return set()
    # Record complete IF predicate spans before classifying references. An inner
    # value branch is still a predicate if its enclosing expression is one.
    frames: list[tuple[bool, list[int]]] = []
    boundaries = [0] * (len(tokens) + 1)
    for index, token in enumerate(tokens):
        if token == "(":
            frames.append((index > 0 and tokens[index - 1].upper() == "IF", [index]))
        elif token in {",", ";"} and frames and frames[-1][0]:
            frames[-1][1].append(index)
        elif token == ")":
            if not frames:
                return set()
            is_if, points = frames.pop()
            if is_if and len(points) == 3 and points[1] > points[0] + 1:
                boundaries[points[0] + 1] += 1
                boundaries[points[1]] -= 1
    if frames:
        return set()
    sheet = source.rsplit("!", 1)[0]
    addresses = {cell: _address(cell, sheet) for cell in targets}
    condition: set[str] = set()
    value: set[str] = set()
    nesting = 0
    for token, delta in zip(tokens, boundaries[:-1], strict=True):
        nesting += delta
        (condition if nesting else value).update(_matches(token, sheet, addresses))
    return condition - value


def _address(cell: str, sheet: str) -> tuple[str, int, int] | None:
    parsed = _cell_address(cell, sheet)
    if parsed is None:
        return None
    return parsed[0].casefold(), parsed[1], _column_number(parsed[2])


def _matches(token: str, sheet: str, addresses: dict) -> set[str]:
    if not _REF.fullmatch(token):
        return set()
    endpoints = re.split(r":(?=(?:[^']*'[^']*')*[^']*$)", token, maxsplit=1)
    start = _address(endpoints[0], sheet)
    if start is None:
        return set()
    if len(endpoints) == 1:
        return {cell for cell, address in addresses.items() if address == start}
    end = _address(endpoints[1], start[0])
    if end is None or start[0] != end[0]:
        return set()
    return {
        cell
        for cell, address in addresses.items()
        if address
        and address[0] == start[0]
        and min(start[1], end[1]) <= address[1] <= max(start[1], end[1])
        and min(start[2], end[2]) <= address[2] <= max(start[2], end[2])
    }


def _split(tokens: list[str], separators: set[str]) -> list[tuple[str, slice]] | None:
    parts = []
    depth = 0
    start = 0
    operator = "+"
    for index, token in enumerate(tokens):
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
        elif depth == 0 and token in separators:
            if token in {"+", "-"} and (
                index == start or tokens[index - 1] in {"*", "/", "^", "+", "-"}
            ):
                continue
            parts.append((operator, slice(start, index)))
            operator = token
            start = index + 1
        if depth < 0:
            return None
    return None if depth else [*parts, (operator, slice(start, len(tokens)))]


def _signed(
    tokens: list[str],
    hits: list[set[str]],
    *,
    complete: bool = False,
    sheet: str = "",
) -> tuple[tuple[str, int], ...] | None:
    if not any(hits) and not complete:
        return ()
    if not tokens:
        return None
    parts = _split(tokens, {"+", "-", "=", "<", ">", "&"})
    if not parts or any(operator not in {"+", "-"} for operator, _ in parts):
        return None
    if len(parts) > 1:
        result: list[tuple[str, int]] = []
        for operator, part in parts:
            signed = _signed(tokens[part], hits[part], complete=complete, sheet=sheet)
            if signed is None:
                return None
            result.extend(
                (cell, -sign if operator == "-" else sign) for cell, sign in signed
            )
        return tuple(result)
    head, *tail = tokens
    if not tail:
        return (
            tuple((cell, 1) for cell in sorted(hits[0]))
            if ":" not in head and (hits[0] or not complete)
            else None
        )
    if head in {"+", "-"}:
        signed = _signed(tail, hits[1:], complete=complete, sheet=sheet)
        if signed is None:
            return None
        return tuple((cell, -sign if head == "-" else sign) for cell, sign in signed)
    if head == "(" and tokens[-1] == ")" and _split(tokens[1:-1], set()):
        return _signed(tokens[1:-1], hits[1:-1], complete=complete, sheet=sheet)
    if tail[0] != "(" or tail[-1] != ")":
        return None
    args = _split(tokens[2:-1], {",", ";"})
    if args is None:
        return None
    return _function(
        head.upper(),
        [(tokens[2:-1][part], hits[2:-1][part]) for _, part in args],
        complete=complete,
        sheet=sheet,
    )


def _function(
    name: str,
    args: list[tuple[list[str], list[set[str]]]],
    *,
    complete: bool,
    sheet: str,
) -> tuple[tuple[str, int], ...] | None:
    if name == "SUM":
        terms: list[tuple[str, int]] = []
        for tokens, hits in args:
            if len(tokens) == 1 and _REF.fullmatch(tokens[0]):
                if complete and _range_size(tokens[0], sheet) != len(hits[0]):
                    return None
                chosen: tuple[tuple[str, int], ...] | None = tuple(
                    (cell, 1) for cell in sorted(hits[0])
                )
            else:
                chosen = _signed(tokens, hits, complete=complete, sheet=sheet)
            if chosen is None:
                return None
            terms.extend(chosen)
        return tuple(terms)
    if name == "IF" and len(args) == 3:
        branches = [
            arg for arg in args[1:] if not _text_literal(arg[0], complete=complete)
        ]
        alternatives = [
            _signed(*arg, complete=complete, sheet=sheet) for arg in branches
        ]
        if alternatives and all(value == alternatives[0] for value in alternatives):
            return alternatives[0]
    if (
        name == "IFERROR"
        and len(args) == 2
        and _text_literal(args[1][0], complete=complete)
    ):
        return _signed(*args[0], complete=complete, sheet=sheet)
    return None


def _text_literal(tokens: list[str], *, complete: bool) -> bool:
    if len(tokens) != 1 or not tokens[0].startswith('"'):
        return False
    if not complete:
        return True
    token = tokens[0]
    return (
        len(token) >= 2
        and token.endswith('"')
        and parse_decimal_text(token[1:-1].replace('""', '"')) is None
    )


def _range_size(token: str, sheet: str) -> int | None:
    endpoints = re.split(r":(?=(?:[^']*'[^']*')*[^']*$)", token, maxsplit=1)
    if len(endpoints) == 1:
        return 1
    start = _address(endpoints[0], sheet)
    if not start:
        return None
    end = _address(endpoints[1], start[0])
    if not end or end[0] != start[0]:
        return None
    return (abs(start[1] - end[1]) + 1) * (abs(start[2] - end[2]) + 1)
