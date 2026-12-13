"""Домен не импортирует частные имена друг у друга."""

from __future__ import annotations

import ast
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_DOMAIN = _ROOT / "src" / "finance_analysis" / "domain"


def _package(path: Path) -> str:
    rel = path.relative_to(_ROOT / "src")
    return ".".join(rel.parent.parts)


def _is_private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _resolved_module(package: str, node: ast.ImportFrom) -> str:
    if node.level == 0:
        return node.module or ""
    parts = package.split(".")
    if node.level > 1:
        parts = parts[: -(node.level - 1)]
    relative = node.module.split(".") if node.module else []
    return ".".join([*parts, *relative])


def _private_domain_imports(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text, filename=str(path))
    package = _package(path)
    rel = path.relative_to(_ROOT).as_posix()
    hits: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        module = _resolved_module(package, node)
        if module != "finance_analysis.domain" and not module.startswith("finance_analysis.domain."):
            continue
        segments = module.split(".")
        domain_at = segments.index("domain")
        for segment in segments[domain_at + 1 :]:
            if _is_private(segment):
                hits.append(f"{rel}:{node.lineno} {module}")
                break
        for alias in node.names:
            if _is_private(alias.name):
                hits.append(f"{rel}:{alias.lineno} {alias.name}")
    return hits


def test_domain_modules_do_not_import_private_names():
    hits: list[str] = []
    for path in sorted(_DOMAIN.rglob("*.py")):
        hits.extend(_private_domain_imports(path))
    assert hits == []
