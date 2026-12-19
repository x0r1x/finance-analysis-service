"""Публичный фасад application.analyses: явные имена, без обхода import-linter."""

import ast
import inspect
from pathlib import Path

from finance_analysis.application import analyses
from finance_analysis.application.analyses import Analyses
from finance_analysis.application.analyses.execution import ExecutionMixin
from finance_analysis.application.analyses.execution_audit import AuditMixin
from finance_analysis.application.analyses.execution_full import FullMixin
from finance_analysis.application.analyses.execution_impact import ImpactMixin
from finance_analysis.application.analyses.execution_input import InputMixin
from finance_analysis.application.analyses.execution_metrics import MetricsMixin
from finance_analysis.application.analyses.execution_ratios import RatiosMixin
from finance_analysis.application.analyses.execution_runs import RunsMixin
from finance_analysis.application.analyses.findings import FindingsMixin
from finance_analysis.application.analyses.history import HistoryMixin
from finance_analysis.application.analyses.publication import PublicationMixin
from finance_analysis.application.analyses.target import TargetMixin
from finance_analysis.application.analyses.traces import TracesMixin

PUBLIC = (
    "ANALYSIS_TYPES",
    "EVIDENCE_AVAILABLE",
    "RATIO_METRICS",
    "SCOPE_LISTS",
    "SCOPE_TEXT",
    "Analyses",
    "Target",
    "decimal_text",
    "error_from_operation",
    "impact_target",
    "pinned",
    "restore_findings_source",
    "scope",
)

MIXINS = (
    ExecutionMixin,
    FullMixin,
    RunsMixin,
    RatiosMixin,
    ImpactMixin,
    AuditMixin,
    MetricsMixin,
    InputMixin,
    PublicationMixin,
    FindingsMixin,
    TracesMixin,
    HistoryMixin,
    TargetMixin,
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
    "src/finance_analysis/application/service/facade.py",
    "src/finance_analysis/application/service/loads/ingestion.py",
    "src/finance_analysis/application/service/analysis_flow/runner.py",
    "src/finance_analysis/application/service/book_views/health.py",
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


def test_analyses_mro_orders_the_six_mixins():
    assert Analyses.__mro__ == (Analyses, *MIXINS, object)


def _class_def(path: Path, class_name: str) -> ast.ClassDef:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == class_name
    )


def _defined_members(cls: ast.ClassDef) -> set[str]:
    names: set[str] = set()
    for item in cls.body:
        if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
            name = item.name
        elif (
            isinstance(item, ast.Assign)
            and len(item.targets) == 1
            and isinstance(item.targets[0], ast.Name)
        ):
            name = item.targets[0].id
        elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            name = item.target.id
        else:
            continue
        if name.startswith("__") and name.endswith("__"):
            continue
        names.add(name)
    return names


def test_mixin_methods_do_not_overlap():
    root = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "finance_analysis"
        / "application"
        / "analyses"
    )
    classes = {
        "ExecutionMixin": root / "execution.py",
        "PublicationMixin": root / "publication.py",
        "FindingsMixin": root / "findings.py",
        "TracesMixin": root / "traces.py",
        "HistoryMixin": root / "history.py",
        "TargetMixin": root / "target.py",
        "Analyses": root / "service.py",
    }
    owners: dict[str, str] = {}
    for class_name, path in classes.items():
        for name in _defined_members(_class_def(path, class_name)):
            assert name not in owners, (name, owners[name], class_name)
            owners[name] = class_name


def test_mixin_self_attributes_exist_on_analyses():
    root = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "finance_analysis"
        / "application"
        / "analyses"
    )
    files = {
        "ExecutionMixin": root / "execution.py",
        "PublicationMixin": root / "publication.py",
        "FindingsMixin": root / "findings.py",
        "TracesMixin": root / "traces.py",
        "HistoryMixin": root / "history.py",
        "TargetMixin": root / "target.py",
    }
    defined = set()
    for cls in Analyses.__mro__:
        defined.update(cls.__dict__)
    init = next(
        node
        for node in ast.parse((root / "service.py").read_text(encoding="utf-8")).body
        if isinstance(node, ast.ClassDef) and node.name == "Analyses"
    )
    init_body = next(
        node
        for node in init.body
        if isinstance(node, ast.FunctionDef) and node.name == "__init__"
    )
    for node in ast.walk(init_body):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "self"
            and isinstance(node.ctx, ast.Store)
        ):
            defined.add(node.attr)
    missing = []
    for mixin, path in files.items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        cls = next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == mixin
        )
        for item in cls.body:
            if not isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(item):
                if (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "self"
                    and node.attr not in defined
                ):
                    missing.append(f"{mixin}.{node.attr}")
    assert missing == []
