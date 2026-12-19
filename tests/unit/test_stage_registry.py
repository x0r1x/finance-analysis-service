"""Реестр шагов Taskiq: полнота, корутины и отсутствие getattr в диспетчере."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import pytest

from finance_analysis.application import stage_registry
from finance_analysis.application.service import FasService
from finance_analysis.application.stage_registry import (
    STAGE_CALLS,
    StageRegistryError,
    bind_stages,
)

_ROOT = Path(__file__).resolve().parents[2]
_TASKS = _ROOT / "src/finance_analysis/adapters/queue/execution/runner.py"
_REGISTRY = _ROOT / "src/finance_analysis/application/stage_registry.py"
_METHODS = (
    "perform_glossary_transition",
    "perform_proposal_decision",
    "perform_glossary_remap",
    "perform_mapping_infer",
    "perform_analysis_full",
    "perform_analysis_audit",
    "perform_analysis_ratios",
    "perform_analysis_impact",
)


def _host() -> SimpleNamespace:
    async def perform_glossary_transition(
        version, status, if_match, force, reason, op_id
    ):
        return {}

    async def perform_proposal_decision(decisions, op_id):
        return {}

    async def perform_glossary_remap(cursor=None, *, op_id=None):
        return {}

    async def perform_mapping_infer(job_id, op_id=None):
        return {}

    async def perform_analysis_full(
        job_id,
        analysis_id,
        metrics,
        body,
        build_key,
        state_seq,
        derive_key,
        analysis_semantic_model,
        op_id,
    ):
        return {}

    async def perform_analysis_audit(
        job_id,
        analysis_id,
        body,
        build_key,
        state_seq,
        derive_key,
        analysis_semantic_model,
        op_id,
    ):
        return {}

    async def perform_analysis_ratios(
        job_id,
        analysis_id,
        body,
        metrics,
        build_key,
        state_seq,
        derive_key,
        analysis_semantic_model,
        op_id,
    ):
        return {}

    async def perform_analysis_impact(
        job_id,
        analysis_id,
        body,
        build_key,
        state_seq,
        derive_key,
        analysis_semantic_model,
        op_id,
    ):
        return {}

    return SimpleNamespace(
        perform_glossary_transition=perform_glossary_transition,
        perform_proposal_decision=perform_proposal_decision,
        perform_glossary_remap=perform_glossary_remap,
        perform_mapping_infer=perform_mapping_infer,
        perform_analysis_full=perform_analysis_full,
        perform_analysis_audit=perform_analysis_audit,
        perform_analysis_ratios=perform_analysis_ratios,
        perform_analysis_impact=perform_analysis_impact,
    )


def _real_host() -> SimpleNamespace:
    host = SimpleNamespace()
    for name in _METHODS:
        setattr(host, name, getattr(FasService, name).__get__(host, FasService))
    return host


def test_bind_stages_returns_the_eight_coroutines() -> None:
    host = _host()
    bound = bind_stages(host)
    assert isinstance(bound, MappingProxyType)
    assert set(bound) == set(STAGE_CALLS)
    assert bound["glossary.transition"] is host.perform_glossary_transition
    assert bound["glossary.decide"] is host.perform_proposal_decision
    assert bound["glossary.remap"] is host.perform_glossary_remap
    assert bound["mapping.infer"] is host.perform_mapping_infer
    assert bound["analysis.full"] is host.perform_analysis_full
    assert bound["analysis.audit"] is host.perform_analysis_audit
    assert bound["analysis.ratios"] is host.perform_analysis_ratios
    assert bound["analysis.impact"] is host.perform_analysis_impact
    with pytest.raises(TypeError):
        bound["analysis.full"] = host.perform_analysis_audit


def test_missing_method_raises() -> None:
    host = _host()
    del host.perform_mapping_infer
    with pytest.raises(StageRegistryError):
        bind_stages(host)


def test_extra_stage_name_raises(monkeypatch) -> None:
    monkeypatch.setattr(
        stage_registry,
        "STAGE_CALLS",
        MappingProxyType({**stage_registry.STAGE_CALLS, "extra.step": ("op_id",)}),
    )
    with pytest.raises(StageRegistryError):
        bind_stages(_host())


def test_stage_calls_rejects_assignment() -> None:
    with pytest.raises(TypeError):
        STAGE_CALLS["extra.step"] = ("op_id",)


def test_method_without_op_id_raises() -> None:
    host = _host()

    async def perform_mapping_infer(job_id):
        return {}

    host.perform_mapping_infer = perform_mapping_infer
    with pytest.raises(StageRegistryError):
        bind_stages(host)


def test_synchronous_method_raises() -> None:
    host = _host()

    def perform_mapping_infer(job_id, op_id=None):
        return {}

    host.perform_mapping_infer = perform_mapping_infer
    with pytest.raises(StageRegistryError):
        bind_stages(host)


def test_live_remap_accepts_op_id_alone() -> None:
    host = _real_host()
    inspect.signature(host.perform_glossary_remap).bind(op_id=None)
    bound = bind_stages(host)
    paired = {
        "glossary.transition": host.perform_glossary_transition,
        "glossary.decide": host.perform_proposal_decision,
        "glossary.remap": host.perform_glossary_remap,
        "mapping.infer": host.perform_mapping_infer,
        "analysis.full": host.perform_analysis_full,
        "analysis.audit": host.perform_analysis_audit,
        "analysis.ratios": host.perform_analysis_ratios,
        "analysis.impact": host.perform_analysis_impact,
    }
    for name, handler in paired.items():
        assert bound[name] is handler
        assert inspect.iscoroutinefunction(handler)
        inspect.signature(handler).bind(**{arg: None for arg in STAGE_CALLS[name]})


def _functions(path: Path, names: set[str]) -> list[ast.AST]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in tree.body:
        if (
            isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef)
            and node.name in names
        ):
            found.append(node)
    return found


def _calls_getattr(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if (
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Name)
            and child.func.id == "getattr"
        ):
            return True
    return False


def test_dispatcher_does_not_call_getattr() -> None:
    functions = _functions(_TASKS, {"_stage", "_service_stage"})
    assert {node.name for node in functions} == {"_stage", "_service_stage"}
    assert not any(_calls_getattr(node) for node in functions)
    assert "_SERVICE_STAGES" not in _TASKS.read_text(encoding="utf-8")
    assert "getattr" not in _REGISTRY.read_text(encoding="utf-8")
