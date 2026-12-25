"""Prove a uniform move of the complete catalogue, including its observations."""

from __future__ import annotations

import re
from collections import Counter

from finance_analysis.domain.book import norm

_ROW = re.compile(r"[0-9]+$")


def move_address(address: str, delta: int) -> str:
    """Shift the numeric suffix of an A1 address or a builder header ID."""
    if not delta:
        return address
    return _ROW.sub(lambda m: str(int(m[0]) + delta), address)


def _same_row(old: dict, new: dict, delta: int, before: dict, after: dict) -> bool:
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
        old_col is not None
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
        if not old or not _same_row(old, row, delta, before, after):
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
