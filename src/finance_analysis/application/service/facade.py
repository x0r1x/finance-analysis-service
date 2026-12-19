from __future__ import annotations

import asyncio
from dataclasses import MISSING, fields
from datetime import datetime

import anyio

from finance_analysis.application.acceptance import (
    Accepted,
    Freshness,
)
from finance_analysis.application.analyses import (
    Analyses,
)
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
from finance_analysis.application.operations import (
    Operations,
)
from finance_analysis.application.ports import Models, OperationPort
from finance_analysis.application.queries import Queries
from finance_analysis.application.rule_engine import load_rules
from finance_analysis.application.semantic_guard import SemanticWriteGuard
from finance_analysis.application.service import context as service_context
from finance_analysis.application.service.analysis_flow import (
    mapping as analysis_mapping,
)
from finance_analysis.application.service.analysis_flow import runner as analysis_runner
from finance_analysis.application.service.book_views import health as health_views
from finance_analysis.application.service.book_views import traces as trace_views
from finance_analysis.application.service.book_views import views as book_views
from finance_analysis.application.service.context import BookView, ServiceContext
from finance_analysis.application.service.decisions import apply as decision_apply
from finance_analysis.application.service.decisions import periods as decision_periods
from finance_analysis.application.service.decisions import workflow
from finance_analysis.application.service.glossary_flow import remap, transitions
from finance_analysis.application.service.glossary_flow import (
    stats as glossary_stats_flow,
)
from finance_analysis.application.service.loads import (
    derivation,
    ingestion,
    lifecycle,
    semantic_model,
)
from finance_analysis.application.sheet_roles import (
    sheet_roles_version,
)
from finance_analysis.application.stage_registry import bind_stages
from finance_analysis.domain.book import (
    Actor,
    Head,
    Summary,
    Versions,
    WorkbookSnapshot,
)
from finance_analysis.domain.identities import CashProfileQuery
from finance_analysis.settings import Settings


def _blank_context() -> ServiceContext:
    ctx = ServiceContext.__new__(ServiceContext)
    for item in fields(ServiceContext):
        if item.default is not MISSING:
            object.__setattr__(ctx, item.name, item.default)
        elif item.default_factory is not MISSING:
            object.__setattr__(ctx, item.name, item.default_factory())
    return ctx


def _service_state(service: FasService) -> ServiceContext:
    ctx = service.__dict__.get("ctx")
    if ctx is None:
        ctx = _blank_context()
        service.__dict__["ctx"] = ctx
    return ctx


class FasService:
    def __init__(
        self,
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
        cpu_limiter = cpu if cpu is not None else anyio.CapacityLimiter(settings.cpu_threads)
        ops = operations if operations is not None else Operations(settings, store, support)
        books = BookReader(
            store,
            parquet,
            glossary,
            catalog,
            ensure=self.ensure,
            settings=settings,
        )
        queries = Queries(books, query)
        analyses = Analyses(books, self, ops)
        compare = Comparisons(analyses)
        models_obj = models or Models()
        examples = ExampleStore(
            store, parquet, vector_index, model=settings.embed_model if models_obj.embed else "", refresh_sec=settings.examples_refresh_sec
        )
        calibrators = CalibratorStore(store)
        pipeline = MappingPipeline(models_obj, examples, settings=settings)
        learning = Learning(store, parquet, glossary, examples, models_obj, cluster, settings, cpu=cpu_limiter)
        evaluator = Evaluator(self)
        self.ctx = ServiceContext(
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
            stages=bind_stages(self),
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
        self.glossary.on_publish = self.publish_semantic_model
        self.glossary.gate = self.evaluator.shadow
        self.glossary.canary_share = settings.glossary_canary_share
        self.learning.calibrators = self.calibrators
        self.learning.recal_gate = self._calibrator_ok
        self.learning.on_release = self.begin_remap

    @property
    def settings(self):
        return _service_state(self).settings

    @settings.setter
    def settings(self, value):
        _service_state(self).settings = value
    @property
    def store(self):
        return _service_state(self).store

    @store.setter
    def store(self, value):
        _service_state(self).store = value
    @property
    def trace_pointer(self):
        return _service_state(self).trace_pointer

    @trace_pointer.setter
    def trace_pointer(self, value):
        _service_state(self).trace_pointer = value
    @property
    def trace_retainer(self):
        return _service_state(self).trace_retainer

    @trace_retainer.setter
    def trace_retainer(self, value):
        _service_state(self).trace_retainer = value
    @property
    def parquet(self):
        return _service_state(self).parquet

    @parquet.setter
    def parquet(self, value):
        _service_state(self).parquet = value
    @property
    def builder(self):
        return _service_state(self).builder

    @builder.setter
    def builder(self, value):
        _service_state(self).builder = value
    @property
    def query(self):
        return _service_state(self).query

    @query.setter
    def query(self, value):
        _service_state(self).query = value
    @property
    def support(self):
        return _service_state(self).support

    @support.setter
    def support(self, value):
        _service_state(self).support = value
    @property
    def catalog(self):
        return _service_state(self).catalog

    @catalog.setter
    def catalog(self, value):
        _service_state(self).catalog = value
    @property
    def model_types(self):
        return _service_state(self).model_types

    @model_types.setter
    def model_types(self, value):
        _service_state(self).model_types = value
    @property
    def financial_catalog(self):
        return _service_state(self).financial_catalog

    @financial_catalog.setter
    def financial_catalog(self, value):
        _service_state(self).financial_catalog = value
    @property
    def sheet_roles_version(self):
        return _service_state(self).sheet_roles_version

    @sheet_roles_version.setter
    def sheet_roles_version(self, value):
        _service_state(self).sheet_roles_version = value
    @property
    def guard(self):
        return _service_state(self).guard

    @guard.setter
    def guard(self, value):
        _service_state(self).guard = value
    @property
    def glossary(self):
        return _service_state(self).glossary

    @glossary.setter
    def glossary(self, value):
        _service_state(self).glossary = value
    @property
    def fold_runs(self):
        return _service_state(self).fold_runs

    @fold_runs.setter
    def fold_runs(self, value):
        _service_state(self).fold_runs = value
    @property
    def _fold_locks(self):
        return _service_state(self)._fold_locks

    @_fold_locks.setter
    def _fold_locks(self, value):
        _service_state(self)._fold_locks = value
    @property
    def _rules_versions(self):
        return _service_state(self)._rules_versions

    @_rules_versions.setter
    def _rules_versions(self, value):
        _service_state(self)._rules_versions = value
    @property
    def _tasks(self):
        return _service_state(self)._tasks

    @_tasks.setter
    def _tasks(self, value):
        _service_state(self)._tasks = value
    @property
    def _cpu(self):
        return _service_state(self)._cpu

    @_cpu.setter
    def _cpu(self, value):
        _service_state(self)._cpu = value
    @property
    def draining(self):
        return _service_state(self).draining

    @draining.setter
    def draining(self, value):
        _service_state(self).draining = value
    @property
    def ops(self):
        return _service_state(self).ops

    @ops.setter
    def ops(self, value):
        _service_state(self).ops = value
    @property
    def _owner_held(self):
        return _service_state(self)._owner_held

    @_owner_held.setter
    def _owner_held(self, value):
        _service_state(self)._owner_held = value
    @property
    def jobs(self):
        return _service_state(self).jobs

    @jobs.setter
    def jobs(self, value):
        _service_state(self).jobs = value
    @property
    def glossary_seen(self):
        return _service_state(self).glossary_seen

    @glossary_seen.setter
    def glossary_seen(self, value):
        _service_state(self).glossary_seen = value
    @property
    def books(self):
        return _service_state(self).books

    @books.setter
    def books(self, value):
        _service_state(self).books = value
    @property
    def queries(self):
        return _service_state(self).queries

    @queries.setter
    def queries(self, value):
        _service_state(self).queries = value
    @property
    def analyses(self):
        return _service_state(self).analyses

    @analyses.setter
    def analyses(self, value):
        _service_state(self).analyses = value
    @property
    def compare(self):
        return _service_state(self).compare

    @compare.setter
    def compare(self, value):
        _service_state(self).compare = value
    @property
    def models(self):
        return _service_state(self).models

    @models.setter
    def models(self, value):
        _service_state(self).models = value
    @property
    def examples(self):
        return _service_state(self).examples

    @examples.setter
    def examples(self, value):
        _service_state(self).examples = value
    @property
    def calibrators(self):
        return _service_state(self).calibrators

    @calibrators.setter
    def calibrators(self, value):
        _service_state(self).calibrators = value
    @property
    def pipeline(self):
        return _service_state(self).pipeline

    @pipeline.setter
    def pipeline(self, value):
        _service_state(self).pipeline = value
    @property
    def learning(self):
        return _service_state(self).learning

    @learning.setter
    def learning(self, value):
        _service_state(self).learning = value
    @property
    def identities(self):
        return _service_state(self).identities

    @identities.setter
    def identities(self, value):
        _service_state(self).identities = value
    @property
    def evaluator(self):
        return _service_state(self).evaluator

    @evaluator.setter
    def evaluator(self, value):
        _service_state(self).evaluator = value
    @property
    def stages(self):
        return _service_state(self).stages

    @stages.setter
    def stages(self, value):
        _service_state(self).stages = value

    def spawn(self, coro, *, inherit_deadline: bool = False, log_failure: bool = True) -> asyncio.Task:
        return service_context.spawn(self, coro, inherit_deadline=inherit_deadline, log_failure=log_failure)
    def _finish_background(self, task: asyncio.Task, *, log_failure: bool) -> None:
        return service_context._finish_background(self, task, log_failure=log_failure)
    async def _use_active_catalog(self) -> None:
        return await service_context._use_active_catalog(self)
    async def _versions_for(self, head: Head | None, events: list[dict], job_id: str | None = None) -> Versions:
        return await service_context._versions_for(self, head, events, job_id)
    async def _profile_version(self, events: list[dict], current: str) -> str:
        return await service_context._profile_version(self, events, current)
    async def _book_package(self, version: str, events: list[dict]):
        return await service_context._book_package(self, version, events)
    def _versions(self, glossary: str | None = None) -> Versions:
        return service_context._versions(self, glossary)
    async def ensure_semantic_model(self, glossary_version: str | None = None) -> str:
        return await semantic_model.ensure_semantic_model(self, glossary_version)
    async def publish_semantic_model_head(
        self,
        version: str,
        *,
        glossary: str,
        glossary_seq: int,
    ) -> dict | None:
        return await semantic_model.publish_semantic_model_head(self, version, glossary=glossary, glossary_seq=glossary_seq)
    async def publish_semantic_model(self, glossary_version: str | None = None) -> str:
        return await semantic_model.publish_semantic_model(self, glossary_version)
    async def recover_semantic_model(self) -> str | None:
        return await semantic_model.recover_semantic_model(self)
    async def _versions_dict(self, versions: Versions) -> dict:
        return await semantic_model._versions_dict(self, versions)
    async def _write_attempt(self, job_id: str, build: str, attempt: str, tables: dict[str, list[dict]]) -> dict:
        return await service_context._write_attempt(self, job_id, build, attempt, tables)
    async def materialize_derived(self, job_id: str, *, glossary_version: str, projected: dict | None = None) -> str:
        return await derivation.materialize_derived(self, job_id, glossary_version=glossary_version, projected=projected)
    async def derive_for_build(self, job_id: str, head: Head, build: str) -> str:
        return await derivation.derive_for_build(self, job_id, head, build)
    async def _derive(
        self,
        job_id: str,
        projected: dict,
        *,
        state_seq: int,
        derive: str,
        versions: dict,
        events: list[dict],
        facts: list[dict] | None,
        links: list[dict] | None,
        learn: bool = True,
    ) -> dict[str, list[dict]]:
        return await derivation._derive(self, job_id, projected, state_seq=state_seq, derive=derive, versions=versions, events=events, facts=facts, links=links, learn=learn)
    async def _after_derive(self, job_id: str, *, versions: dict, events: list[dict], **kwargs) -> None:
        return await derivation._after_derive(self, job_id, versions=versions, events=events, **kwargs)
    async def settle(self) -> None:
        return await service_context.settle(self)
    async def _projected_from_store(self, job_id: str, build: str) -> dict[str, list[dict]]:
        return await derivation._projected_from_store(self, job_id, build)
    async def _publish_head(self, job_id: str, body: dict, token: str | None, fence: int) -> None:
        return await semantic_model._publish_head(self, job_id, body, token, fence)
    async def _aligned_snapshot(self, job_id: str, etag: str) -> WorkbookSnapshot:
        return await ingestion._aligned_snapshot(self, job_id, etag)
    async def load_consistent(self, job_id: str, *, known_etag: str | None):
        return await ingestion.load_consistent(self, job_id, known_etag=known_etag)
    async def perform_load(
        self,
        job_id: str,
        *,
        actor: Actor,
        fence: int,
        summary: Summary | None = None,
    ) -> Head:
        return await ingestion.perform_load(self, job_id, actor=actor, fence=fence, summary=summary)
    async def ensure(
        self, job_id: str, actor: Actor, *, wait_sec: float, prefer_async: bool = False,
        coalesce_preparation: bool = False,
    ) -> Head | Accepted | Freshness:
        return await ingestion.ensure(self, job_id, actor, wait_sec=wait_sec, prefer_async=prefer_async, coalesce_preparation=coalesce_preparation)
    async def _prepare_coalesced(
        self, job_id: str, actor: Actor, target: list, prepare, wait_sec: float,
    ) -> Head | Accepted:
        return await ingestion._prepare_coalesced(self, job_id, actor, target, prepare, wait_sec)
    async def _prepared_operation(self, key: str, job_id: str, actor: Actor) -> dict | Head | None:
        return await ingestion._prepared_operation(self, key, job_id, actor)
    async def _finish_preparation(self, op_id: str, prepare) -> None:
        return await ingestion._finish_preparation(self, op_id, prepare)
    async def _wait_preparation(
        self, job_id: str, actor: Actor, task: asyncio.Task, wait_sec: float,
    ) -> Head | Accepted:
        return await ingestion._wait_preparation(self, job_id, actor, task, wait_sec)
    async def _current_derive(self, job_id: str, head: Head) -> str:
        return await derivation._current_derive(self, job_id, head)
    def _book_lock_attempts(self) -> int:
        return service_context._book_lock_attempts(self)
    async def _under_book_lock(self, job_id: str, work):
        return await service_context._under_book_lock(self, job_id, work)
    async def _rederive_under_lock(self, job_id: str) -> Head:
        return await derivation._rederive_under_lock(self, job_id)
    async def _load_under_lock(self, job_id: str, actor: Actor, probe: Summary | None):
        return await ingestion._load_under_lock(self, job_id, actor, probe)
    async def _known_etag(self, job_id: str, head: Head) -> str | None:
        return await service_context._known_etag(self, job_id, head)
    async def _attach(self, task: asyncio.Task, op_id: str) -> None:
        return await ingestion._attach(self, task, op_id)
    async def _defer_load(self, job_id: str, actor: Actor) -> Accepted:
        return await ingestion._defer_load(self, job_id, actor)
    async def _complete_load_op(self, op_id: str, status: str, **fields) -> dict | None:
        return await ingestion._complete_load_op(self, op_id, status, **fields)
    async def _wake_operation(self, op_id: str, status: str) -> None:
        return await ingestion._wake_operation(self, op_id, status)
    async def ensure_for_read(
        self,
        job_id: str,
        actor: Actor,
        *,
        wait_sec: float,
        min_state_seq: int | None = None,
        latest_if_builder_unavailable: bool = False,
    ) -> Head | Accepted | Freshness:
        return await ingestion.ensure_for_read(self, job_id, actor, wait_sec=wait_sec, min_state_seq=min_state_seq, latest_if_builder_unavailable=latest_if_builder_unavailable)
    async def book_view(
        self,
        job_id: str,
        actor: Actor,
        *,
        wait_sec: float,
        min_state_seq: int | None = None,
    ) -> BookView | Accepted:
        return await book_views.book_view(self, job_id, actor, wait_sec=wait_sec, min_state_seq=min_state_seq)
    async def describe(self, job_id: str, head: Head | None, *, fresh: bool) -> BookView:
        return await book_views.describe(self, job_id, head, fresh=fresh)
    async def _coverage_public(self, job_id: str, head: Head) -> dict:
        return await book_views._coverage_public(self, job_id, head)
    async def submit_decisions(
        self,
        job_id: str,
        body: dict,
        actor: Actor,
        *,
        wait_sec: float,
        if_match: str | None = None,
    ) -> dict | Accepted:
        return await workflow.submit_decisions(self, job_id, body, actor, wait_sec=wait_sec, if_match=if_match)
    async def _defer_decisions(
        self, job_id: str, actor: Actor, payload: dict, write: asyncio.Task, *, fold: asyncio.Task | None = None,
    ) -> dict | Accepted:
        return await workflow._defer_decisions(self, job_id, actor, payload, write, fold=fold)
    async def _untracked_decisions(
        self, job_id: str, write: asyncio.Task, *, fold: asyncio.Task | None, recover_op: str | None,
    ) -> dict:
        return await workflow._untracked_decisions(self, job_id, write, fold=fold, recover_op=recover_op)
    async def _confirm_decisions_publication(self, job_id: str, result: dict, fold: asyncio.Task) -> Head:
        return await workflow._confirm_decisions_publication(self, job_id, result, fold)
    async def _recover_decisions_op(
        self, op_id: str, job_id: str, write: asyncio.Task, fold: asyncio.Task | None,
    ) -> None:
        return await workflow._recover_decisions_op(self, op_id, job_id, write, fold)
    async def _write_decisions(
        self, job_id: str, body: dict, actor: Actor, if_match: str | None,
    ) -> tuple[Head, dict]:
        return await decision_apply._write_decisions(self, job_id, body, actor, if_match)
    async def _publish_decisions(self, job_id: str, head: Head, result: dict) -> Head:
        return await workflow._publish_decisions(self, job_id, head, result)
    async def _finish_decisions_op(
        self, op_id: str, job_id: str, write: asyncio.Task, *,
        fold: asyncio.Task | None = None, report_write: bool | None = None,
    ) -> None:
        return await workflow._finish_decisions_op(self, op_id, job_id, write, fold=fold, report_write=report_write)
    async def _decisions_outcome(
        self, op_id: str, job_id: str, write: asyncio.Task,
        fold: asyncio.Task | None, report_write: bool | None,
    ) -> tuple[str, dict]:
        return await workflow._decisions_outcome(self, op_id, job_id, write, fold, report_write)
    async def _save_decisions_outcome(self, op_id: str, status: str, fields: dict) -> None:
        return await workflow._save_decisions_outcome(self, op_id, status, fields)
    async def _record_decisions(self, job_id: str, head: Head, records: list[dict]) -> None:
        return await workflow._record_decisions(self, job_id, head, records)
    async def _fold_coalesced(self, job_id: str) -> Head:
        return await derivation._fold_coalesced(self, job_id)
    async def _apply_decisions(self, job_id: str, head: Head, body: dict, actor: Actor) -> dict:
        return await decision_apply._apply_decisions(self, job_id, head, body, actor)
    async def _fold_derived(self, job_id: str, head: Head, token: str | None, fence: int) -> Head:
        return await derivation._fold_derived(self, job_id, head, token, fence)
    async def resolve_periods(self, job_id: str, body: dict, actor: Actor, *, wait_sec: float) -> dict | Accepted:
        return await decision_periods.resolve_periods(self, job_id, body, actor, wait_sec=wait_sec)
    async def refresh_owner_lease(self) -> None:
        return await service_context.refresh_owner_lease(self)
    def hold_owner(self) -> None:
        return service_context.hold_owner(self)
    async def owner_lease(self) -> None:
        return await service_context.owner_lease(self)
    async def sweep_orphans(self) -> int:
        return await service_context.sweep_orphans(self)
    async def _worker_or_live_owner(self, op: dict) -> bool:
        return await service_context._worker_or_live_owner(self, op)
    async def list_builds(self, job_id: str, *, page_size: int = 50, page_token: str | None = None) -> dict:
        return await lifecycle.list_builds(self, job_id, page_size=page_size, page_token=page_token)
    async def get_build(self, job_id: str, build: str) -> dict:
        return await lifecycle.get_build(self, job_id, build)
    async def gc(self, *, now: datetime | None = None, max_age_s: int | None = None) -> dict:
        return await lifecycle.gc(self, now=now, max_age_s=max_age_s)
    async def list_decisions(self, job_id: str, *, page_size: int = 50, page_token: str | None = None) -> dict:
        return await workflow.list_decisions(self, job_id, page_size=page_size, page_token=page_token)
    async def _rows_or_accepted(self, job_id: str, head: Head, dataset: str, actor: Actor, kind: str):
        return await book_views._rows_or_accepted(self, job_id, head, dataset, actor, kind)
    async def semantics_view(self, job_id: str, actor: Actor, *, wait_sec: float) -> dict | Accepted:
        return await book_views.semantics_view(self, job_id, actor, wait_sec=wait_sec)
    async def cash_balance_profile_view(
        self, job_id: str, actor: Actor, *, wait_sec: float, query: CashProfileQuery,
    ) -> dict | Accepted:
        return await book_views.cash_balance_profile_view(self, job_id, actor, wait_sec=wait_sec, query=query)
    async def mapping_view(self, job_id: str, actor: Actor, *, wait_sec: float, query: dict | None = None) -> dict | Accepted:
        return await book_views.mapping_view(self, job_id, actor, wait_sec=wait_sec, query=query)
    async def _type_guess(self, job_id: str, head: Head):
        return await service_context._type_guess(self, job_id, head)
    async def resolve_model_type(self, job_id: str, head: Head):
        return await book_views.resolve_model_type(self, job_id, head)
    async def _profile_dscr_variant(self, job_id: str) -> str | None:
        return await book_views._profile_dscr_variant(self, job_id)
    async def questions_view(self, job_id: str, actor: Actor, *, wait_sec: float) -> dict | Accepted:
        return await book_views.questions_view(self, job_id, actor, wait_sec=wait_sec)
    async def coverage_view(self, job_id: str, actor: Actor, *, wait_sec: float) -> dict | Accepted:
        return await book_views.coverage_view(self, job_id, actor, wait_sec=wait_sec)
    async def _submit(self, kind: str, queue: str, actor: Actor, payload: dict) -> Accepted:
        return await service_context._submit(self, kind, queue, actor, payload)
    async def begin_glossary_transition(
        self,
        version: str,
        status: str,
        if_match: str | None,
        *,
        force: bool,
        reason: str | None,
        actor: Actor,
        queue: str,
    ) -> Accepted:
        return await transitions.begin_glossary_transition(self, version, status, if_match, force=force, reason=reason, actor=actor, queue=queue)
    async def perform_glossary_transition(
        self,
        version: str,
        status: str,
        if_match: str | None,
        *,
        force: bool,
        reason: str | None,
        op_id: str | None = None,
    ) -> dict:
        return await transitions.perform_glossary_transition(self, version, status, if_match, force=force, reason=reason, op_id=op_id)
    async def _transition_already_applied(self, version: str, status: str) -> dict | None:
        return await transitions._transition_already_applied(self, version, status)
    async def begin_proposal_decision(self, decisions: list, actor: Actor, *, queue: str) -> Accepted:
        return await transitions.begin_proposal_decision(self, decisions, actor, queue=queue)
    async def perform_proposal_decision(self, decisions: list, *, op_id: str | None = None) -> dict:
        return await transitions.perform_proposal_decision(self, decisions, op_id=op_id)
    async def _glossary_writable(self, op_id: str) -> bool:
        return await service_context._glossary_writable(self, op_id)
    async def reject_glossary_busy(self) -> None:
        return await transitions.reject_glossary_busy(self)
    async def _close_cancelled_glossary(self, op_id: str) -> None:
        return await service_context._close_cancelled_glossary(self, op_id)
    async def begin_analysis_full(
        self,
        job_id: str,
        analysis_id: str,
        metrics: list[str],
        body: dict,
        *,
        actor: Actor,
        queue: str,
        build_key: str,
        state_seq: int,
        derive_key: str | None,
        analysis_semantic_model: str | None,
    ) -> Accepted:
        return await analysis_runner.begin_analysis_full(self, job_id, analysis_id, metrics, body, actor=actor, queue=queue, build_key=build_key, state_seq=state_seq, derive_key=derive_key, analysis_semantic_model=analysis_semantic_model)
    async def perform_analysis_full(
        self,
        job_id: str,
        analysis_id: str,
        metrics: list,
        body: dict,
        *,
        build_key: str,
        state_seq: int,
        derive_key: str | None,
        analysis_semantic_model: str | None = None,
        op_id: str | None = None,
    ) -> dict:
        return await analysis_runner.perform_analysis_full(self, job_id, analysis_id, metrics, body, build_key=build_key, state_seq=state_seq, derive_key=derive_key, analysis_semantic_model=analysis_semantic_model, op_id=op_id)
    async def begin_analysis_stage(
        self,
        kind: str,
        job_id: str,
        analysis_id: str,
        body: dict,
        *,
        actor: Actor,
        queue: str,
        build_key: str,
        state_seq: int,
        derive_key: str | None,
        analysis_semantic_model: str | None,
        metrics: list[str] | None = None,
    ) -> Accepted:
        return await analysis_runner.begin_analysis_stage(self, kind, job_id, analysis_id, body, actor=actor, queue=queue, build_key=build_key, state_seq=state_seq, derive_key=derive_key, analysis_semantic_model=analysis_semantic_model, metrics=metrics)
    async def perform_analysis_audit(
        self,
        job_id: str,
        analysis_id: str,
        body: dict,
        *,
        build_key: str,
        state_seq: int,
        derive_key: str | None,
        analysis_semantic_model: str | None = None,
        op_id: str | None = None,
    ) -> dict:
        return await analysis_runner.perform_analysis_audit(self, job_id, analysis_id, body, build_key=build_key, state_seq=state_seq, derive_key=derive_key, analysis_semantic_model=analysis_semantic_model, op_id=op_id)
    async def perform_analysis_ratios(
        self,
        job_id: str,
        analysis_id: str,
        body: dict,
        *,
        metrics: list,
        build_key: str,
        state_seq: int,
        derive_key: str | None,
        analysis_semantic_model: str | None = None,
        op_id: str | None = None,
    ) -> dict:
        return await analysis_runner.perform_analysis_ratios(self, job_id, analysis_id, body, metrics=metrics, build_key=build_key, state_seq=state_seq, derive_key=derive_key, analysis_semantic_model=analysis_semantic_model, op_id=op_id)
    async def perform_analysis_impact(
        self,
        job_id: str,
        analysis_id: str,
        body: dict,
        *,
        build_key: str,
        state_seq: int,
        derive_key: str | None,
        analysis_semantic_model: str | None = None,
        op_id: str | None = None,
    ) -> dict:
        return await analysis_runner.perform_analysis_impact(self, job_id, analysis_id, body, build_key=build_key, state_seq=state_seq, derive_key=derive_key, analysis_semantic_model=analysis_semantic_model, op_id=op_id)
    async def _perform_analysis_once(
        self,
        kind: str,
        job_id: str,
        analysis_id: str,
        body: dict,
        *,
        build_key: str,
        state_seq: int,
        derive_key: str | None,
        analysis_semantic_model: str | None,
        op_id: str | None,
        metrics: list[str] | None = None,
    ) -> dict:
        return await analysis_runner._perform_analysis_once(self, kind, job_id, analysis_id, body, build_key=build_key, state_seq=state_seq, derive_key=derive_key, analysis_semantic_model=analysis_semantic_model, op_id=op_id, metrics=metrics)
    async def infer_mapping(self, job_id: str, actor: Actor, *, queue: str) -> Accepted:
        return await analysis_mapping.infer_mapping(self, job_id, actor, queue=queue)
    async def perform_mapping_infer(self, job_id: str, op_id: str | None = None) -> dict:
        return await analysis_mapping.perform_mapping_infer(self, job_id, op_id)
    async def catch_glossary(self, version: str) -> bool:
        return await remap.catch_glossary(self, version)
    async def remap_glossary(self, *, limit: int | None = None, cursor: str | None = None) -> dict:
        return await remap.remap_glossary(self, limit=limit, cursor=cursor)
    async def begin_remap(self) -> dict:
        return await remap.begin_remap(self)
    async def _note_remap_cursor(self, op_id: str, cursor: str | None, remaining: int) -> None:
        return await remap._note_remap_cursor(self, op_id, cursor, remaining)
    async def _remap_rest(self, op_id: str) -> None:
        return await remap._remap_rest(self, op_id)
    async def perform_glossary_remap(self, cursor: str | None = None, *, op_id: str | None = None) -> dict:
        return await remap.perform_glossary_remap(self, cursor, op_id=op_id)
    async def _calibrator_ok(self, body: dict) -> bool:
        return await glossary_stats_flow._calibrator_ok(self, body)
    async def glossary_stats(self, *, start: str | None, end: str | None, profile_id: str | None) -> dict:
        return await glossary_stats_flow.glossary_stats(self, start=start, end=end, profile_id=profile_id)
    async def _stats_coverage(self) -> list[dict]:
        return await glossary_stats_flow._stats_coverage(self)
    async def _first_month(self, job_id: str) -> str:
        return await glossary_stats_flow._first_month(self, job_id)
    async def _auto_label_counts(self) -> tuple[int, int]:
        return await glossary_stats_flow._auto_label_counts(self)
    async def _last_shadow(self) -> dict | None:
        return await glossary_stats_flow._last_shadow(self)
    async def resolve_concept(self, body: dict) -> dict:
        return await glossary_stats_flow.resolve_concept(self, body)
    async def _rank_label(self, row: dict, package, version: str):
        return await glossary_stats_flow._rank_label(self, row, package, version)
    def financial_model_indicator(self, metric_id: str) -> dict | None:
        return trace_views.financial_model_indicator(self, metric_id)
    async def metric_trace_view(
        self,
        job_id: str,
        metric_id: str,
        actor: Actor,
        *,
        wait_sec: float,
        variant: str | None = None,
    ) -> dict | Accepted:
        return await trace_views.metric_trace_view(self, job_id, metric_id, actor, wait_sec=wait_sec, variant=variant)
    def capabilities(self) -> dict:
        return health_views.capabilities(self)
    async def model_states(self) -> dict[str, str]:
        return await health_views.model_states(self)
    async def ready(self) -> dict:
        return await health_views.ready(self)
