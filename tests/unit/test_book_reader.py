"""Читатель книги не открывает Redis и Docker.

Семантические наборы и coverage берутся из маркера _done, не из манифеста сборки.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from finance_analysis.application import keys
from finance_analysis.application.acceptance import Accepted, Freshness
from finance_analysis.domain.book import Actor, Head
from finance_analysis.domain.kernel import NotFound

_SRC = Path(__file__).resolve().parents[2] / "src" / "finance_analysis" / "application"
_JOB = "ab" * 32
_BUILD = "0123456789abcdef"
_DERIVE = "fedcba9876543210"

_MANIFEST_DIM = "a/att/projection/dim_row.parquet"
_MANIFEST_PERIOD = "a/att/projection/dim_period.parquet"
_MANIFEST_FACTS = "a/att/projection/fact_observation.parquet"
_MANIFEST_LINKS = "a/att/projection/graph_links.parquet"
_MANIFEST_BINDINGS = "a/att/projection/bindings.parquet"
_MANIFEST_ROWS = "a/att/projection/row_semantics.parquet"
_MANIFEST_PERIODS = "a/att/projection/period_semantics.parquet"
_MANIFEST_COVERAGE = "a/att/projection/coverage.parquet"
_DONE_BINDINGS = "derived/x/a/01ARZ3NDEKTSV4RRFFQ69G5FAV/bindings.parquet"
_DONE_ROWS = "derived/x/a/01ARZ3NDEKTSV4RRFFQ69G5FAV/row_semantics.parquet"
_DONE_PERIODS = "derived/x/a/01ARZ3NDEKTSV4RRFFQ69G5FAV/period_semantics.parquet"
_DONE_COVERAGE = "derived/x/a/01ARZ3NDEKTSV4RRFFQ69G5FAV/coverage.parquet"
_DONE_DIM = "derived/x/a/01ARZ3NDEKTSV4RRFFQ69G5FAV/dim_row.parquet"


class _Store:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.reads: list[str] = []

    async def get(self, key: str) -> bytes:
        self.reads.append(key)
        if key not in self.objects:
            raise NotFound(key)
        return self.objects[key]

    async def stat(self, key: str):
        if key not in self.objects:
            return None
        return SimpleNamespace(etag="etag-1", key=key, size=len(self.objects[key]))

    def physical(self, key: str) -> str:
        return f"phys:{key}"


class _Parquet:
    def __init__(self) -> None:
        self.rows: dict[bytes, list[dict]] = {}

    async def read(self, payload: bytes) -> list[dict]:
        return self.rows[payload]


def _reader(store: _Store, parquet: _Parquet, **kwargs):
    from finance_analysis.application.book_reader import BookReader

    return BookReader(
        store,
        parquet,
        kwargs.get("glossary", SimpleNamespace()),
        kwargs.get("catalog", object()),
        ensure=kwargs.get("ensure", _unused_ensure),
        settings=kwargs.get("settings", SimpleNamespace(load_sync_sec=2)),
    )


async def _unused_ensure(*_args, **_kwargs):
    raise AssertionError("ensure не нужен")


def _head() -> Head:
    return Head(
        build_key=_BUILD, state_seq=3, derive_key=_DERIVE, versions={"glossary": "g-1"}
    )


def _put_book(store: _Store, parquet: _Parquet) -> None:
    blobs = {
        _MANIFEST_DIM: [{"side": "manifest", "name": "dim_row"}],
        _MANIFEST_PERIOD: [{"side": "manifest", "name": "dim_period"}],
        _MANIFEST_FACTS: [{"side": "manifest", "name": "fact_observation"}],
        _MANIFEST_LINKS: [{"side": "manifest", "name": "graph_links"}],
        _MANIFEST_BINDINGS: [{"side": "manifest", "name": "bindings"}],
        _MANIFEST_ROWS: [{"side": "manifest", "name": "row_semantics"}],
        _MANIFEST_PERIODS: [{"side": "manifest", "name": "period_semantics"}],
        _MANIFEST_COVERAGE: [{"side": "manifest", "name": "coverage"}],
        _DONE_BINDINGS: [{"side": "done", "name": "bindings"}],
        _DONE_ROWS: [{"side": "done", "name": "row_semantics"}],
        _DONE_PERIODS: [{"side": "done", "name": "period_semantics"}],
        _DONE_COVERAGE: [{"side": "done", "name": "coverage"}],
        _DONE_DIM: [{"side": "done", "name": "dim_row"}],
    }
    files_manifest = {}
    files_done = {}
    for rel, rows in blobs.items():
        payload = rel.encode()
        parquet.rows[payload] = rows
        store.objects[f"books/{_JOB}/{_BUILD}/{rel}"] = payload
        if rel.startswith("derived/"):
            files_done[rel] = {}
        else:
            files_manifest[rel] = {}
    store.objects[keys.manifest_key(_JOB, _BUILD)] = json.dumps(
        {"files": files_manifest}
    ).encode()
    store.objects[keys.derived_done(_JOB, _BUILD, _DERIVE)] = json.dumps(
        {"files": files_done}
    ).encode()


def _book():
    store, parquet = _Store(), _Parquet()
    _put_book(store, parquet)
    return _reader(store, parquet), store


@pytest.mark.asyncio
async def test_semantic_rows_and_paths_come_from_done_not_the_build_manifest():
    reader, _store = _book()
    head = _head()
    for name in ("bindings", "period_semantics", "row_semantics"):
        rows = await reader.dataset_rows(_JOB, head, name)
        assert rows == [{"side": "done", "name": name}]
    pinned = await reader.pin(_JOB, head)
    for name, rel in (
        ("bindings", _DONE_BINDINGS),
        ("period_semantics", _DONE_PERIODS),
        ("row_semantics", _DONE_ROWS),
    ):
        assert pinned["paths"][name] == f"phys:books/{_JOB}/{_BUILD}/{rel}"


@pytest.mark.asyncio
async def test_projection_paths_stay_on_the_manifest_and_coverage_stays_on_done():
    reader, _store = _book()
    head = _head()
    pinned = await reader.pin(_JOB, head)
    assert pinned["paths"]["dim_row"] == f"phys:books/{_JOB}/{_BUILD}/{_MANIFEST_DIM}"
    assert (
        pinned["paths"]["dim_period"]
        == f"phys:books/{_JOB}/{_BUILD}/{_MANIFEST_PERIOD}"
    )
    assert (
        pinned["paths"]["fact_observation"]
        == f"phys:books/{_JOB}/{_BUILD}/{_MANIFEST_FACTS}"
    )
    assert "graph_links" not in pinned["paths"]
    assert pinned["paths"]["coverage"] == f"phys:books/{_JOB}/{_BUILD}/{_DONE_COVERAGE}"
    assert await reader.dataset_rows(_JOB, head, "coverage") == [
        {"side": "done", "name": "coverage"}
    ]
    assert await reader.dataset_rows(_JOB, head, "dim_row") == [
        {"side": "manifest", "name": "dim_row"}
    ]
    assert await reader.dataset_rows(_JOB, head, "graph_links") == [
        {"side": "manifest", "name": "graph_links"}
    ]


def test_paths_omit_coverage_when_done_has_no_coverage_parquet():
    reader = _reader(_Store(), _Parquet())
    manifest = {
        "files": {
            _MANIFEST_FACTS: {},
            _MANIFEST_DIM: {},
            _MANIFEST_PERIOD: {},
            _MANIFEST_BINDINGS: {},
            _MANIFEST_ROWS: {},
            _MANIFEST_PERIODS: {},
            _MANIFEST_COVERAGE: {},
        }
    }
    done = {"files": {_DONE_BINDINGS: {}, _DONE_ROWS: {}, _DONE_PERIODS: {}}}
    paths = reader.paths(_JOB, _BUILD, manifest, done)
    assert "coverage" not in paths
    assert all(not value.endswith(_MANIFEST_COVERAGE) for value in paths.values())
    assert paths["bindings"] == f"phys:books/{_JOB}/{_BUILD}/{_DONE_BINDINGS}"
    assert paths["row_semantics"] == f"phys:books/{_JOB}/{_BUILD}/{_DONE_ROWS}"
    assert paths["period_semantics"] == f"phys:books/{_JOB}/{_BUILD}/{_DONE_PERIODS}"
    assert paths["fact_observation"] == f"phys:books/{_JOB}/{_BUILD}/{_MANIFEST_FACTS}"
    assert paths["dim_row"] == f"phys:books/{_JOB}/{_BUILD}/{_MANIFEST_DIM}"
    assert paths["dim_period"] == f"phys:books/{_JOB}/{_BUILD}/{_MANIFEST_PERIOD}"


@pytest.mark.asyncio
async def test_pin_keeps_five_keys():
    reader, _store = _book()
    pinned = await reader.pin(_JOB, _head())
    assert set(pinned) == {"build_key", "derive_key", "head", "paths", "manifest"}
    assert pinned["build_key"] == _BUILD
    assert pinned["derive_key"] == _DERIVE
    assert pinned["head"]["state_seq"] == 3


@pytest.mark.asyncio
async def test_read_head_returns_none_or_the_stored_head():
    store, parquet = _Store(), _Parquet()
    reader = _reader(store, parquet)
    assert await reader.read_head(_JOB) == (None, None)
    body = {
        "build_key": _BUILD,
        "state_seq": 4,
        "derive_key": _DERIVE,
        "versions": {"glossary": "g-9"},
        "mdl_version": "2",
        "fence": 7,
    }
    store.objects[keys.head_key(_JOB)] = json.dumps(body).encode()
    head, token = await reader.read_head(_JOB)
    assert token == "etag-1"
    assert head is not None
    assert head.build_key == _BUILD
    assert head.state_seq == 4
    assert head.derive_key == _DERIVE
    assert head.versions == {"glossary": "g-9"}
    assert head.mdl_version == "2"
    assert head.fence == 7
    assert head.token == "etag-1"


@pytest.mark.asyncio
async def test_package_for_falls_back_to_the_catalog(monkeypatch):
    catalog = object()
    seen: list[dict] = []

    class Glossary:
        async def document(self, version: str) -> dict:
            if version == "g-missing":
                raise NotFound(version)
            return {"version": version}

    def package_of(document: dict) -> str:
        seen.append(document)
        return f"pkg:{document['version']}"

    from finance_analysis.application import book_reader

    monkeypatch.setattr(book_reader, "package_of", package_of)
    reader = _reader(_Store(), _Parquet(), glossary=Glossary(), catalog=catalog)
    assert await reader.package_for("") is catalog
    assert await reader.package_for("none") is catalog
    assert await reader.package_for("core") is catalog
    assert await reader.package_for("g-live") == "pkg:g-live"
    assert seen == [{"version": "g-live"}]
    assert await reader.package_for("g-missing") is catalog


@pytest.mark.asyncio
async def test_head_ready_unwraps_ensure_without_a_facade():
    from finance_analysis.application.book_reader import BookReader

    calls: list[float] = []
    head = _head()
    accepted = Accepted({"id": "op"})

    async def ensure(_job, _actor, *, wait_sec: float):
        calls.append(wait_sec)
        return ensure.answer

    settings = SimpleNamespace(load_sync_sec=2)
    reader = BookReader(
        _Store(),
        _Parquet(),
        SimpleNamespace(),
        object(),
        ensure=ensure,
        settings=settings,
    )
    ensure.answer = accepted
    assert await reader.head_ready(_JOB, Actor(), 10) is accepted
    ensure.answer = Freshness(head)
    assert await reader.head_ready(_JOB, Actor(), 1) is head
    ensure.answer = Freshness(None)
    with pytest.raises(NotFound):
        await reader.head_ready(_JOB, Actor(), 10)
    ensure.answer = None
    with pytest.raises(NotFound):
        await reader.head_ready(_JOB, Actor(), 10)
    ensure.answer = head
    assert await reader.head_ready(_JOB, Actor(), 10) is head
    assert calls == [2, 1, 2, 2, 2]


@pytest.mark.asyncio
async def test_served_keeps_freshness_and_an_empty_head():
    calls: list[float] = []
    head = _head()
    accepted = Accepted({"id": "op"})

    async def ensure(_job, _actor, *, wait_sec: float):
        calls.append(wait_sec)
        return ensure.answer

    settings = SimpleNamespace(load_sync_sec=2)
    reader = _reader(_Store(), _Parquet(), ensure=ensure, settings=settings)
    ensure.answer = accepted
    assert await reader.served(_JOB, Actor(), 10) is accepted
    ensure.answer = Freshness(head)
    assert await reader.served(_JOB, Actor(), 1) == (head, True)
    ensure.answer = Freshness(None)
    assert await reader.served(_JOB, Actor(), 10) == (None, True)
    ensure.answer = None
    assert await reader.served(_JOB, Actor(), 10) == (None, False)
    ensure.answer = head
    assert await reader.served(_JOB, Actor(), 10) == (head, False)
    assert calls == [2, 1, 2, 2, 2]


def _imports_service(tree: ast.AST) -> list[int]:
    found = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module == "finance_analysis.application.service"
        ):
            found.append(node.lineno)
        if isinstance(node, ast.Import):
            for alias in node.names:
                if (
                    alias.name == "finance_analysis.application.service"
                    or alias.name.startswith("finance_analysis.application.service.")
                ):
                    found.append(node.lineno)
    return found


def _service_attributes(tree: ast.AST) -> list[int]:
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr == "service"
    ]


def test_analyses_and_compare_do_not_import_or_touch_service():
    paths = sorted((_SRC / "analyses").glob("*.py"))
    paths.append(_SRC / "compare.py")
    for path in paths:
        tree = ast.parse(path.read_text())
        assert _imports_service(tree) == [], path.name
        assert _service_attributes(tree) == [], path.name
    tree = ast.parse((_SRC / "book_reader.py").read_text())
    assert _imports_service(tree) == []
