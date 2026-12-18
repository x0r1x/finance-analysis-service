"""Публичный фасад application.analyses: явные имена, без обхода import-linter."""

import inspect
from pathlib import Path

from finance_analysis.application import analyses
from finance_analysis.application.analyses import Analyses

PUBLIC = (
    "ANALYSIS_TYPES",
    "EVIDENCE_AVAILABLE",
    "RATIO_METRICS",
    "SCOPE_LISTS",
    "SCOPE_TEXT",
    "Analyses",
    "Target",
    "absent_params",
    "attach_book_rows",
    "citations",
    "composed_definitions",
    "coverage_catalog",
    "coverage_definitions",
    "decimal_text",
    "dscr_variant",
    "error_from_operation",
    "evidence_matrix",
    "findings_complete",
    "findings_request",
    "full_metrics",
    "impact_target",
    "in_scope",
    "index_counts",
    "origins",
    "pinned",
    "prepare_analysis_body",
    "ratio_rows",
    "report_index",
    "restoration_from_operation",
    "restore_findings_source",
    "scope",
    "stamp",
)

PROMOTED_METHODS = (
    "target",
    "target_pinned",
    "input",
    "execute",
    "execute_ratios",
    "execute_impact",
    "execute_full",
    "repair_published",
)

RETIRED = (
    "_absent_params",
    "_attach_book_rows",
    "_citations",
    "_composed_definitions",
    "_coverage_catalog",
    "_coverage_definitions",
    "_decimal_text",
    "_dscr_variant",
    "_error_from_operation",
    "_execute",
    "_execute_full",
    "_execute_impact",
    "_execute_ratios",
    "_full_metrics",
    "_impact_target",
    "_in_scope",
    "_index_counts",
    "_input",
    "_origins",
    "_pinned",
    "_prepare_analysis_body",
    "_ratio_rows",
    "_repair_published",
    "_report_index",
    "_scope",
    "_stamp",
    "_target",
    "_target_pinned",
)

CALLERS = (
    "src/finance_analysis/application/service.py",
    "src/finance_analysis/application/compare.py",
    "src/finance_analysis/application/tools.py",
    "src/finance_analysis/application/runtime_matrix.py",
    "src/finance_analysis/cli.py",
)


def test_public_all_matches_the_facade():
    assert analyses.__all__ == PUBLIC
    for name in PUBLIC:
        assert name in analyses.__dict__, name
    assert "__getattr__" not in analyses.__dict__


def test_promoted_methods_stay_on_analyses():
    for name in PROMOTED_METHODS:
        assert callable(getattr(Analyses, name))
    for name in RETIRED:
        assert not hasattr(Analyses, name)
        assert not hasattr(analyses, name)


def test_analyses_keeps_the_host_constructor():
    assert list(inspect.signature(Analyses.__init__).parameters) == [
        "self",
        "books",
        "host",
        "ops",
    ]


def test_callers_import_the_facade_not_an_internal_module():
    root = Path(__file__).resolve().parents[2]
    for relative in CALLERS:
        text = (root / relative).read_text(encoding="utf-8")
        assert "finance_analysis.application.analyses." not in text, relative
