"""Пакетный __init__.py — тонкий фасад.

В теле разрешены докстринг, import / from ... import, if TYPE_CHECKING:,
присваивания __all__, _EXPORTS, _ALIASES, _RUNTIME, __version__ и функции
__getattr__ / __dir__. Класс, другая функция, другое присваивание или вызов —
нарушение.

Однофайловый пакет без других .py и без подпакета не держит код в __init__.py.
Контейнер ресурсов (.json / .sql / .lua) может оставить пустой файл или один
докстринг. Список исключений пуст.
"""

from __future__ import annotations

import ast
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_SRC = _ROOT / "src" / "finance_analysis"
_ALLOWED_ASSIGN = frozenset(
    {"__all__", "_EXPORTS", "_ALIASES", "_RUNTIME", "__version__"}
)
_ALLOWED_FUNCS = frozenset({"__getattr__", "__dir__"})
_RESOURCE_SUFFIXES = frozenset({".json", ".sql", ".lua"})
_PACKAGE_COUNT = 60


def _is_docstring(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _is_type_checking(node: ast.AST) -> bool:
    if not isinstance(node, ast.If) or node.orelse:
        return False
    test = node.test
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _assign_names(node: ast.AST) -> list[str]:
    targets: list[ast.AST] = []
    if isinstance(node, ast.Assign):
        targets = list(node.targets)
    elif isinstance(node, ast.AnnAssign) and node.target is not None:
        targets = [node.target]
    names: list[str] = []
    for target in targets:
        if isinstance(target, ast.Name):
            names.append(target.id)
        else:
            names.append("")
    return names


def _facade_violations(source: str) -> list[str]:
    tree = ast.parse(source)
    body = tree.body
    start = 1 if body and _is_docstring(body[0]) else 0
    hits: list[str] = []
    for node in body[start:]:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if _is_type_checking(node):
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            names = _assign_names(node)
            if names and all(name in _ALLOWED_ASSIGN for name in names):
                continue
            hits.append(f"{node.lineno} assign {names}")
            continue
        if isinstance(node, ast.FunctionDef) and node.name in _ALLOWED_FUNCS:
            continue
        label = getattr(node, "name", type(node).__name__)
        hits.append(f"{node.lineno} {type(node).__name__} {label}")
    return hits


def _init_has_code(source: str) -> bool:
    tree = ast.parse(source)
    if not tree.body:
        return False
    return not (len(tree.body) == 1 and _is_docstring(tree.body[0]))


def _package_dirs(root: Path) -> list[Path]:
    return sorted(path.parent for path in root.rglob("__init__.py"))


def _is_single_file_package(package: Path) -> bool:
    others = [path for path in package.glob("*.py") if path.name != "__init__.py"]
    subpackages = [
        path
        for path in package.iterdir()
        if path.is_dir() and (path / "__init__.py").is_file()
    ]
    return not others and not subpackages


def _has_resources(package: Path) -> bool:
    return any(
        path.suffix in _RESOURCE_SUFFIXES
        for path in package.iterdir()
        if path.is_file()
    )


def test_package_count_is_at_least_sixty():
    packages = _package_dirs(_SRC)
    assert len(packages) >= _PACKAGE_COUNT
    assert all((package / "__init__.py").is_file() for package in packages)


def test_package_inits_are_thin_facades():
    hits: list[str] = []
    for package in _package_dirs(_SRC):
        init = package / "__init__.py"
        rel = init.relative_to(_ROOT).as_posix()
        hits.extend(
            f"{rel}:{item}"
            for item in _facade_violations(init.read_text(encoding="utf-8"))
        )
    assert hits == []


def test_single_file_packages_keep_no_code_in_init():
    hits: list[str] = []
    for package in _package_dirs(_SRC):
        if not _is_single_file_package(package):
            continue
        init = package / "__init__.py"
        source = init.read_text(encoding="utf-8")
        rel = init.relative_to(_ROOT).as_posix()
        if _has_resources(package):
            if _init_has_code(source):
                hits.append(rel)
            continue
        if _init_has_code(source):
            hits.append(rel)
    assert hits == []


def test_limiter_allows_facade_metadata_imports_and_lazy_exports():
    source = '''"""facade"""
from __future__ import annotations
import importlib
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from .mod import Name as Name
__all__ = ("Name",)
_EXPORTS = {"Name": "mod"}
_ALIASES = {}
_RUNTIME = None
__version__ = "0"
def __getattr__(name: str):
    raise AttributeError(name)
def __dir__() -> list[str]:
    return list(__all__)
'''
    assert _facade_violations(source) == []


def test_limiter_catches_class_def_assign_and_call():
    assert _facade_violations("class Analyses:\n    pass\n") == ["1 ClassDef Analyses"]
    assert _facade_violations("def load(name):\n    return name\n") == [
        "1 FunctionDef load"
    ]
    assert _facade_violations("RULES = ()\n") == ["1 assign ['RULES']"]
    assert _facade_violations("load()\n") == ["1 Expr Expr"]


def test_limiter_treats_docstring_only_as_no_code():
    assert _init_has_code("") is False
    assert _init_has_code('"""resources"""\n') is False
    assert _init_has_code("from .loader import load\n") is True
