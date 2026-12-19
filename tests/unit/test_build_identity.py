"""Ключ сборки, сильный etag и голова, которая не является телом."""

from pathlib import Path

from finance_analysis.adapters.builder.etag import strong_etag
from finance_analysis.domain.book import Changed, build_key_for


def test_builder_package_does_not_name_the_sidecar():
    root = Path("src/finance_analysis/adapters/builder")
    text = "\n".join(path.read_text(encoding="utf-8") for path in root.rglob("*.py"))
    assert "meta.json" not in text


def test_build_key_uses_job_etag_and_projection():
    left = build_key_for("a" * 64, '"summary-2:one"', "1")
    assert left == build_key_for("a" * 64, '"summary-2:one"', "1")
    assert left != build_key_for("b" * 64, '"summary-2:one"', "1")
    assert left != build_key_for("a" * 64, '"summary-2:two"', "1")
    assert left != build_key_for("a" * 64, '"summary-2:one"', "2")
    assert len(left) == 16


def test_strong_etag_shape():
    tag = strong_etag(
        content_sha256="ab",
        context_mtime_ns=0,
        context_size=3,
        graph_mtime_ns=0,
        graph_size=4,
    )
    assert tag == '"summary-2:ab:0:3:0:4"'


def test_consistent_head_is_not_a_body():
    assert Changed("x").etag == "x"
