"""Маршруты series, slice, expression и операций смотрят в соседние объекты.

Фасад не держит швы журнала, BookReader, instance_id и снимок каталога.
Снаружи класса имена svc и service тоже не зовут снятые швы.
"""

from __future__ import annotations

import ast
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_BOOKS = _ROOT / "src/finance_analysis/adapters/api/route/books.py"
_OPERATIONS = _ROOT / "src/finance_analysis/adapters/api/route/operations.py"


def _attr_chain(node: ast.AST) -> tuple[str, ...] | None:
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name) and current.id == "service":
        parts.append("service")
        return tuple(reversed(parts))
    if not isinstance(current, ast.Call):
        return None
    func = current.func
    if (
        not isinstance(func, ast.Name)
        or func.id != "svc"
        or current.args
        or current.keywords
    ):
        return None
    parts.append("svc")
    return tuple(reversed(parts))


def _chains(path: Path) -> set[tuple[str, ...]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        chain for node in ast.walk(tree) if (chain := _attr_chain(node)) is not None
    }


_JOURNAL = frozenset(
    {"create_op", "finish_op", "get_op", "wait_op", "cancel_op", "list_ops"}
)
_SERVICE = _ROOT / "src/finance_analysis/application/service/facade.py"

_BARE_SAMPLE = """
class Facade:
    async def create_op(self):
        return await self.ops.create_op()

    async def work(self):
        await self.create_op(
            "book.load",
        )
        self.finish_op("id", "failed")
        getattr(self, "get_op")
        await self.ops.wait_op("id", 1)
        getattr(self.ops, "list_ops")
"""


def _facade() -> ast.ClassDef:
    for node in ast.parse(_SERVICE.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.ClassDef) and node.name == "FasService":
            return node
    raise AssertionError("FasService")


def _class_named(source: str, name: str) -> ast.ClassDef:
    for node in ast.parse(source).body:
        if isinstance(node, ast.ClassDef) and node.name == name:
            return node
    raise AssertionError(name)


def _method_names(cls: ast.ClassDef, names: frozenset[str]) -> set[str]:
    return {
        item.name
        for item in cls.body
        if isinstance(item, ast.AsyncFunctionDef | ast.FunctionDef)
        and item.name in names
    }


def _self_mentions(cls: ast.ClassDef, names: frozenset[str]) -> list[tuple[int, str]]:
    """self.<имя> (вызов, голое имя, присваивание) и getattr/setattr(self, "<имя>")."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(cls):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "self"
            and node.attr in names
        ):
            found.append((node.lineno, node.attr))
            continue
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        if node.func.id not in {"getattr", "setattr"} or len(node.args) < 2:
            continue
        receiver, key = node.args[0], node.args[1]
        if (
            isinstance(receiver, ast.Name)
            and receiver.id == "self"
            and isinstance(key, ast.Constant)
            and key.value in names
        ):
            found.append((node.lineno, str(key.value)))
    return found


def _journal_methods(cls: ast.ClassDef) -> set[str]:
    return _method_names(cls, _JOURNAL)


def _bare_journal_uses(cls: ast.ClassDef) -> list[tuple[int, str]]:
    return _self_mentions(cls, _JOURNAL)


_SEAMS = frozenset({"_read_head", "_dataset_rows", "_head_ready", "_manifest"})

_SEAM_SAMPLE = """
class Facade:
    async def _read_head(self, job_id):
        return await self.books.read_head(job_id)

    async def _dataset_rows(self, job_id, head, dataset):
        return await self.books.dataset_rows(job_id, head, dataset)

    async def _head_ready(self, job_id, actor, wait_sec):
        return await self.books.head_ready(job_id, actor, wait_sec)

    async def _manifest(self, job_id, build):
        return await self.books.manifest(job_id, build)

    async def work(self):
        await self._read_head(
            "job",
        )
        self._dataset_rows("job", None, "dim_row")
        saved = self._head_ready
        self._manifest = None
        getattr(self, "_read_head")
        setattr(self, "_dataset_rows", None)
        await self.books.manifest("job", "build")
        getattr(self.books, "dataset_rows")
        setattr(self.books, "read_head", None)
"""


def _books_mentions(cls: ast.ClassDef) -> list[tuple[int, str]]:
    """self.books.<имя> и getattr/setattr(self.books, "<имя>")."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(cls):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Attribute)
            and isinstance(node.value.value, ast.Name)
            and node.value.value.id == "self"
            and node.value.attr == "books"
        ):
            found.append((node.lineno, node.attr))
            continue
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        if node.func.id not in {"getattr", "setattr"} or len(node.args) < 2:
            continue
        receiver, key = node.args[0], node.args[1]
        if (
            isinstance(receiver, ast.Attribute)
            and isinstance(receiver.value, ast.Name)
            and receiver.value.id == "self"
            and receiver.attr == "books"
            and isinstance(key, ast.Constant)
            and isinstance(key.value, str)
        ):
            found.append((node.lineno, key.value))
    return found


def test_http_routes_bind_queries_and_ops() -> None:
    books = _chains(_BOOKS)
    assert ("service", "queries", "series") in books
    assert ("service", "queries", "slice") in books
    assert ("service", "queries", "expression") in books
    operations = _chains(_OPERATIONS)
    assert ("service", "ops", "wait_op") in operations
    assert ("service", "ops", "get_op") in operations
    assert ("service", "ops", "list_ops") in operations
    assert ("service", "ops", "cancel_op") in operations


_SERVICE_ROOT_SAMPLE = """
def work(service, local_service):
    return service.queries.series
    return local_service.queries.slice
"""


def test_attr_chain_accepts_service_name() -> None:
    tree = ast.parse(_SERVICE_ROOT_SAMPLE)
    chains = {
        chain for node in ast.walk(tree) if (chain := _attr_chain(node)) is not None
    }
    assert ("service", "queries", "series") in chains
    assert all(chain[0] != "local_service" for chain in chains)


def _nested_helper(name: str) -> ast.AsyncFunctionDef:
    tree = ast.parse(
        (_ROOT / "src/finance_analysis/adapters/api/route/registry.py").read_text()
    )
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == name:
            return node
    raise AssertionError(name)


def test_calc_and_write_require_service() -> None:
    for name in ("calc", "write"):
        fn = _nested_helper(name)
        names = [arg.arg for arg in fn.args.kwonlyargs]
        index = names.index("service")
        assert fn.args.kw_defaults[index] is None


def _state_service_read(node: ast.AST) -> str | None:
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
    ):
        if (
            len(node.args) >= 2
            and isinstance(node.args[0], ast.Attribute)
            and node.args[0].attr == "state"
        ):
            key = node.args[1]
            if isinstance(key, ast.Constant) and key.value == "service":
                return "getattr state.service"
        return None
    if (
        not isinstance(node, ast.Attribute)
        or node.attr != "service"
        or not isinstance(node.ctx, ast.Load)
    ):
        return None
    state = node.value
    if not isinstance(state, ast.Attribute) or state.attr != "state":
        return None
    owner = state.value
    if isinstance(owner, ast.Attribute) and owner.attr == "fastapi":
        return "fastapi.state.service"
    if isinstance(owner, ast.Attribute) and owner.attr == "app":
        return "app.state.service"
    if isinstance(owner, ast.Name) and owner.id == "app":
        return "app.state.service"
    return None


def _calls_get_service(func: ast.AST) -> bool:
    if isinstance(func, ast.Name):
        return func.id == "get_service"
    return isinstance(func, ast.Attribute) and func.attr == "get_service"


def _banned_calls(tree: ast.AST) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in {"svc", "_svc"}:
            found.append((node.lineno, node.id))
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and (
            node.name == "register" or node.name.startswith("register_")
        ):
            params = (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
            for arg in params:
                if arg.arg == "svc":
                    found.append((arg.lineno, "svc"))
        if isinstance(node, ast.keyword) and node.arg == "svc":
            found.append((node.lineno, "svc="))
        read = _state_service_read(node)
        if read is not None:
            found.append((node.lineno, read))
        if isinstance(node, ast.Call) and _calls_get_service(node.func):
            found.append((node.lineno, "get_service()"))
        aliases = node.names if isinstance(node, ast.Import | ast.ImportFrom) else ()
        for alias in aliases:
            if alias.name != "get_service":
                continue
            reason = "import get_service as" if alias.asname else "import get_service"
            found.append((node.lineno, reason))
    return found


_BANNED_POSITIVE = """
import get_service
from finance_analysis.adapters.api.deps import get_service

def register_routes(app, svc):
    register_routes(app, svc=_svc)
    x = request.app.state.service
    y = box.fastapi.state.service
    z = getattr(box.state, "service")
    seen = svc
    import get_service as hidden
    deps.get_service(request)
    return get_service(request)
"""

_BANNED_NEGATIVE = """
from fastapi import Depends
from finance_analysis.adapters.api.deps import ServiceDep

def work(service: ServiceDep, app):
    Depends(get_service)
    app.state.service = service
    getattr(service, "queries")
    return service.queries.series
"""


def test_banned_calls_see_svc_keyword_and_state_read() -> None:
    reasons = [reason for _, reason in _banned_calls(ast.parse(_BANNED_POSITIVE))]
    assert reasons.count("svc") >= 2
    assert {
        "svc=",
        "_svc",
        "app.state.service",
        "fastapi.state.service",
        "getattr state.service",
    } <= set(reasons)
    assert "import get_service as" in reasons
    assert reasons.count("import get_service") >= 2
    assert reasons.count("get_service()") >= 2


def test_banned_calls_spare_depends_and_service_chain() -> None:
    assert _banned_calls(ast.parse(_BANNED_NEGATIVE)) == []


_ROUTE_METHODS = frozenset({"get", "post", "put", "delete", "patch", "api_route"})


def _is_route_handler(node: ast.AST) -> bool:
    if not isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef):
        return False
    for deco in node.decorator_list:
        func = deco.func if isinstance(deco, ast.Call) else deco
        if isinstance(func, ast.Attribute) and func.attr in _ROUTE_METHODS:
            return True
    return False


def test_handler_modules_import_service_dep() -> None:
    route = _ROOT / "src/finance_analysis/adapters/api/route"
    found = []
    for path in sorted(route.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if not any(_is_route_handler(node) for node in ast.walk(tree)):
            continue
        imported = [
            alias.name
            for node in tree.body
            if isinstance(node, ast.ImportFrom)
            for alias in node.names
            if alias.name == "ServiceDep" and alias.asname is None
        ]
        assert imported, path.name
        found.append(path.name)
    assert found == [
        "analyses.py",
        "book_views.py",
        "books.py",
        "glossary.py",
        "metrics_catalog.py",
        "operations.py",
        "profiles.py",
    ]


def test_routes_and_app_do_not_name_svc() -> None:
    roots = (
        _ROOT / "src/finance_analysis/adapters/api/route",
        _ROOT / "src/finance_analysis/adapters/api/app.py",
    )
    for root in roots:
        paths = sorted(root.rglob("*.py")) if root.is_dir() else (root,)
        for path in paths:
            hits = _banned_calls(ast.parse(path.read_text(encoding="utf-8")))
            assert hits == [], (path, hits)


def test_journal_gate_sees_multiline_bare_call_and_getattr() -> None:
    uses = _bare_journal_uses(_class_named(_BARE_SAMPLE, "Facade"))
    assert {name for _, name in uses} == {"create_op", "finish_op", "get_op"}
    assert len(uses) == 3


def test_facade_journal_aliases_are_gone() -> None:
    cls = _facade()
    assert _bare_journal_uses(cls) == []
    assert _journal_methods(cls) == set()


def test_seam_gate_sees_defs_bare_refs_and_spares_books() -> None:
    cls = _class_named(_SEAM_SAMPLE, "Facade")
    uses = _self_mentions(cls, _SEAMS)
    assert {name for _, name in uses} == set(_SEAMS)
    assert len(uses) == 6
    assert _method_names(cls, _SEAMS) == set(_SEAMS)
    allowed = _books_mentions(cls)
    assert {name for _, name in allowed} == {
        "read_head",
        "dataset_rows",
        "head_ready",
        "manifest",
    }
    assert len(allowed) == 7
    assert {line for line, _ in allowed}.isdisjoint({line for line, _ in uses})


def test_facade_book_reader_seams_are_gone() -> None:
    cls = _facade()
    assert _self_mentions(cls, _SEAMS) == []
    assert _method_names(cls, _SEAMS) == set()


_REMOVED = _JOURNAL | _SEAMS | frozenset({"instance_id", "financial_model_catalog"})
_RECEIVERS = frozenset({"svc", "service"})

_FACADE_SAMPLE = """
class Facade:
    @property
    def instance_id(self):
        return self.ops.instance_id

    def financial_model_catalog(self):
        return self.financial_catalog.as_dict()

    def work(self):
        owner = self.instance_id
        self.instance_id = "x"
        getattr(self, "financial_model_catalog")
        setattr(self, "instance_id", "y")
        return self.financial_catalog.as_dict()
        await self.ops.get_op("id")
"""

_OUTSIDE_SAMPLE = """
async def work(svc, service):
    svc._read_head(
        "job",
    )
    service.create_op("k", None, None, {})
    svc().financial_model_catalog()
    service.instance_id
    getattr(svc, "_manifest")
    setattr(service, "list_ops", None)
    svc().ops.get_op("id")
    service.ops.instance_id
    svc().financial_catalog.as_dict()
    await svc.books.read_head("job")
    service.financial_model_indicator("dscr")
    service.spawn(None)
    self.instance_id
"""

_ALIAS_SAMPLE = """
def bind():
    service = svc()
    service.instance_id
    service.financial_model_catalog()
    getattr(service, "instance_id")
    service.spawn(None)
    service.ops.instance_id
    service.financial_catalog.as_dict()
"""


def _is_receiver(node: ast.AST) -> bool:
    if isinstance(node, ast.Name) and node.id in _RECEIVERS:
        return True
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _RECEIVERS
        and not node.args
        and not node.keywords
    )


def _receiver_mentions(tree: ast.AST, names: frozenset[str]) -> list[tuple[int, str]]:
    """Ближний атрибут svc/service и getattr/setattr на них. Цепочка ops/books не шов."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and _is_receiver(node.value)
            and node.attr in names
        ):
            found.append((node.lineno, node.attr))
            continue
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        if node.func.id not in {"getattr", "setattr"} or len(node.args) < 2:
            continue
        receiver, key = node.args[0], node.args[1]
        if (
            _is_receiver(receiver)
            and isinstance(key, ast.Constant)
            and key.value in names
        ):
            found.append((node.lineno, str(key.value)))
    return found


def test_facade_gate_flags_instance_and_catalog_and_spares_owners() -> None:
    cls = _class_named(_FACADE_SAMPLE, "Facade")
    uses = _self_mentions(cls, _REMOVED)
    assert {name for _, name in uses} == {"instance_id", "financial_model_catalog"}
    assert len(uses) == 4
    assert _method_names(cls, _REMOVED) == {"instance_id", "financial_model_catalog"}


def test_outside_gate_flags_svc_and_service_and_spares_nested() -> None:
    uses = _receiver_mentions(ast.parse(_OUTSIDE_SAMPLE), _REMOVED)
    names = {name for _, name in uses}
    assert names == {
        "_read_head",
        "create_op",
        "financial_model_catalog",
        "instance_id",
        "_manifest",
        "list_ops",
    }
    assert len(uses) == 6
    assert [name for _, name in uses].count("instance_id") == 1
    assert "spawn" not in names


def test_outside_gate_flags_service_alias_of_svc() -> None:
    uses = _receiver_mentions(ast.parse(_ALIAS_SAMPLE), _REMOVED)
    assert len(uses) == 3
    assert [name for _, name in uses].count("instance_id") == 2
    assert [name for _, name in uses].count("financial_model_catalog") == 1
    assert {name for _, name in uses} == {"instance_id", "financial_model_catalog"}


def test_facade_removed_names_are_gone() -> None:
    cls = _facade()
    assert _self_mentions(cls, _REMOVED) == []
    assert _method_names(cls, _REMOVED) == set()


def test_removed_seams_stay_off_svc_and_service() -> None:
    roots = (
        _ROOT / "src/finance_analysis/application",
        _ROOT / "tests",
        _ROOT / "src/finance_analysis/adapters/api/route",
    )
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            assert _receiver_mentions(tree, _REMOVED) == [], path
    route = roots[2]
    for path in route.glob("*.py"):
        for chain in _chains(path):
            # Голый svc() — это service = svc(), у вызова нет атрибута шва.
            if len(chain) < 2:
                continue
            assert chain[1] not in _REMOVED, (path, chain)
    metrics = _chains(route / "metrics_catalog.py")
    assert ("service", "financial_catalog", "as_dict") in metrics
    assert ("service", "financial_model_indicator") in metrics
