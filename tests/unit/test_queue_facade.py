"""Публичный фасад adapters.queue: внешний код не импортирует подмодули."""

from __future__ import annotations

import ast
from pathlib import Path

from finance_analysis.adapters import queue

_ROOT = Path(__file__).resolve().parents[2]
_QUEUE = "finance_analysis.adapters.queue"
_PUBLIC = (
    "BATCH",
    "CLUSTER_TASK",
    "COMPACT_TASK",
    "CONSUMER_GROUP",
    "DLQ",
    "GC_TASK",
    "GLOSSARY",
    "INTERACTIVE",
    "MAINTENANCE",
    "MINE_TASK",
    "RECALIBRATE_TASK",
    "RECONCILE_TASK",
    "RUN_TASK",
    "SWEEP_TRACES_TASK",
    "FasStreamBroker",
    "ServiceFactory",
    "TaskiqJobs",
    "WorkerRuntime",
    "_active",
    "_awaiting_delivery",
    "_beat",
    "_interactive_leases",
    "_resumable",
    "_run_locked",
    "_service_stage",
    "_stage",
    "admit",
    "arm_parent_death",
    "complete",
    "configure",
    "current_worker_service",
    "delivery",
    "embedded",
    "embedded_workers_ready",
    "fair_keys",
    "fairness",
    "full_jitter",
    "holder_op_ids",
    "holders_in_stream",
    "jobs",
    "learning",
    "operations",
    "push_waiting",
    "reconcile_operations",
    "register_tasks",
    "release_claim",
    "release_if_holder_gone",
    "requeue_dlq",
    "run_operation",
    "runner",
    "runtime",
    "scheduler",
    "serve",
    "settle_open",
    "shutdown_cached",
    "start_for_serve",
    "stop_for_serve",
    "sweep_traces",
    "worker",
)


def _submodule_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(_QUEUE + "."):
                    hits.append(f"{path}:{node.lineno} import {alias.name}")
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.startswith(_QUEUE + "."):
                hits.append(f"{path}:{node.lineno} from {node.module}")
            if node.module == _QUEUE:
                for alias in node.names:
                    if alias.name == "*":
                        hits.append(f"{path}:{node.lineno} from {_QUEUE} import *")
    return hits


def _external_py_files() -> list[Path]:
    files: list[Path] = []
    for base in (_ROOT / "src", _ROOT / "tests"):
        for path in base.rglob("*.py"):
            rel = path.relative_to(_ROOT).as_posix()
            if rel.startswith("src/finance_analysis/adapters/queue/"):
                continue
            files.append(path)
    return files


def test_public_all_matches_the_facade():
    assert tuple(queue.__all__) == _PUBLIC
    for name in _PUBLIC:
        assert hasattr(queue, name), name


def test_src_and_tests_import_queue_through_the_facade():
    hits: list[str] = []
    for path in _external_py_files():
        hits.extend(_submodule_imports(path))
        text = path.read_text(encoding="utf-8")
        if path.suffix != ".py":
            continue
        rel = path.relative_to(_ROOT).as_posix()
        if rel.startswith("src/") and f"{_QUEUE}." in text:
            hits.append(f"{rel}: строка с путём подмодуля")
    assert hits == []


def test_queue_stub_exists():
    stub = _ROOT / "src" / "finance_analysis" / "adapters" / "queue" / "__init__.pyi"
    assert stub.is_file()
