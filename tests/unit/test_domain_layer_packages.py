"""Импорт новых пакетов domain в чистом интерпретаторе и чтение JSON из wheel."""

from __future__ import annotations

import ast
import importlib
import os
import shutil
import subprocess
import sys
import warnings
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_SRC = _ROOT / "src"
_LAYERS = (
    "kernel",
    "book",
    "model_types",
    "catalog",
    "periods",
    "mapping",
    "calculation",
    "findings",
    "audit",
    "identities",
)


def _module_name(path: Path) -> str:
    rel = path.relative_to(_SRC)
    parts = list(rel.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _layer_modules() -> list[str]:
    names: list[str] = []
    for layer in _LAYERS:
        base = _SRC / "finance_analysis" / "domain" / layer
        for path in sorted(base.rglob("*.py")):
            names.append(_module_name(path))
    return names


def _run(code: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(_SRC)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [
            sys.executable,
            "-W",
            "error::DeprecationWarning:finance_analysis",
            "-c",
            code,
        ],
        check=False,
        capture_output=True,
        text=True,
        cwd=_ROOT,
        env=env,
    )


def test_each_new_module_imports_in_a_fresh_interpreter():
    modules = _layer_modules()
    failed: list[str] = []
    for module in modules:
        result = _run(f"import {module}")
        if result.returncode != 0:
            failed.append(f"{module}\n{result.stderr}")
    assert failed == []


def test_periods_barrel_import_does_not_warn():
    result = _run(
        "import finance_analysis.domain.periods as periods\n"
        "assert periods.MARKER_ACTUAL and periods.MARKER_PLAN and periods.MARKER_ESTIMATE\n"
    )
    assert result.returncode == 0, result.stderr


def test_importing_periods_barrel_here_does_not_warn():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        from finance_analysis.domain import periods

        assert periods.MARKER_ACTUAL


def _outside_barrel_names() -> dict[str, set[str]]:
    found = {layer: set() for layer in _LAYERS}
    files = list((_ROOT / "src").rglob("*.py")) + list((_ROOT / "tests").rglob("*.py"))
    for path in files:
        module = _module_name(path) if path.is_relative_to(_SRC) else ""
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.level or not node.module:
                continue
            prefix = "finance_analysis.domain."
            if not node.module.startswith(prefix):
                continue
            layer = node.module[len(prefix) :]
            if layer not in found:
                continue
            if module == f"finance_analysis.domain.{layer}" or module.startswith(
                f"finance_analysis.domain.{layer}."
            ):
                continue
            for alias in node.names:
                if alias.name != "*":
                    found[layer].add(alias.name)
    return found


def test_layer_all_matches_names_imported_from_outside():
    imported = _outside_barrel_names()
    for layer, names in imported.items():
        module = importlib.import_module(f"finance_analysis.domain.{layer}")
        assert set(module.__all__) == names, layer


_MAPPING_TEST_ONLY = frozenset(
    {
        "ABSTAIN",
        "ACCEPTED",
        "Assignment",
        "CITED_BY_TYPE",
        "NIL",
        "PREFERRED_LABEL",
        "assess",
        "expected_calibration_error",
        "fit_isotonic",
        "fit_platt",
        "fit_temperature",
        "formula_reference",
        "group_folds",
        "pair_status",
        "referenced_row",
        "risk_coverage_threshold",
        "summed_row_refs",
        "validate_model_types",
        "values_match",
    }
)


def test_mapping_barrel_omits_test_only_names():
    module = importlib.import_module("finance_analysis.domain.mapping")
    assert _MAPPING_TEST_ONLY.isdisjoint(module.__all__)
    assert "one_scale" not in module.__all__
    assert len(module.__all__) == 76


def _command(
    cmd: list[str], *, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=False, capture_output=True, text=True, cwd=cwd)


def _drop_build_junk() -> None:
    junk = [
        _ROOT / "build",
        *_ROOT.glob("*.egg-info"),
        *(_ROOT / "src").glob("*.egg-info"),
    ]
    for path in junk:
        if path.is_dir():
            shutil.rmtree(path)


def test_wheel_json_is_readable_and_yaml_configs_stay_out(tmp_path: Path):
    """Сборка тем же pip, что в CI: без сети и без отдельной ветки uv."""

    out = tmp_path / "dist"
    target = tmp_path / "prefix"
    try:
        built = _command(
            [
                sys.executable,
                "-m",
                "pip",
                "wheel",
                "--no-build-isolation",
                "--no-deps",
                "--no-index",
                "-w",
                str(out),
                str(_ROOT),
            ],
            cwd=_ROOT,
        )
        assert built.returncode == 0, built.stderr
        wheel = next(out.glob("*.whl"))
        installed = _command(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--target",
                str(target),
                "--no-deps",
                "--no-index",
                str(wheel),
            ]
        )
        assert installed.returncode == 0, installed.stderr
        (target / "configs").symlink_to(_ROOT / "configs")
        code = f"""
import json
from importlib.resources import files
from pathlib import Path

import finance_analysis
from finance_analysis.domain.catalog.financial_catalog import catalog_json_schema
from finance_analysis.domain.catalog.published_parquet import load_published_contract
from finance_analysis.domain.calculation.cashflow.graphs import _trace_validator

root = Path({str(target)!r})
assert Path(finance_analysis.__file__).is_relative_to(root)
assert catalog_json_schema()["$id"]
assert load_published_contract()["contract_version"]
assert _trace_validator() is not None
cash = files("finance_analysis.domain.catalog.contracts").joinpath("cash_balance_profile.json")
json.loads(cash.read_text(encoding="utf-8"))
narrate = files("finance_analysis.application.prompts").joinpath("narrate.json")
assert "user" in json.loads(narrate.read_text(encoding="utf-8"))
"""
        env = os.environ.copy()
        env["PYTHONPATH"] = str(target)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        read = subprocess.run(
            [sys.executable, "-c", code],
            check=False,
            capture_output=True,
            text=True,
            cwd=tmp_path,
            env=env,
        )
        assert read.returncode == 0, read.stderr
        packaged = {
            path.relative_to(target).as_posix()
            for path in (target / "finance_analysis").rglob("*")
            if path.is_file()
        }
        assert not any(name.endswith((".yaml", ".yml")) for name in packaged)
        assert (
            "finance_analysis/domain/catalog/contracts/financial_model_catalog.json"
            in packaged
        )
        assert (
            "finance_analysis/domain/catalog/contracts/published_parquet.json"
            in packaged
        )
        assert (
            "finance_analysis/domain/calculation/cashflow/contracts/meta_layer_graphs.json"
            in packaged
        )
        for name in ("mapping_pipeline", "choose_type", "draft", "narrate"):
            assert f"finance_analysis/application/prompts/{name}.json" in packaged
    finally:
        _drop_build_junk()


def test_barrel_all_names_resolve():
    layers = ("kernel", "mapping", "periods", "model_types", "catalog", "calculation")
    code = f"""
import importlib

layers = {layers!r}
for layer in layers:
    module = importlib.import_module(f"finance_analysis.domain.{{layer}}")
    for name in module.__all__:
        getattr(module, name)
    assert set(module.__dir__()) == set(module.__all__)
from finance_analysis.domain.mapping import SIGNAL_WEIGHTS
from finance_analysis.domain.mapping.rows.signals import WEIGHTS
assert SIGNAL_WEIGHTS is WEIGHTS
"""
    result = _run(code)
    assert result.returncode == 0, result.stderr
