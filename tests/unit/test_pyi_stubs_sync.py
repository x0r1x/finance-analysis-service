"""Публичные имена __init__.pyi совпадают с __all__ бочки.

Новый пакет со stub попадает в ту же проверку: обход идёт по
src/finance_analysis/**/__init__.pyi, без списка слоёв.
"""

from __future__ import annotations

import ast
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_SRC = _ROOT / "src" / "finance_analysis"


def _assign_value(tree: ast.AST, name: str) -> ast.AST | None:
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    return node.value
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
        ):
            return node.value
    return None


def _string_seq(node: ast.AST | None) -> set[str] | None:
    if node is None:
        return None
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return {
            item.value
            for item in node.elts
            if isinstance(item, ast.Constant) and isinstance(item.value, str)
        }
    return None


def _exports_keys(node: ast.AST | None) -> set[str] | None:
    if node is None:
        return None
    if isinstance(node, ast.Dict):
        keys: set[str] = set()
        for key in node.keys:
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                keys.add(key.value)
        return keys
    return None


def _stub_exports(tree: ast.AST) -> set[str]:
    declared = _string_seq(_assign_value(tree, "__all__"))
    if declared is not None:
        return declared
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*":
                    continue
                names.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".", 1)[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if not node.name.startswith("_"):
                names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and not target.id.startswith("_"):
                    names.add(target.id)
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and not node.target.id.startswith("_")
        ):
            names.add(node.target.id)
    return names


def _stub_packages() -> list[Path]:
    return sorted(path.parent for path in _SRC.rglob("__init__.pyi"))


def _lazy_facades() -> list[Path]:
    found: list[Path] = []
    for init in sorted(_SRC.rglob("__init__.py")):
        tree = ast.parse(init.read_text(encoding="utf-8"))
        if any(
            isinstance(node, ast.FunctionDef) and node.name == "__getattr__"
            for node in tree.body
        ):
            found.append(init.parent)
    return found


def _has_type_checking(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.If):
            test = node.test
            if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
                return True
            if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
                return True
        if (
            isinstance(node, ast.ImportFrom)
            and node.module == "typing"
            and any(alias.name == "TYPE_CHECKING" for alias in node.names)
        ):
            return True
    return False


def _stub_defines_getattr(tree: ast.AST) -> bool:
    return any(
        isinstance(node, ast.FunctionDef) and node.name == "__getattr__"
        for node in tree.body
    )


def test_pyi_stubs_match_package_all_and_exports():
    packages = _stub_packages()
    assert packages, "ожидался хотя бы один __init__.pyi"
    hits: list[str] = []
    for package in packages:
        init = package / "__init__.py"
        stub = package / "__init__.pyi"
        rel = package.relative_to(_ROOT).as_posix()
        init_tree = ast.parse(init.read_text(encoding="utf-8"))
        stub_tree = ast.parse(stub.read_text(encoding="utf-8"))
        exported = _stub_exports(stub_tree)
        declared = _string_seq(_assign_value(init_tree, "__all__"))
        if declared is None:
            hits.append(f"{rel}: нет __all__")
            continue
        if exported != declared:
            hits.append(f"{rel}: pyi {sorted(exported)} != __all__ {sorted(declared)}")
        runtime = _exports_keys(_assign_value(init_tree, "_EXPORTS"))
        if runtime is not None and runtime != declared:
            hits.append(
                f"{rel}: _EXPORTS {sorted(runtime)} != __all__ {sorted(declared)}"
            )
        if runtime is not None and exported != runtime:
            hits.append(f"{rel}: pyi {sorted(exported)} != _EXPORTS {sorted(runtime)}")
    assert hits == []


def test_lazy_facades_use_pep562_stubs():
    facades = _lazy_facades()
    assert facades, "ожидался хотя бы один ленивый фасад"
    hits: list[str] = []
    for package in facades:
        init = package / "__init__.py"
        stub = package / "__init__.pyi"
        rel = package.relative_to(_ROOT).as_posix()
        init_tree = ast.parse(init.read_text(encoding="utf-8"))
        if not stub.is_file():
            hits.append(f"{rel}: нет __init__.pyi")
            continue
        stub_tree = ast.parse(stub.read_text(encoding="utf-8"))
        if _has_type_checking(init_tree):
            hits.append(f"{rel}: TYPE_CHECKING в ленивом __init__.py")
        if _stub_defines_getattr(stub_tree):
            hits.append(f"{rel}: def __getattr__ в __init__.pyi")
        declared = _string_seq(_assign_value(init_tree, "__all__"))
        exported = _stub_exports(stub_tree)
        if declared is None:
            hits.append(f"{rel}: нет __all__")
        elif exported != declared:
            hits.append(f"{rel}: pyi {sorted(exported)} != __all__ {sorted(declared)}")
        runtime = _exports_keys(_assign_value(init_tree, "_EXPORTS"))
        if runtime is not None and declared is not None and runtime != declared:
            hits.append(
                f"{rel}: _EXPORTS {sorted(runtime)} != __all__ {sorted(declared)}"
            )
    assert hits == []
