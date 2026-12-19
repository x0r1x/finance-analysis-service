"""Публичный фасад application.glossary: только имена, которые импортирует src."""

import inspect
from pathlib import Path
from typing import get_type_hints

from finance_analysis.application import glossary
from finance_analysis.application.glossary import GlossaryStore

PUBLIC = (
    "GlossaryStore",
    "check_transition_request",
    "state_of",
)


def test_public_all_matches_the_facade():
    assert glossary.__all__ == PUBLIC
    for name in PUBLIC:
        assert name in glossary.__dict__, name
    assert "__getattr__" not in glossary.__dict__


def test_src_imports_glossary_through_the_facade():
    root = Path(__file__).resolve().parents[2] / "src"
    for path in root.rglob("*.py"):
        if "application/glossary/" in path.as_posix():
            continue
        text = path.read_text(encoding="utf-8")
        assert "finance_analysis.application.glossary." not in text, path.as_posix()
        assert "application.glossary_store" not in text, path.as_posix()


def test_glossary_store_keeps_the_label_limit_argument():
    param = inspect.signature(GlossaryStore.__init__).parameters[
        "model_type_max_labels"
    ]
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert param.default == 3
    assert get_type_hints(GlossaryStore.__init__)["model_type_max_labels"] is int
