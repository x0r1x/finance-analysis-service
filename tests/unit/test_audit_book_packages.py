"""Фасады audit и book реэкспортируют прежний __all__; код живёт в подмодулях."""

from __future__ import annotations

import importlib
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_DOMAIN = _ROOT / "src" / "finance_analysis" / "domain"

_AUDIT_ALL = (
    "ROWS",
    "ROWS_COUNTERS",
    "ROWS_LINKS",
    "ROWS_SEMANTICS",
    "Rule",
    "RuleRunResult",
    "actuals_end_from_journal",
    "actuals_end_value_error",
    "cash_section_checks",
    "cfo_bridges",
    "debt_rollforward_checks",
    "default_finding_kind",
    "gross_profit_checks",
    "group_cells",
    "grouped_finding",
    "project_finance_dscr",
    "promote_needs_findings",
)

_BOOK_ALL = (
    "DERIVE_SCHEMA",
    "FAS_PROJECTION_VERSION",
    "FAS_SCHEMA_VERSION",
    "FAS_VERSION",
    "SEP",
    "Actor",
    "BuilderRef",
    "Changed",
    "GraphLink",
    "Head",
    "NotModified",
    "ReportNotReady",
    "SnapshotAxis",
    "SnapshotPeriod",
    "SnapshotRow",
    "SnapshotSeries",
    "Summary",
    "Versions",
    "WorkbookSnapshot",
    "binding_key",
    "build_key_for",
    "canonical_json",
    "cell_id",
    "derive_key_for",
    "norm",
    "parse_decimal_text",
    "publication_aligned",
    "question_digest",
    "sha256_bytes",
    "utc_now",
    "with_links",
)

_AUDIT_HOMES = {
    "ROWS": "rule",
    "ROWS_LINKS": "rule",
    "ROWS_COUNTERS": "rule",
    "ROWS_SEMANTICS": "rule",
    "LOCATIONS_MAX": "rule",
    "default_finding_kind": "rule",
    "Rule": "rule",
    "RuleRunResult": "rule",
    "project_finance_dscr": "rule",
    "promote_needs_findings": "grouping",
    "group_cells": "grouping",
    "grouped_finding": "grouping",
    "actuals_end_from_journal": "actuals",
    "actuals_end_value_error": "actuals",
    "_iso_date": "actuals",
    "_memo": "checks",
    "cash_section_checks": "checks",
    "cfo_bridges": "checks",
    "gross_profit_checks": "checks",
    "debt_rollforward_checks": "checks",
}

_BOOK_HOMES = {
    "FAS_VERSION": "keys",
    "FAS_SCHEMA_VERSION": "keys",
    "FAS_PROJECTION_VERSION": "keys",
    "DERIVE_SCHEMA": "keys",
    "SEP": "keys",
    "_dictionaries_stamp": "keys",
    "norm": "keys",
    "binding_key": "keys",
    "question_digest": "keys",
    "build_key_for": "keys",
    "canonical_json": "keys",
    "derive_key_for": "keys",
    "sha256_bytes": "keys",
    "excel_col": "keys",
    "cell_id": "keys",
    "parse_decimal_text": "keys",
    "utc_now": "keys",
    "Actor": "state",
    "BuilderRef": "state",
    "Versions": "state",
    "Head": "state",
    "Summary": "state",
    "NotModified": "state",
    "Changed": "state",
    "ReportNotReady": "state",
    "SnapshotPeriod": "snapshot",
    "SnapshotAxis": "snapshot",
    "SnapshotSeries": "snapshot",
    "SnapshotRow": "snapshot",
    "GraphLink": "snapshot",
    "WorkbookSnapshot": "snapshot",
    "with_links": "snapshot",
    "publication_aligned": "snapshot",
}


def test_audit_and_book_facades_keep_previous_all():
    audit = importlib.import_module("finance_analysis.domain.audit")
    book = importlib.import_module("finance_analysis.domain.book")
    assert audit.__all__ == _AUDIT_ALL
    assert book.__all__ == _BOOK_ALL
    for name in _AUDIT_ALL:
        assert getattr(audit, name) is getattr(
            importlib.import_module(
                f"finance_analysis.domain.audit.{_AUDIT_HOMES[name]}"
            ),
            name,
        )
    for name in _BOOK_ALL:
        assert getattr(book, name) is getattr(
            importlib.import_module(
                f"finance_analysis.domain.book.{_BOOK_HOMES[name]}"
            ),
            name,
        )


def test_audit_and_book_names_live_in_semantic_modules():
    for package, homes in (("audit", _AUDIT_HOMES), ("book", _BOOK_HOMES)):
        init = _DOMAIN / package / "__init__.py"
        source = init.read_text(encoding="utf-8")
        assert "def " not in source
        assert "class " not in source
        for name, module in homes.items():
            loaded = importlib.import_module(
                f"finance_analysis.domain.{package}.{module}"
            )
            assert hasattr(loaded, name), f"{package}.{module}.{name}"
            value = getattr(loaded, name)
            home = getattr(
                value, "__module__", f"finance_analysis.domain.{package}.{module}"
            )
            if not name.startswith("_") and not isinstance(
                value, (str, frozenset, int)
            ):
                assert home == f"finance_analysis.domain.{package}.{module}"
