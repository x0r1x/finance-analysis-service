"""База mapping: ключ следует из записанных входов, сдвиг — из членов отпечатка."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from finance_analysis.application.catalog import load_git_document
from finance_analysis.application.financial_catalog import load_financial_catalog
from finance_analysis.application.model_types import load_model_types
from finance_analysis.application.sheet_roles import sheet_roles_version
from finance_analysis.domain.book import derive_key_for
from finance_analysis.domain.derive_fingerprint import (
    _files,
    configs_root,
    derive_fingerprint,
    package_root,
)
from finance_analysis.domain.glossary_release import version_for

MANIFEST = Path(__file__).resolve().parents[2] / "eval" / "mapping" / "baseline.json"
MAIN_SHA = "f70cfee58f0ccc44c3fbb7233a94a3e60454f9ab"


def _manifest() -> dict:
    assert MANIFEST.is_file()
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def _members() -> dict[str, str]:
    pairs = _files(package_root(), configs_root())
    return {path: hashlib.sha256(body).hexdigest() for path, body in pairs}


def _changed(parent: dict[str, str], current: dict[str, str]) -> list[str]:
    paths = sorted(set(parent) | set(current))
    return [path for path in paths if parent.get(path) != current.get(path)]


def test_derive_key_matches_the_recorded_inputs():
    manifest = _manifest()
    inputs = dict(manifest["derive_inputs"])
    assert derive_fingerprint() == manifest["fas_derive_version"]
    assert derive_key_for(**inputs) == manifest["derive_key"]
    parent = manifest["parent"]
    # Ключ родителя — записанный на main, а не пересчёт тем же глоссарием.
    assert parent["commit"] == MAIN_SHA
    assert parent["derive_key"] == "94807590de704208"
    assert parent["fas_derive_version"] == "7e572a3d237a0c426a127aa9076cf00b271b5c5292d9b5a72da2f485197912bd"
    assert manifest["commit"] == "a50095bbce8690ffe1b5a84c809cd50ad6f5587c"
    assert manifest["command"] == "uv run fas eval mapping"
    assert manifest["comparable_to_previous"] is False
    assert manifest["catalog_version"] == "23083259ed2f42cd"
    assert load_financial_catalog().version == manifest["catalog_version"]
    assert version_for(1, load_git_document()) == manifest["glossary"]
    assert load_model_types().version == inputs["model_types_version"]
    assert sheet_roles_version() == inputs["sheet_roles_version"]
    by_id = {book["id"]: book for book in manifest["books"]}
    assert by_id["packt"]["counts"] == {"ambiguous": 2, "bound": 14, "not_applicable": 4, "unknown": 77}
    assert by_id["rvi"]["counts"] == {"ambiguous": 10, "bound": 14, "not_applicable": 9, "unknown": 205}
    assert {book["derive_key"] for book in manifest["books"]} == {manifest["derive_key"]}


def test_fingerprint_delta_is_the_changed_members():
    manifest = _manifest()
    changed = _changed(manifest["parent"]["members"], _members())
    assert changed == manifest["changed_members"]


def test_parent_members_are_the_main_tree():
    from finance_analysis.application.mapping_baseline import member_hashes_at

    probe = subprocess.run(["git", "cat-file", "-e", f"{MAIN_SHA}^{{commit}}"], check=False)
    if probe.returncode != 0:
        pytest.skip("родительский коммит main отсутствует в этом checkout")
    assert _manifest()["parent"]["members"] == member_hashes_at(MAIN_SHA)


def test_assemble_keeps_the_main_parent_key():
    from finance_analysis.application.mapping_baseline import assemble_mapping_baseline

    parent = {
        "derive_key": "8b310e3be2d3a418",
        "fas_derive_version": "parent-fp",
        "glossary": "g-0001:old",
        "command": "uv run fas eval mapping",
        "catalog_version": "e5e47aa50edf3a3e",
        "calibrator": "none",
        "models": "off",
        "taxonomy": "core-1",
        "derive_inputs": {"glossary_version": "g-0001:old"},
    }
    derive_inputs = {
        "calibrator_version": "none",
        "clm_model": "",
        "embed_model": "",
        "glossary_version": "g-0001:new",
        "model_type_seq": 0,
        "model_types_version": "types",
        "profile_version": "p-0",
        "rerank_model": "",
        "sheet_roles_version": "roles",
        "state_seq": 0,
        "taxonomy_version": "core-1",
    }
    doc = assemble_mapping_baseline(
        commit="b90689b6707fc20a1eb6f32be9468cbf3f2f6fd4",
        parent_commit="a972287e5d9a256033b2ee0e8dbf2e323238f435",
        parent=parent,
        parent_members={"domain/mapping.py": "old"},
        current_members_map={"domain/mapping.py": "new"},
        books=[],
        derive_inputs=derive_inputs,
        derive_key="07d2a4ad90a4577b",
        fas_derive_version="current-fp",
        glossary="g-0001:new",
        catalog_version="e5e47aa50edf3a3e",
        calibrator="none",
        models="off",
        command="uv run fas eval mapping",
        metrics={"books": 0},
    )
    assert doc["parent"]["derive_key"] == "8b310e3be2d3a418"
    assert doc["parent"]["commit"] == "a972287e5d9a256033b2ee0e8dbf2e323238f435"
    assert doc["comparable_to_previous"] is False
    assert doc["changed_members"] == ["domain/mapping.py"]
    assert doc["commit"] == "b90689b6707fc20a1eb6f32be9468cbf3f2f6fd4"


async def test_eval_mapping_writes_the_baseline(tmp_path, monkeypatch):
    from finance_analysis.application import mapping_baseline as writer

    parent = {
        "derive_key": "8b310e3be2d3a418",
        "fas_derive_version": "parent-fp",
        "glossary": "g-0001:old",
        "command": "uv run fas eval mapping",
        "catalog_version": "e5e47aa50edf3a3e",
        "calibrator": "none",
        "models": "off",
        "taxonomy": "core-1",
        "derive_inputs": {"glossary_version": "g-0001:old"},
    }
    monkeypatch.setattr(writer, "parent_revision", lambda: "a972287e5d9a256033b2ee0e8dbf2e323238f435")
    monkeypatch.setattr(writer, "baseline_at", lambda _commit: parent)
    monkeypatch.setattr(writer, "member_hashes_at", lambda _commit: {"domain/mapping.py": "old"})
    monkeypatch.setattr(writer, "head_revision", lambda: "run-sha")
    monkeypatch.setattr(writer, "package_of", lambda _document: None)

    class Head:
        def __init__(self) -> None:
            self.state_seq = 0
            self.versions = {
                "glossary": "g-0001:new",
                "taxonomy": "core-1",
                "calibrator": "none",
                "profile": "p-0",
                "models": {},
                "model_types": "types",
                "model_type_seq": 0,
                "sheet_roles": "roles",
            }

    class Eval:
        def eval_set(self):
            return [{"id": "packt", "job_id": "job"}]

        async def book(self, _job_id, _package, *, calibrator=None):
            return [{"status": "bound", "binding_key": "k"}], []

    class Glossary:
        async def ensure(self):
            return {"active": "g-0001:new"}

        async def document(self, _version):
            return {"concepts": {}}

    class Settings:
        fas_eval_dir = str(tmp_path)

    class Service:
        evaluator = Eval()
        glossary = Glossary()
        calibrators = type("C", (), {"version": "none"})()
        settings = Settings()

        def __init__(self) -> None:
            self.books = SimpleNamespace(read_head=self.read_head)

        async def read_head(self, _job_id):
            return Head(), None

    report = {
        "summary": {
            "accepted": 1,
            "books": 1,
            "brier": None,
            "ece": None,
            "false_binding_rate": 0.0,
            "false_binding_rate_metric": 0.0,
            "nil_precision": 1.0,
            "nil_recall": 1.0,
            "nil_recall_critical": 1.0,
            "top1": {},
            "top1_by_book": {},
        },
        "targets": {"passed": False},
    }
    path = await writer.record_mapping_baseline(Service(), report, None)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert path == tmp_path / "mapping" / "baseline.json"
    assert saved["commit"] == "run-sha"
    assert saved["parent"]["derive_key"] == "8b310e3be2d3a418"
    assert saved["command"] == "uv run fas eval mapping"
    assert saved["books"][0]["counts"] == {"bound": 1}
    assert saved["comparable_to_previous"] is False
    assert saved["books"][0]["derive_key"] == saved["derive_key"]
    assert saved["quality"]["targets_passed"] is False
    assert saved["quality"]["quality_improved"] is False


def _head(state_seq: int, glossary: str):
    class Head:
        def __init__(self) -> None:
            self.state_seq = state_seq
            self.versions = {
                "glossary": glossary,
                "taxonomy": "core-1",
                "calibrator": "none",
                "profile": "p-0",
                "models": {},
                "model_types": "types",
                "model_type_seq": 0,
                "sheet_roles": "roles",
            }

    return Head()


def _service(tmp_path, heads: dict[str, object]):
    class Eval:
        def eval_set(self):
            return [{"id": name, "job_id": name} for name in heads]

        async def book(self, job_id, _package, *, calibrator=None):
            status = "bound" if job_id == "one" else "ambiguous"
            return [{"status": status, "binding_key": job_id}], []

    class Glossary:
        async def ensure(self):
            return {"active": "g-0001:new"}

        async def document(self, _version):
            return {"concepts": {}}

    class Settings:
        fas_eval_dir = str(tmp_path)

    class Service:
        evaluator = Eval()
        glossary = Glossary()
        calibrators = type("C", (), {"version": "none"})()
        settings = Settings()

        def __init__(self) -> None:
            self.books = SimpleNamespace(read_head=self.read_head)

        async def read_head(self, job_id):
            return heads[job_id], None

    return Service()


def _report():
    return {
        "summary": {
            "accepted": 7,
            "books": 2,
            "brier": None,
            "ece": None,
            "false_binding_rate": 0.0,
            "false_binding_rate_metric": 0.0,
            "nil_precision": 0.785714,
            "nil_recall": 1.0,
            "nil_recall_critical": 1.0,
            "top1": {"interest": 0.5},
            "top1_by_book": {
                "one": {"interest": {"correct": 3, "rate": 1.0, "total": 3}},
                "two": {"interest": {"correct": 0, "rate": 0.0, "total": 3}},
            },
        },
        "targets": {
            "passed": False,
            "checks": {
                "top1_ge_0_9": False,
                "ece_lt_0_05": False,
                "false_le_0_02": True,
                "nil_recall_critical_ge_0_9": True,
            },
        },
    }


def _patch_writer(monkeypatch, writer):
    parent = {
        "derive_key": "8b310e3be2d3a418",
        "fas_derive_version": "parent-fp",
        "glossary": "g-0001:old",
        "command": "uv run fas eval mapping",
        "catalog_version": "e5e47aa50edf3a3e",
        "calibrator": "none",
        "models": "off",
        "taxonomy": "core-1",
        "derive_inputs": {"glossary_version": "g-0001:old"},
    }
    monkeypatch.setattr(writer, "parent_revision", lambda explicit=None: explicit or "a972287e5d9a256033b2ee0e8dbf2e323238f435")
    monkeypatch.setattr(writer, "baseline_at", lambda _commit: parent)
    monkeypatch.setattr(writer, "member_hashes_at", lambda _commit: {"domain/mapping.py": "old"})
    monkeypatch.setattr(writer, "head_revision", lambda: "run-sha")
    monkeypatch.setattr(writer, "package_of", lambda _document: None)
    monkeypatch.setattr(writer, "tree_state", lambda: "clean")


async def test_baseline_keeps_a_book_when_state_seq_differs(tmp_path, monkeypatch):
    from finance_analysis.application import mapping_baseline as writer

    _patch_writer(monkeypatch, writer)
    service = _service(
        tmp_path,
        {"one": _head(0, "g-0001:new"), "two": _head(4, "g-0001:new")},
    )
    path = await writer.record_mapping_baseline(service, _report(), None)
    saved = json.loads(path.read_text(encoding="utf-8"))
    by_id = {book["id"]: book for book in saved["books"]}
    assert by_id["one"]["derive_inputs"]["state_seq"] == 0
    assert by_id["two"]["derive_inputs"]["state_seq"] == 4
    assert by_id["one"]["derive_key"] != by_id["two"]["derive_key"]
    assert "state_seq" not in saved
    assert saved["glossary"] == "g-0001:new"
    assert saved["catalog_version"] == load_financial_catalog().version


async def test_eval_mapping_does_not_write_without_the_flag(tmp_path, monkeypatch):
    from finance_analysis.application import mapping_baseline as writer

    _patch_writer(monkeypatch, writer)
    service = _service(tmp_path, {"one": _head(0, "g-0001:new")})
    path = await writer.finish_mapping_eval(service, _report(), None, write_baseline=False)
    assert path is None
    assert not (tmp_path / "mapping" / "baseline.json").exists()


async def test_dirty_tree_is_named_in_the_baseline(tmp_path, monkeypatch):
    from finance_analysis.application import mapping_baseline as writer

    _patch_writer(monkeypatch, writer)
    monkeypatch.setattr(writer, "tree_state", lambda: "working_copy")
    service = _service(tmp_path, {"one": _head(0, "g-0001:new")})
    path = await writer.finish_mapping_eval(service, _report(), None, write_baseline=True)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["evaluated_tree"] == "working_copy"


async def test_baseline_write_error_is_not_a_mapping_error(tmp_path, monkeypatch):
    from finance_analysis.application import mapping_baseline as writer

    _patch_writer(monkeypatch, writer)

    def missing(_commit):
        raise FileNotFoundError("no baseline")

    monkeypatch.setattr(writer, "baseline_at", missing)
    service = _service(tmp_path, {"one": _head(0, "g-0001:new")})
    with pytest.raises(writer.BaselineWriteError, match="no baseline"):
        await writer.finish_mapping_eval(service, _report(), None, write_baseline=True)


def test_quality_names_the_failed_gates_and_does_not_claim_a_gain():
    from finance_analysis.application.mapping_baseline import (
        AMBIGUITY_SHARE_MAX,
        FALSE_BINDING_MAX,
        quality_of,
    )

    books = [
        {"id": "one", "counts": {"ambiguous": 1, "bound": 90, "unknown": 9}},
        {"id": "two", "counts": {"ambiguous": 20, "bound": 10, "unknown": 70}},
    ]
    quality = quality_of(_report(), books)
    assert FALSE_BINDING_MAX == 0.02
    assert AMBIGUITY_SHARE_MAX == 0.05
    assert quality["targets_passed"] is False
    assert quality["quality_improved"] is False
    assert quality["accepted"] == 7
    assert quality["nil_precision"] == 0.785714
    names = {item["check"] for item in quality["failed"]}
    assert "top1_ge_0_9" in names
    assert "ece_lt_0_05" in names
    assert "ambiguity_share" in names
    top1 = next(item for item in quality["failed"] if item["check"] == "top1_ge_0_9")
    assert "two interest 0/3" in top1["reason"]
    assert quality["thresholds"]["false_binding_rate_metric_max"] == 0.02

