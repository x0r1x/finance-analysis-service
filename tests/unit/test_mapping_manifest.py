"""Инвентарь committed-корпуса mapping, не выбор книг для прогона.

Манифест перечисляет каждый файл `eval/labels/*.json` и не выбирает набор.
`Evaluator.eval_set` по-прежнему обходит каталоги (`label_dirs`: `eval/labels`
и, если каталог есть, `eval/local/labels`). Оверлей `eval/local/labels` в
манифест не входит. CI сверяет манифест с каждым committed label-файлом.

`schema_version` — версия формата label-файла, та же строка, что в самом
файле (`"1"`, не число). Это не отпечаток содержания разметки.

Допустимая `availability`: `ci` и `local_only`. У committed-книги значение
`ci`. Роль `locked_regression` одна на всю книгу.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_LABELS = _ROOT / "eval" / "labels"
_MANIFEST = _ROOT / "eval" / "mapping" / "manifest.json"
_SPLIT_PARTS = ("train", "tune", "holdout", "split", "share", "fraction")


def _reject_split_keys(node: object, book: str) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            folded = str(key).casefold()
            for part in _SPLIT_PARTS:
                assert part not in folded, f"{book} {key}"
            _reject_split_keys(value, book)
    elif isinstance(node, list):
        for item in node:
            _reject_split_keys(item, book)


def _missing_label_ids(folder: Path, manifest_ids: list[str]) -> list[str]:
    left = list(manifest_ids)
    missing: list[str] = []
    for path in sorted(folder.glob("*.json")):
        book = json.loads(path.read_text(encoding="utf-8"))["id"]
        if book in left:
            left.remove(book)
        else:
            missing.append(book)
    return missing


def _assert_committed_source(book: str, source: str, root: Path | None = None) -> None:
    norm = source.replace("\\", "/")
    assert "eval/local/" not in norm, f"{book} source"
    assert norm.startswith("eval/labels/"), f"{book} source"
    if root is None:
        return
    path = (root / norm).resolve()
    assert path.is_file(), f"{book} source"
    assert path.parent == (root / "eval" / "labels").resolve(), f"{book} source"


def test_packt_and_rvi_are_locked_regression_not_a_split() -> None:
    labels: dict[str, tuple[dict, Path]] = {}
    for path in sorted(_LABELS.glob("*.json")):
        body = json.loads(path.read_text(encoding="utf-8"))
        book = body["id"]
        assert book not in labels, book
        labels[book] = (body, path)
    assert _MANIFEST.is_file(), "manifest"
    manifest = json.loads(_MANIFEST.read_text(encoding="utf-8"))
    assert manifest.get("version") == 1, "version"
    assert type(manifest.get("version")) is int, "version"
    rows = manifest["books"]
    by_id: dict[str, dict] = {}
    for row in rows:
        book = row["id"]
        assert book not in by_id, book
        by_id[book] = row
    assert set(by_id) == set(labels), "books"
    assert len(rows) == len(by_id) == len(labels), "books"
    assert _missing_label_ids(_LABELS, list(by_id)) == [], "books"
    allowed = manifest.get("availability_values")
    assert allowed == ["ci", "local_only"], "availability_values"
    for book, (label, path) in labels.items():
        row = by_id[book]
        assert "label_version" not in row, f"{book} schema_version"
        assert type(label["schema_version"]) is str, f"{book} schema_version"
        assert label["schema_version"] == "1", f"{book} schema_version"
        assert row.get("schema_version") == label["schema_version"], (
            f"{book} schema_version"
        )
        assert type(row.get("schema_version")) is str, f"{book} schema_version"
        assert row.get("source") == f"eval/labels/{path.name}", f"{book} source"
        _assert_committed_source(book, row["source"], _ROOT)
        assert row.get("model_type") == "project_finance", f"{book} model_type"
        assert row.get("role") == "locked_regression", f"{book} role"
        assert type(row.get("role")) is str, f"{book} role"
        assert row.get("availability") == "ci", f"{book} availability"
        assert row.get("availability") in allowed, f"{book} availability"
        _reject_split_keys(row, book)
    _reject_split_keys(manifest, "manifest")


def test_split_like_key_is_rejected_ignoring_case() -> None:
    with pytest.raises(AssertionError, match="packt HoldoutRows"):
        _reject_split_keys({"HoldoutRows": True}, "packt")


def test_a_new_label_file_must_be_in_the_manifest(tmp_path: Path) -> None:
    folder = tmp_path / "labels"
    folder.mkdir()
    for name in ("packt", "newbook"):
        (folder / f"{name}.json").write_text(
            json.dumps({"id": name, "schema_version": "1"}),
            encoding="utf-8",
        )
    missing = _missing_label_ids(folder, ["packt"])
    assert missing == ["newbook"], missing


def test_local_overlay_source_is_rejected() -> None:
    with pytest.raises(AssertionError, match="auchan source"):
        _assert_committed_source("auchan", "eval/local/labels/auchan.json")
