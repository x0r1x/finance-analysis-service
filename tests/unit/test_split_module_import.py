"""Состав и арендный ICR импортируются первыми, без цикла через covenant."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_PACKAGE = (
    _ROOT / "src" / "finance_analysis" / "domain" / "calculation" / "composed_ratio"
)
_PREFIX = "finance_analysis.domain.calculation.composed_ratio"

_MODULES = frozenset(
    {
        "finance_analysis.domain.calculation.composed_ratio",
        "finance_analysis.domain.calculation.composed_ratio.core",
        "finance_analysis.domain.calculation.composed_ratio.composed_axes",
        "finance_analysis.domain.calculation.composed_ratio.composed_evaluate",
        "finance_analysis.domain.calculation.composed_ratio.composed_fold",
        "finance_analysis.domain.calculation.composed_ratio.composed_admit",
        "finance_analysis.domain.calculation.composed_ratio.composed_guard",
        "finance_analysis.domain.calculation.composed_ratio.composed_messages",
        "finance_analysis.domain.calculation.composed_ratio.composed_prepare",
        "finance_analysis.domain.calculation.composed_ratio.composed_trace",
        "finance_analysis.domain.calculation.composed_ratio.composed_turnover",
        "finance_analysis.domain.calculation.composed_ratio.fold",
        "finance_analysis.domain.calculation.composed_ratio.calculation",
        "finance_analysis.domain.calculation.composed_ratio.calculation.windows",
        "finance_analysis.domain.calculation.composed_ratio.calculation.windows_flow",
        "finance_analysis.domain.calculation.composed_ratio.calculation.windows_opening",
        "finance_analysis.domain.calculation.composed_ratio.calculation.windows_stock",
        "finance_analysis.domain.calculation.composed_ratio.calculation.margin",
        "finance_analysis.domain.calculation.composed_ratio.calculation.escrow",
        "finance_analysis.domain.calculation.composed_ratio.gross_margin_pair",
        "finance_analysis.domain.calculation.composed_ratio.window_names",
    }
)

# Рёбра только вниз. isort ставит операторы по алфавиту, набор рёбер от этого не меняется.
_ALLOWED = frozenset(
    {
        (
            "finance_analysis.domain.calculation.composed_ratio",
            "finance_analysis.domain.calculation.composed_ratio.calculation.escrow",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio",
            "finance_analysis.domain.calculation.composed_ratio.calculation.margin",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio",
            "finance_analysis.domain.calculation.composed_ratio.calculation.windows",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio",
            "finance_analysis.domain.calculation.composed_ratio.core",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio",
            "finance_analysis.domain.calculation.composed_ratio.fold",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.core",
            "finance_analysis.domain.calculation.composed_ratio.composed_evaluate",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.core",
            "finance_analysis.domain.calculation.composed_ratio.composed_guard",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.core",
            "finance_analysis.domain.calculation.composed_ratio.composed_messages",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.core",
            "finance_analysis.domain.calculation.composed_ratio.composed_prepare",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.core",
            "finance_analysis.domain.calculation.composed_ratio.composed_trace",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_evaluate",
            "finance_analysis.domain.calculation.composed_ratio.composed_axes",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_evaluate",
            "finance_analysis.domain.calculation.composed_ratio.composed_fold",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_axes",
            "finance_analysis.domain.calculation.composed_ratio.calculation.windows",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_axes",
            "finance_analysis.domain.calculation.composed_ratio.composed_fold",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_axes",
            "finance_analysis.domain.calculation.composed_ratio.composed_messages",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_axes",
            "finance_analysis.domain.calculation.composed_ratio.composed_turnover",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_axes",
            "finance_analysis.domain.calculation.composed_ratio.fold",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_fold",
            "finance_analysis.domain.calculation.composed_ratio.calculation.escrow",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_fold",
            "finance_analysis.domain.calculation.composed_ratio.calculation.windows",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_fold",
            "finance_analysis.domain.calculation.composed_ratio.composed_messages",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_fold",
            "finance_analysis.domain.calculation.composed_ratio.fold",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_turnover",
            "finance_analysis.domain.calculation.composed_ratio.calculation.windows",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_turnover",
            "finance_analysis.domain.calculation.composed_ratio.composed_messages",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_turnover",
            "finance_analysis.domain.calculation.composed_ratio.fold",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_guard",
            "finance_analysis.domain.calculation.composed_ratio.window_names",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_admit",
            "finance_analysis.domain.calculation.composed_ratio.calculation.margin",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_admit",
            "finance_analysis.domain.calculation.composed_ratio.composed_guard",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_admit",
            "finance_analysis.domain.calculation.composed_ratio.composed_messages",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_admit",
            "finance_analysis.domain.calculation.composed_ratio.fold",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_prepare",
            "finance_analysis.domain.calculation.composed_ratio.calculation.windows",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_prepare",
            "finance_analysis.domain.calculation.composed_ratio.composed_admit",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_prepare",
            "finance_analysis.domain.calculation.composed_ratio.composed_messages",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_prepare",
            "finance_analysis.domain.calculation.composed_ratio.fold",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.composed_trace",
            "finance_analysis.domain.calculation.composed_ratio.fold",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.calculation.windows",
            "finance_analysis.domain.calculation.composed_ratio.calculation.windows_flow",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.calculation.windows",
            "finance_analysis.domain.calculation.composed_ratio.calculation.windows_opening",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.calculation.windows",
            "finance_analysis.domain.calculation.composed_ratio.calculation.windows_stock",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.calculation.windows",
            "finance_analysis.domain.calculation.composed_ratio.fold",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.calculation.windows_flow",
            "finance_analysis.domain.calculation.composed_ratio.calculation.windows_opening",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.calculation.windows_stock",
            "finance_analysis.domain.calculation.composed_ratio.calculation.windows_opening",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.calculation.windows_stock",
            "finance_analysis.domain.calculation.composed_ratio.fold",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.calculation.margin",
            "finance_analysis.domain.calculation.composed_ratio.fold",
        ),
        (
            "finance_analysis.domain.calculation.composed_ratio.calculation.margin",
            "finance_analysis.domain.calculation.composed_ratio.gross_margin_pair",
        ),
    }
)


def _module_name(path: Path) -> str:
    rel = path.relative_to(_ROOT / "src")
    parts = (
        rel.parent.parts if path.name == "__init__.py" else rel.with_suffix("").parts
    )
    return ".".join(parts)


def _base(package: str, node: ast.ImportFrom) -> str:
    if node.level == 0:
        return node.module or ""
    parts = package.split(".")
    if node.level > 1:
        parts = parts[: -(node.level - 1)]
    relative = node.module.split(".") if node.module else []
    return ".".join([*parts, *relative])


def _edges() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    modules = {_module_name(path) for path in _PACKAGE.rglob("*.py")}
    for path in _PACKAGE.rglob("*.py"):
        source = _module_name(path)
        package = ".".join(path.relative_to(_ROOT / "src").parent.parts)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in modules and alias.name != source:
                        found.add((source, alias.name))
                continue
            if not isinstance(node, ast.ImportFrom):
                continue
            base = _base(package, node)
            targets = []
            if base in modules and base != source:
                targets.append(base)
            for alias in node.names:
                child = f"{base}.{alias.name}" if base else alias.name
                if child in modules and child != source:
                    targets.append(child)
            for target in targets:
                if target.startswith(_PREFIX):
                    found.add((source, target))
    return found


def _has_cycle(edges: set[tuple[str, str]]) -> bool:
    graph: dict[str, set[str]] = {}
    for source, target in edges:
        graph.setdefault(source, set()).add(target)
    color: dict[str, int] = {}

    def visit(node: str) -> bool:
        color[node] = 1
        for nxt in graph.get(node, ()):
            state = color.get(nxt, 0)
            if state == 1 or (state == 0 and visit(nxt)):
                return True
        color[node] = 2
        return False

    return any(visit(node) for node in list(graph) if color.get(node, 0) == 0)


def test_composed_ratio_package_imports_in_a_fresh_interpreter():
    code = (
        "import finance_analysis.domain.calculation.composed_ratio.fold as fold\n"
        "import finance_analysis.domain.calculation.composed_ratio.calculation.escrow as escrow\n"
        "import finance_analysis.domain.calculation.composed_ratio.calculation.windows as windows\n"
        "import finance_analysis.domain.calculation.composed_ratio.calculation.margin as margin\n"
        "import finance_analysis.domain.calculation.composed_ratio.calculation as calculation\n"
        "import finance_analysis.domain.calculation.composed_ratio.core as core\n"
        "import finance_analysis.domain.calculation.composed_ratio as composed\n"
        "import finance_analysis.domain.calculation.coverage.engine.icr_lease as lease\n"
        "assert core.composed_ratio.__module__ == 'finance_analysis.domain.calculation.composed_ratio.core'\n"
        "assert composed.composed_ratio is core.composed_ratio\n"
        "assert composed.composed_ratio.__module__ == 'finance_analysis.domain.calculation.composed_ratio.core'\n"
        "assert fold.fold_side.__module__ == 'finance_analysis.domain.calculation.composed_ratio.fold'\n"
        "assert windows.select_cogs_window.__module__ == "
        "'finance_analysis.domain.calculation.composed_ratio.calculation.windows'\n"
        "assert margin.period_margin.__module__ == "
        "'finance_analysis.domain.calculation.composed_ratio.calculation.margin'\n"
        "assert escrow.escrow_coverage_book.__module__ == "
        "'finance_analysis.domain.calculation.composed_ratio.calculation.escrow'\n"
        "assert lease.lease_interest_coverage.__module__ == 'finance_analysis.domain.calculation.coverage.engine.icr_lease'\n"
        "assert calculation.__name__ == 'finance_analysis.domain.calculation.composed_ratio.calculation'\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr


def test_composed_ratio_package_dag_is_the_allowed_edges():
    modules = {_module_name(path) for path in _PACKAGE.rglob("*.py")}
    edges = _edges()
    assert modules == _MODULES
    assert edges == _ALLOWED
    assert not _has_cycle(edges)
