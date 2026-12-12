"""Терминальные статусы операции заданы один раз."""

from pathlib import Path

_SRC = Path(__file__).resolve().parents[2] / "src"


def test_terminal_set_is_only_in_operations() -> None:
    hits = []
    for path in sorted(_SRC.rglob("*.py")):
        if "_TERMINAL =" in path.read_text(encoding="utf-8"):
            hits.append(path.relative_to(_SRC).as_posix())
    assert hits == ["finance_analysis/application/operations.py"]
