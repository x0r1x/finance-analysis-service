"""Сборка FasService: каталоги, книги, анализы и обучение."""

from __future__ import annotations

import anyio

from finance_analysis.application.analyses import Analyses
from finance_analysis.application.book_reader import BookReader
from finance_analysis.application.calibrators import CalibratorStore
from finance_analysis.application.catalog import load_catalog, load_identities
from finance_analysis.application.compare import Comparisons
from finance_analysis.application.evaluation import Evaluator
from finance_analysis.application.examples import ExampleStore
from finance_analysis.application.financial_catalog import load_financial_catalog
from finance_analysis.application.glossary import GlossaryStore
from finance_analysis.application.learning import Learning
from finance_analysis.application.mapping_pipeline import MappingPipeline
from finance_analysis.application.model_types import load_model_types
from finance_analysis.application.operations import Operations
from finance_analysis.application.ports import Models, OperationPort
from finance_analysis.application.queries import Queries
from finance_analysis.application.rule_engine import load_rules
from finance_analysis.application.semantic_guard import SemanticWriteGuard
from finance_analysis.application.service.context import ServiceContext
from finance_analysis.application.sheet_roles import sheet_roles_version
from finance_analysis.application.stage_registry import bind_stages
from finance_analysis.settings import Settings


def build_service(
    service,
    settings: Settings,
    store,
    parquet,
    builder,
    query,
    support,
    *,
    models: Models | None = None,
    vector_index=None,
    cluster=None,
    trace_pointer=None,
    trace_retainer=None,
    cpu=None,
    operations: OperationPort | None = None,
) -> None:
    catalog = load_catalog()
    model_types = load_model_types(concepts=catalog.ids)
    financial_catalog = load_financial_catalog(
        concepts=catalog.ids,
        model_types=model_types,
    )
    guard = SemanticWriteGuard(
        store,
        catalog=catalog.ids,
        model_types=model_types.ids,
        max_labels=settings.model_type_max_labels,
        service_subjects=settings.service_subjects,
    )
    glossary = GlossaryStore(
        store,
        support,
        lock_ttl_ms=settings.lock_ttl_ms,
        model_type_max_labels=settings.model_type_max_labels,
    )
    cpu_limiter = (
        cpu if cpu is not None else anyio.CapacityLimiter(settings.cpu_threads)
    )
    ops = operations if operations is not None else Operations(settings, store, support)
    books = BookReader(
        store,
        parquet,
        glossary,
        catalog,
        ensure=service.ensure,
        settings=settings,
    )
    queries = Queries(books, query)
    analyses = Analyses(  # type: ignore[abstract]  # mixin-ы несут Protocol-базы только для mypy
        books, service, ops
    )
    compare = Comparisons(analyses)
    models_obj = models or Models()
    examples = ExampleStore(
        store,
        parquet,
        vector_index,
        model=settings.embed_model if models_obj.embed else "",
        refresh_sec=settings.examples_refresh_sec,
    )
    calibrators = CalibratorStore(store)
    pipeline = MappingPipeline(models_obj, examples, settings=settings)
    learning = Learning(
        store,
        parquet,
        glossary,
        examples,
        models_obj,
        cluster,
        settings,
        cpu=cpu_limiter,
    )
    evaluator = Evaluator(service)
    service.ctx = ServiceContext(
        settings=settings,
        store=store,
        parquet=parquet,
        builder=builder,
        query=query,
        support=support,
        catalog=catalog,
        model_types=model_types,
        financial_catalog=financial_catalog,
        sheet_roles_version=sheet_roles_version(),
        guard=guard,
        glossary=glossary,
        _cpu=cpu_limiter,
        ops=ops,
        books=books,
        queries=queries,
        analyses=analyses,
        compare=compare,
        models=models_obj,
        examples=examples,
        calibrators=calibrators,
        pipeline=pipeline,
        learning=learning,
        identities=load_identities(),
        evaluator=evaluator,
        stages=bind_stages(service),
        trace_pointer=trace_pointer,
        trace_retainer=trace_retainer,
        fold_runs=0,
        _fold_locks={},
        _rules_versions={code: rule.version for code, rule in load_rules().items()},
        _tasks=set(),
        draining=False,
        _owner_held=False,
        jobs=None,
        glossary_seen="",
    )
    # Публикация указателя — только при публикации актуального набора (глоссарий).
    service.glossary.on_publish = service.publish_semantic_model
    service.glossary.gate = service.evaluator.shadow
    service.glossary.canary_share = settings.glossary_canary_share
    service.learning.calibrators = service.calibrators
    service.learning.recal_gate = service._calibrator_ok
    service.learning.on_release = service.begin_remap
