"""Prove a uniform move of the complete catalogue, including its observations."""

from __future__ import annotations

import re
from collections import Counter
from itertools import groupby

from finance_analysis.domain.book import norm
from finance_analysis.domain.mapping import marked_line_code

_ROW = re.compile(r"[0-9]+$")


def move_address(address: str, delta: int) -> str:
    """Shift the numeric suffix of an A1 address or a builder header ID."""
    if not delta:
        return address
    return _ROW.sub(lambda m: str(int(m[0]) + delta), address)


def _code(value: object) -> str | None:
    # A catalogue number may also be explicitly marked as a statement line.
    code = marked_line_code(value)
    return code.removeprefix("стр. ") if code else None


def retain_competing_codes(rows: list[dict], sources: dict) -> None:
    """Retain negative evidence even when a coded peer later disappears."""
    for peers in _families(rows).values():
        if len(peers) < 2:
            continue
        codes: set[str] = set()
        uncoded = []
        for row in peers:
            key = row["binding_key"]
            code = _code(row.get("line_code"))
            saved = sources.get("line:" + key, [])
            if code:
                codes.add(code)
            elif not saved:
                uncoded.append(key)
            codes.update(saved)
        if codes:
            for key in uncoded:
                field = "peer_lines:" + key
                sources[field] = sorted(codes.union(sources.get(field, [])))


def conflicting_code(old: dict, current: str | None, sources: dict) -> bool:
    new = _code(current)
    if not new:
        return False
    previous = _code(old.get("line_code"))
    saved = sources.get("line:" + old["binding_key"])
    peers = sources.get("peer_lines:" + old["binding_key"], [])
    return bool(
        (previous and previous != new) or (saved and saved != [new]) or new in peers
    )


def retain_codes(previous: list[dict], rows: list[dict], sources: dict) -> None:
    # An immutable build may lack the code. Persist only a change in
    # presence, in either direction, alongside the other source restrictions.
    prior = {row["binding_key"]: row for row in previous}
    for row in rows:
        key = row["binding_key"]
        old = prior.get(key)
        if old and bool(old.get("line_code")) != bool(row.get("line_code")):
            code = _code(old.get("line_code") or row.get("line_code"))
            if code:
                sources.setdefault("line:" + key, [code])


def _same_row(
    old: dict, new: dict, delta: int, before: dict, after: dict, sources: dict
) -> bool:
    sheet = old["sheet"]
    block = old["block_id"]
    if not block or not re.fullmatch(re.escape(sheet) + r"!r[0-9]+", block):
        return False
    if move_address(block, delta) != new["block_id"]:
        return False
    if any(
        old[k] != new[k] for k in ("label", "label_path_json", "kind", "block_kind")
    ):
        return False
    old_col = before["labels"].get(sheet, {}).get(block)
    new_col = after["labels"].get(sheet, {}).get(new["block_id"])
    old_unit = before["units"].get(old["row_key"])
    if old_unit:
        old_unit = [move_address(old_unit[0], delta), old_unit[1]]
    return (
        not conflicting_code(old, new.get("line_code"), sources)
        and old_col is not None
        and old_col == new_col
        and old_unit == after["units"].get(new["row_key"])
    )


def _fact(fact: dict, row_key: str, delta: int) -> tuple:
    return (
        row_key,
        move_address(fact["axis_id"], delta),
        move_address(fact["cell_id"], delta),
        fact["period_id"],
        fact["value_status"],
        fact["value_raw"],
    )


def shifted_binding_keys(
    previous: list[dict],
    rows: list[dict],
    old_facts: list[dict],
    facts: list[dict],
    before: dict | None,
    after: dict,
    sources: dict,
) -> list[str] | None:
    """Accept a bijection only with independent measured rows and shifted headers."""
    offset = (before or {}).get("row_offset", 0)
    if offset:
        after["row_offset"] = offset
    if not before or len(rows) < 2 or len(previous) != len(rows):
        return None
    delta = min(r["row_num"] for r in rows) - min(r["row_num"] for r in previous)
    if not delta or len(facts) != len(old_facts):
        return None
    owners = {(r["sheet"], r["row_num"] + delta): r for r in previous}
    if len(owners) != len(rows):
        return None
    keys: list[str] = []
    row_keys: dict[str, str] = {}
    for row in rows:
        old = owners.pop((row["sheet"], row["row_num"]), None)
        if not old or not _same_row(old, row, delta, before, after, sources):
            return None
        keys.append(old["binding_key"])
        row_keys[old["row_key"]] = row["row_key"]
    if len(set(keys)) != len(rows) or len(set(row_keys.values())) != len(rows):
        return None
    measured = {
        f["row_key"]
        for f in facts
        if f["value_status"] in {"cached", "zero_explicit"}
        and (f["value_raw"] or "").strip()
    }
    labels = {norm(r["label"]) for r in rows if r["row_key"] in measured and r["label"]}
    if len(labels) < 2:
        return None
    if any(not re.fullmatch(r".+!r[0-9]+", f["axis_id"]) for f in old_facts):
        return None
    expected = Counter(_fact(f, row_keys[f["row_key"]], delta) for f in old_facts)
    if expected != Counter(_fact(f, f["row_key"], 0) for f in facts):
        return None
    after["row_offset"] = offset + delta
    return keys


def _families(rows: list[dict]) -> dict[tuple[str, str], list[dict]]:
    grouped: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        family = (row["sheet"], norm(row["label"] or ""))
        grouped.setdefault(family, []).append(row)
    return grouped


def _header_conflict(old: dict, new: dict, before: set[int], after: set[int]) -> bool:
    headers = []
    for row in (old, new):
        block = row["block_id"] or ""
        match = re.fullmatch(re.escape(row["sheet"]) + r"!r([0-9]+)", block)
        if not match:
            return False
        headers.append(int(match[1]))
    delta = headers[1] - headers[0]
    n = new["row_num"]
    return bool(delta and (n - delta in before or n + delta in after))


def _moved_body(before: set[int], after: set[int]) -> set[int]:
    """A translated run must lose and gain a position, even among stationary peers."""
    if before == after or len(before) != len(after):
        return set()
    moved: set[int] = set()
    positions = zip(sorted(before), sorted(after), strict=True)
    for delta, pairs in groupby(positions, key=lambda pair: pair[1] - pair[0]):
        if not delta:
            continue
        run = {new for _, new in pairs}
        if run - before and any(n - delta not in after for n in run):
            moved.update(run)
    return moved


def _conflicts(old: list[dict], new: list[dict]) -> set[str]:
    # A body can move without its header. A shifted set of same-named
    # rows or a competing path rules out a unique physical match.
    prior = {(r["row_num"], r["row_key"]): r for r in old}
    by_number = {r["row_num"]: r for r in old}
    before = set(by_number)
    after = {r["row_num"] for r in new}
    lost = before - after
    moved = _moved_body(before, after)
    # A repeated path at an unchanged address is not a competing owner.
    left = {(r["row_num"], r["label_path_json"]) for r in old}
    right = {(r["row_num"], r["label_path_json"]) for r in new}
    departed = {p for _, p in left - right}
    arrived = {p for _, p in right - left}
    ambiguous: set[str] = set()
    for row in new:
        # Same-line panels already require an exact row key.
        other = prior.get((row["row_num"], row["row_key"])) or by_number.get(
            row["row_num"]
        )
        if not other:
            continue
        a = other["label_path_json"]
        b = row["label_path_json"]
        if (
            row["row_num"] in moved
            # A shorter run can leave a different duplicate at an occupied
            # address. Equal amounts do not disambiguate a changed row key.
            or (lost and other["row_key"] != row["row_key"])
            or (a != b and (a in arrived or b in departed))
            or _header_conflict(other, row, before, after)
        ):
            ambiguous.add(row["row_key"])
    return ambiguous


def occupied_by_duplicate(previous: list[dict], rows: list[dict]) -> set[str]:
    """After a failed catalogue move the same address may now hold a neighbour."""
    ambiguous: set[str] = set()
    prior = _families(previous)
    for family, new in _families(rows).items():
        old = prior.get(family)
        if old and not len(old) == len(new) == 1:
            ambiguous.update(_conflicts(old, new))
    return ambiguous
