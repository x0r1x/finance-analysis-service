"""Публичный фасад application.service: только имена, которые импортирует src."""

import inspect
from dataclasses import fields
from pathlib import Path

from finance_analysis.application import service
from finance_analysis.application.service.context import ServiceContext

PUBLIC = (
    "Accepted",
    "FasService",
    "Freshness",
)

PUBLIC_METHODS = (
    "spawn",
    "ensure_semantic_model",
    "publish_semantic_model_head",
    "publish_semantic_model",
    "recover_semantic_model",
    "materialize_derived",
    "derive_for_build",
    "settle",
    "load_consistent",
    "perform_load",
    "ensure",
    "ensure_for_read",
    "book_view",
    "describe",
    "submit_decisions",
    "resolve_periods",
    "refresh_owner_lease",
    "hold_owner",
    "owner_lease",
    "sweep_orphans",
    "list_builds",
    "get_build",
    "gc",
    "list_decisions",
    "semantics_view",
    "cash_balance_profile_view",
    "mapping_view",
    "resolve_model_type",
    "questions_view",
    "coverage_view",
    "begin_glossary_transition",
    "perform_glossary_transition",
    "begin_proposal_decision",
    "perform_proposal_decision",
    "reject_glossary_busy",
    "begin_analysis_full",
    "perform_analysis_full",
    "begin_analysis_stage",
    "perform_analysis_audit",
    "perform_analysis_ratios",
    "perform_analysis_impact",
    "infer_mapping",
    "perform_mapping_infer",
    "catch_glossary",
    "remap_glossary",
    "begin_remap",
    "perform_glossary_remap",
    "glossary_stats",
    "resolve_concept",
    "financial_model_indicator",
    "metric_trace_view",
    "capabilities",
    "model_states",
    "ready",
)

PUBLIC_PROPERTIES = (
    "settings",
    "store",
    "trace_pointer",
    "trace_retainer",
    "parquet",
    "builder",
    "query",
    "support",
    "catalog",
    "model_types",
    "financial_catalog",
    "sheet_roles_version",
    "guard",
    "glossary",
    "fold_runs",
    "draining",
    "ops",
    "jobs",
    "glossary_seen",
    "books",
    "queries",
    "analyses",
    "compare",
    "models",
    "examples",
    "calibrators",
    "pipeline",
    "learning",
    "identities",
    "evaluator",
    "stages",
)


def test_public_all_matches_the_facade():
    assert service.__all__ == PUBLIC
    for name in PUBLIC:
        assert name in service.__dict__, name
    assert "__getattr__" not in service.__dict__
    assert "__getattr__" not in service.FasService.__dict__


def test_src_imports_service_through_the_facade():
    root = Path(__file__).resolve().parents[2] / "src"
    for path in root.rglob("*.py"):
        if "application/service/" in path.as_posix():
            continue
        text = path.read_text(encoding="utf-8")
        assert "finance_analysis.application.service." not in text, path.as_posix()


def test_public_methods_stay_on_the_facade():
    found = tuple(
        name
        for name, value in service.FasService.__dict__.items()
        if inspect.isfunction(value) and not name.startswith("_")
    )
    assert found == PUBLIC_METHODS


def test_public_methods_and_properties_match_the_contract():
    methods = []
    properties = []
    undeclared = []
    for name, value in service.FasService.__dict__.items():
        if name.startswith("_"):
            continue
        if isinstance(value, property):
            properties.append(name)
        elif inspect.isfunction(value):
            methods.append(name)
        else:
            undeclared.append(name)
    assert undeclared == []
    assert tuple(methods) == PUBLIC_METHODS
    assert tuple(properties) == PUBLIC_PROPERTIES
    assert set(methods) == set(PUBLIC_METHODS)
    assert set(properties) == set(PUBLIC_PROPERTIES)


def test_service_context_fields_are_typed():
    declared = fields(ServiceContext)
    assert declared
    for item in declared:
        annotation = item.type
        assert isinstance(annotation, str) and annotation.strip(), item.name
        assert annotation != "object", item.name
        assert "object" not in {part.strip() for part in annotation.replace("|", " ").split()}, item.name
