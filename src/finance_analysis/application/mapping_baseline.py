"""Манифест `eval/mapping/baseline.json` из одного прогона `fas eval mapping`.

`commit` — checkout, на котором выполнен прогон. Коммит, который только
добавляет файл, head сдвигает, и в манифесте остаётся прежний SHA.
`parent` — база на `origin/main` как она записана, без пересчёта ключа
текущим глоссарием. Сравнимость честная: все пины, кроме самого SHA прогона.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections import Counter
from pathlib import Path

from finance_analysis.application.financial_catalog import load_financial_catalog
from finance_analysis.domain.book import derive_key_for
from finance_analysis.domain.derive_fingerprint import (
    CONFIG_SOURCES,
    PACKAGE_SOURCES,
    _files,
    configs_root,
    derive_fingerprint,
    package_root,
)
from finance_analysis.domain.glossary_release import package_of

SCHEMA = "mapping-baseline-1"
COMMAND = "uv run fas eval mapping"
_PACKAGE_PREFIX = "src/finance_analysis/"
_PINS = (
    "glossary",
    "fas_derive_version",
    "command",
    "catalog_version",
    "calibrator",
    "models",
    "taxonomy",
)


def _git(args: list[str]) -> bytes:
    return subprocess.check_output(["git", *args], cwd=configs_root())


def parent_revision() -> str:
    return _git(["rev-parse", "origin/main"]).decode().strip()


def head_revision() -> str:
    return _git(["rev-parse", "HEAD"]).decode().strip()


def baseline_at(commit: str) -> dict:
    return json.loads(_git(["show", f"{commit}:eval/mapping/baseline.json"]))


def _blobs(commit: str, path: str, strip: str) -> list[tuple[str, bytes]]:
    kind = _git(["cat-file", "-t", f"{commit}:{path}"]).decode().strip()
    if kind == "blob":
        paths = [path]
    elif kind == "tree":
        listing = _git(["ls-tree", "-r", "--name-only", commit, path]).decode()
        paths = [line for line in listing.splitlines() if line and "__pycache__" not in line.split("/")]
    else:
        raise FileNotFoundError(path)
    found = []
    for item in paths:
        body = _git(["show", f"{commit}:{item}"]).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        key = item[len(strip) :] if strip and item.startswith(strip) else item
        found.append((key, body))
    return found


def member_hashes_at(commit: str) -> dict[str, str]:
    """sha256 членов отпечатка в дереве `commit`. Ключи те же, что у рабочей копии."""

    found: list[tuple[str, bytes]] = []
    for item in PACKAGE_SOURCES:
        found.extend(_blobs(commit, f"{_PACKAGE_PREFIX}{item}", _PACKAGE_PREFIX))
    for item in CONFIG_SOURCES:
        found.extend(_blobs(commit, item, ""))
    found.sort()
    return {path: hashlib.sha256(body).hexdigest() for path, body in found}


def current_members() -> dict[str, str]:
    pairs = _files(package_root(), configs_root())
    return {path: hashlib.sha256(body).hexdigest() for path, body in pairs}


def _changed(parent: dict[str, str], current: dict[str, str]) -> list[str]:
    paths = sorted(set(parent) | set(current))
    return [path for path in paths if parent.get(path) != current.get(path)]


def derive_inputs_of(head) -> dict:
    versions = head.versions
    models = versions.get("models") or {}
    return {
        "state_seq": head.state_seq,
        "glossary_version": versions["glossary"],
        "taxonomy_version": versions.get("taxonomy", "core-1"),
        "calibrator_version": versions.get("calibrator", "none"),
        "embed_model": models.get("embed", ""),
        "rerank_model": models.get("rerank", ""),
        "clm_model": models.get("clm", ""),
        "profile_version": versions.get("profile", "p-0"),
        "model_types_version": versions.get("model_types", "none"),
        "model_type_seq": versions.get("model_type_seq", 0),
        "sheet_roles_version": versions.get("sheet_roles", "none"),
    }


def _metrics(report: dict) -> dict:
    summary = report["summary"]
    return {
        "accepted": summary["accepted"],
        "books": summary["books"],
        "brier": summary["brier"],
        "ece": summary["ece"],
        "false_binding_rate": summary["false_binding_rate"],
        "false_binding_rate_metric": summary["false_binding_rate_metric"],
        "nil_precision": summary["nil_precision"],
        "nil_recall": summary["nil_recall"],
        "nil_recall_critical": summary["nil_recall_critical"],
        "targets_passed": report["targets"]["passed"],
        "top1": summary["top1"],
        "top1_by_book": summary["top1_by_book"],
    }


def _same_pins(document: dict, parent: dict) -> bool:
    if any(document[key] != parent.get(key) for key in _PINS):
        return False
    return document["derive_inputs"] == parent.get("derive_inputs")


def assemble_mapping_baseline(
    *,
    commit: str,
    parent_commit: str,
    parent: dict,
    parent_members: dict[str, str],
    books: list[dict],
    derive_inputs: dict,
    derive_key: str,
    fas_derive_version: str,
    glossary: str,
    catalog_version: str,
    calibrator: str,
    models: str,
    command: str,
    metrics: dict,
    current_members_map: dict[str, str] | None = None,
) -> dict:
    current = current_members() if current_members_map is None else current_members_map
    document = {
        "books": books,
        "calibrator": calibrator,
        "catalog_version": catalog_version,
        "changed_members": _changed(parent_members, current),
        "command": command,
        "commit": commit,
        "derive_inputs": derive_inputs,
        "derive_key": derive_key,
        "fas_derive_version": fas_derive_version,
        "glossary": glossary,
        "metrics": metrics,
        "models": models,
        "parent": {
            "commit": parent_commit,
            "derive_key": parent["derive_key"],
            "fas_derive_version": parent["fas_derive_version"],
            "members": parent_members,
        },
        "schema": SCHEMA,
        "taxonomy": derive_inputs["taxonomy_version"],
    }
    document["comparable_to_previous"] = _same_pins(document, parent)
    return document


def write_mapping_baseline(path: Path, document: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    path.write_text(text, encoding="utf-8")


async def record_mapping_baseline(service, report: dict, calibrator) -> Path:
    """Пишет базу по книгам этого прогона. Ключ родителя берётся из `origin/main`."""

    state = await service.glossary.ensure()
    package = package_of(await service.glossary.document(state["active"]))
    books = []
    inputs = None
    key = None
    for item in service.evaluator.eval_set():
        bindings, _rows = await service.evaluator.book(item["job_id"], package, calibrator=calibrator)
        head, _token = await service._read_head(item["job_id"])
        if head is None:
            raise RuntimeError(f"нет головы книги {item['id']}")
        current = derive_inputs_of(head)
        current_key = derive_key_for(**current)
        if inputs is None:
            inputs, key = current, current_key
        elif inputs != current or key != current_key:
            raise RuntimeError("книги eval разошлись по derive_key")
        counts = Counter((row.get("status") or "unknown") for row in bindings)
        books.append(
            {
                "counts": dict(sorted(counts.items())),
                "derive_key": current_key,
                "id": str(item["id"]),
                "job_id": item["job_id"],
            }
        )
    if inputs is None or key is None:
        raise RuntimeError("в прогоне нет книг")
    parent_commit = parent_revision()
    parent = baseline_at(parent_commit)
    document = assemble_mapping_baseline(
        commit=head_revision(),
        parent_commit=parent_commit,
        parent=parent,
        parent_members=member_hashes_at(parent_commit),
        books=books,
        derive_inputs=inputs,
        derive_key=key,
        fas_derive_version=derive_fingerprint(),
        glossary=inputs["glossary_version"],
        catalog_version=load_financial_catalog().version,
        calibrator=service.calibrators.version,
        models="off" if not any(inputs[name] for name in ("embed_model", "rerank_model", "clm_model")) else "on",
        command=COMMAND,
        metrics=_metrics(report),
    )
    path = Path(service.settings.fas_eval_dir) / "mapping" / "baseline.json"
    write_mapping_baseline(path, document)
    return path
