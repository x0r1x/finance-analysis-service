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
FALSE_BINDING_MAX = 0.02
AMBIGUITY_SHARE_MAX = 0.05


class BaselineWriteError(RuntimeError):
    """Запись базы не сложилась. Прогон mapping при этом уже посчитан."""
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


def parent_revision(explicit: str | None = None) -> str:
    """Явный коммит или merge-base с origin/main. Не голова origin/main сама по себе."""

    if explicit:
        return _git(["rev-parse", "--verify", explicit]).decode().strip()
    return _git(["merge-base", "HEAD", "origin/main"]).decode().strip()


def tree_state() -> str:
    """Чистое дерево отслеживаемых файлов. Неотслеживаемые eval/local сюда не входят."""

    output = _git(["status", "--porcelain", "--untracked-files=no"]).decode()
    return "working_copy" if output.strip() else "clean"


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
    if any(document.get(key) != parent.get(key) for key in _PINS):
        return False
    if "derive_inputs" not in document:
        return True
    return document["derive_inputs"] == parent.get("derive_inputs")


def quality_of(report: dict, books: list[dict]) -> dict:
    """Какие пороги не пройдены. targets_passed false не называется ростом качества."""

    summary = report.get("summary") or {}
    targets = report.get("targets") or {}
    checks = targets.get("checks") or {}
    failed: list[dict] = []
    if checks.get("top1_ge_0_9") is False:
        weak = []
        for book, concepts in (summary.get("top1_by_book") or {}).items():
            for concept, item in concepts.items():
                if item.get("total") and (item.get("rate") or 0) < 0.9:
                    weak.append(f"{book} {concept} {item.get('correct')}/{item.get('total')}")
        failed.append({"check": "top1_ge_0_9", "reason": "; ".join(weak) or "top-1 ниже 0.9"})
    if checks.get("ece_lt_0_05") is False:
        ece = summary.get("ece")
        failed.append({"check": "ece_lt_0_05", "reason": "ece не измерен" if ece is None else f"ece {ece}"})
    if checks.get("false_le_0_02") is False:
        failed.append(
            {
                "check": "false_le_0_02",
                "reason": f"false_binding_rate_metric {summary.get('false_binding_rate_metric')}",
            }
        )
    if checks.get("nil_recall_critical_ge_0_9") is False:
        failed.append(
            {
                "check": "nil_recall_critical_ge_0_9",
                "reason": f"nil_recall_critical {summary.get('nil_recall_critical')}",
            }
        )
    ambiguity = []
    for book in books:
        counts = book.get("counts") or {}
        total = sum(counts.values())
        share = None if not total else counts.get("ambiguous", 0) / total
        within = share is not None and share <= AMBIGUITY_SHARE_MAX
        ambiguity.append({"id": book.get("id"), "ambiguous_share": share, "within_threshold": within})
        if share is not None and not within:
            failed.append({"check": "ambiguity_share", "reason": f"{book.get('id')} {share}"})
    passed = bool(targets.get("passed"))
    return {
        "accepted": summary.get("accepted"),
        "ambiguity": ambiguity,
        "ci_is_not_quality": not passed,
        "failed": failed,
        "false_binding_rate": summary.get("false_binding_rate"),
        "nil_precision": summary.get("nil_precision"),
        "nil_recall": summary.get("nil_recall"),
        "quality_improved": False if not passed else None,
        "targets_passed": passed,
        "thresholds": {
            "ambiguity_share_max": AMBIGUITY_SHARE_MAX,
            "false_binding_rate_metric_max": FALSE_BINDING_MAX,
        },
    }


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


async def record_mapping_baseline(service, report: dict, calibrator, parent: str | None = None) -> Path:
    """Пишет базу. У каждой книги свой derive_key. Общий ключ — только если он один."""

    try:
        return await _record_mapping_baseline(service, report, calibrator, parent)
    except BaselineWriteError:
        raise
    except Exception as exc:
        raise BaselineWriteError(str(exc)) from exc


async def _record_mapping_baseline(service, report: dict, calibrator, parent: str | None) -> Path:
    state = await service.glossary.ensure()
    package = package_of(await service.glossary.document(state["active"]))
    books = []
    for item in service.evaluator.eval_set():
        bindings, _rows = await service.evaluator.book(item["job_id"], package, calibrator=calibrator)
        head, _token = await service.books.read_head(item["job_id"])
        if head is None:
            raise RuntimeError(f"нет головы книги {item['id']}")
        current = derive_inputs_of(head)
        counts = Counter((row.get("status") or "unknown") for row in bindings)
        books.append(
            {
                "counts": dict(sorted(counts.items())),
                "derive_inputs": current,
                "derive_key": derive_key_for(**current),
                "id": str(item["id"]),
                "job_id": item["job_id"],
            }
        )
    if not books:
        raise RuntimeError("в прогоне нет книг")
    inputs = books[0]["derive_inputs"]
    key = books[0]["derive_key"]
    parent_commit = parent_revision(parent) if parent else parent_revision()
    parent_doc = baseline_at(parent_commit)
    document = assemble_mapping_baseline(
        commit=head_revision(),
        parent_commit=parent_commit,
        parent=parent_doc,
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
    if len({book["derive_key"] for book in books}) != 1:
        document.pop("derive_key", None)
    if len({json.dumps(book["derive_inputs"], sort_keys=True) for book in books}) != 1:
        document.pop("derive_inputs", None)
        document["comparable_to_previous"] = _same_pins(document, parent_doc)
    document["evaluated_tree"] = tree_state()
    document["quality"] = quality_of(report, books)
    report["quality"] = document["quality"]
    path = Path(service.settings.fas_eval_dir) / "mapping" / "baseline.json"
    write_mapping_baseline(path, document)
    return path


async def finish_mapping_eval(service, report: dict, calibrator, *, write_baseline: bool, parent: str | None = None):
    """Без флага файл не пишется. Ошибка записи остаётся BaselineWriteError."""

    if not write_baseline:
        report["quality"] = quality_of(report, [])
        return None
    return await record_mapping_baseline(service, report, calibrator, parent)
