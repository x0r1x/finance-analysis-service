"""Роль книг mapping: Packt и RVI целиком locked_regression, без долей."""

from __future__ import annotations

import json
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_LABELS = _ROOT / "eval" / "labels"
_MANIFEST = _ROOT / "eval" / "mapping" / "manifest.json"
_BOOKS = ("packt", "rvi")
_SPLIT = frozenset({"train", "tune", "holdout", "share", "shares", "fraction", "split"})


def _labels() -> dict[str, dict]:
    found = {}
    for book in _BOOKS:
        body = json.loads((_LABELS / f"{book}.json").read_text(encoding="utf-8"))
        assert body["id"] == book
        found[book] = body
    return found


def _roles(node: object) -> list[object]:
    found: list[object] = []
    if isinstance(node, dict):
        assert _SPLIT.isdisjoint(node)
        for key, value in node.items():
            if key == "role":
                found.append(value)
            else:
                found.extend(_roles(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_roles(item))
    return found


def test_packt_and_rvi_are_locked_regression_not_a_split() -> None:
    labels = _labels()
    assert _MANIFEST.is_file()
    manifest = json.loads(_MANIFEST.read_text(encoding="utf-8"))
    rows = manifest["books"]
    by_id = {row["id"]: row for row in rows}
    assert set(by_id) == set(labels)
    assert len(rows) == len(by_id) == len(labels)
    for book, label in labels.items():
        row = by_id[book]
        assert row["label_version"] == label["schema_version"]
        assert row["source"] == f"eval/labels/{book}.json"
        assert row["model_type"] == "project_finance"
        assert row["role"] == "locked_regression"
        assert row["availability"] == "ci"
    assert _roles(manifest) == ["locked_regression"] * len(labels)
