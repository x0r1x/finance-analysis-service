from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import math
from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from typing import TYPE_CHECKING, Protocol

import anyio

from finance_analysis.application import keys
from finance_analysis.application.acceptance import (
    Accepted,
)
from finance_analysis.application.builds import (
    projection_of,
)
from finance_analysis.application.operations import (
    api_book_load,
    claim_load_terminal,
    decision_orphan_evidence,
    is_terminal,
    recover_load_terminal,
)
from finance_analysis.application.operations import (
    operation_problem as _operation_problem,
)
from finance_analysis.application.ports import (
    BuilderPort,
    Fence,
    JobQueuePort,
    Models,
    ObjectStorePort,
    OperationPort,
    ParquetPort,
    SemanticQueryPort,
)
from finance_analysis.domain.book import (
    FAS_PROJECTION_VERSION,
    Actor,
    Head,
    Versions,
    sha256_bytes,
)
from finance_analysis.domain.calculation import primaries
from finance_analysis.domain.kernel import (
    DependencyUnavailable,
    FasError,
    Interrupted,
    NotFound,
    bind_request_deadline,
    fold,
)
from finance_analysis.domain.model_types import (
    infer,
)
from finance_analysis.domain.periods import (
    GlossaryPackage,
    glossary_for_job,
    package_of,
    with_profile,
)

if TYPE_CHECKING:
    from finance_analysis.application.analyses import Analyses
    from finance_analysis.application.book_reader import BookReader
    from finance_analysis.application.calibrators import CalibratorStore
    from finance_analysis.application.compare import Comparisons
    from finance_analysis.application.evaluation import Evaluator
    from finance_analysis.application.examples import ExampleStore
    from finance_analysis.application.glossary import GlossaryStore
    from finance_analysis.application.learning import Learning
    from finance_analysis.application.mapping_pipeline import MappingPipeline
    from finance_analysis.application.queries import Queries
    from finance_analysis.application.semantic_guard import SemanticWriteGuard
    from finance_analysis.application.stage_registry import StageHandler
    from finance_analysis.domain.catalog import FinancialModelCatalog
    from finance_analysis.domain.model_types import ModelTypeCatalog
    from finance_analysis.settings import Settings

LOG = logging.getLogger("fas.service")


def log_stage_skipped(job_id: str | None, stage: str, op_id: str | None = None) -> None:
    LOG.info(
        "stage_skipped",
        extra={"job_id": job_id, "stage": stage, "op_id": op_id, "reason": "skipped"},
    )


class SupportPort(Protocol):
    def lock(self, name: str, ttl_ms: int) -> AbstractAsyncContextManager[Fence]: ...

    async def held(self, name: str) -> bool: ...

    async def cache_get(self, key: str) -> bytes | None: ...

    async def cache_set(self, key: str, value: bytes, ttl: int) -> None: ...

    async def cache_delete(self, key: str) -> None: ...

    async def publish(self, channel: str, message: str) -> None: ...

    async def ping(self) -> bool: ...


class TracePointerPort(Protocol):
    def reserve(
        self,
        analysis_id: str,
        execution_id: str,
        *,
        object_key: str,
        evidence_complete: bool,
        dropped_cell_count: int,
        retained_until: str | None,
    ) -> str: ...

    def set_state(self, analysis_id: str, execution_id: str, state: str) -> None: ...

    def commit(self, row: dict) -> None: ...

    def get(self, analysis_id: str, execution_id: str) -> dict | None: ...

    def count(self, analysis_id: str) -> int: ...

    def list_analysis(self, analysis_id: str) -> list[dict]: ...

    def list_all(self) -> list[dict]: ...

    def delete(self, analysis_id: str, execution_id: str) -> None: ...


class TraceRetainerPort(Protocol):
    async def hold(self, key: str, *, mode: str, until: datetime) -> None: ...


@dataclass
class ServiceContext:
    settings: Settings
    store: ObjectStorePort
    parquet: ParquetPort
    builder: BuilderPort
    query: SemanticQueryPort
    support: SupportPort
    catalog: GlossaryPackage
    model_types: ModelTypeCatalog
    financial_catalog: FinancialModelCatalog | None
    sheet_roles_version: str
    guard: SemanticWriteGuard
    glossary: GlossaryStore
    _cpu: anyio.CapacityLimiter
    ops: OperationPort
    books: BookReader
    queries: Queries
    analyses: Analyses
    compare: Comparisons
    models: Models
    examples: ExampleStore
    calibrators: CalibratorStore
    pipeline: MappingPipeline
    learning: Learning
    identities: dict[str, list[str]]
    evaluator: Evaluator
    stages: Mapping[str, StageHandler]
    trace_pointer: TracePointerPort | None = None
    trace_retainer: TraceRetainerPort | None = None
    fold_runs: int = 0
    _fold_locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    _rules_versions: dict[str, str] = field(default_factory=dict)
    _tasks: set[asyncio.Task] = field(default_factory=set)
    draining: bool = False
    _owner_held: bool = False
    jobs: JobQueuePort | None = None
    glossary_seen: str = ""


class _LockTimeout(Exception):
    """Замок книги не взят за отведённое время.

    Это не таймаут работы, которая замок уже держит.
    """


@dataclass
class BookView:
    body: dict
    warnings: list = field(default_factory=list)


def _dumps(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, default=_json_default).encode()


def _json_default(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    raise TypeError(type(value))


_DECISION_KINDS = {
    "phase.set": "phase.set",
    "actuals_end.set": "actuals_end.set",
    "concept.set": "concept.set",
    "concept.confirm": "concept.confirmed",
    "concept.reject": "concept.rejected",
    "concept.ignore": "concept.ignored",
    "concept.absent": "concept.absent",
    "sign.set": "sign.set",
    "unit.set": "unit.set",
    "profile.set": "profile.set",
    "model_type.set": "model_type.set",
}


def _model_type_seq(events: list[dict]) -> int:
    found = 0
    for event in fold(events).values():
        if event.get("type") == "model_type.set" and isinstance(event.get("seq"), int):
            found = int(event["seq"])
    return found


def _model_type_value(events: list[dict]) -> dict | None:
    for event in fold(events).values():
        if event.get("type") == "model_type.set" and isinstance(
            event.get("value"), dict
        ):
            return {**event["value"], "seq": event.get("seq")}
    return None


def spawn(
    self, coro, *, inherit_deadline: bool = False, log_failure: bool = True
) -> asyncio.Task:
    # Фоновая работа не наследует дедлайн запроса, который её запустил.
    context = contextvars.copy_context()
    if not inherit_deadline:
        context.run(bind_request_deadline, None)
    task = asyncio.create_task(coro, context=context)
    self._tasks.add(task)
    task.add_done_callback(partial(self._finish_background, log_failure=log_failure))
    return task


def _finish_background(self, task: asyncio.Task, *, log_failure: bool) -> None:
    """Держит ссылку до конца и забирает исключение, чтобы цикл его не терял.

    https://docs.python.org/3/library/asyncio-task.html#creating-tasks
    """

    self._tasks.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None and log_failure:
        from structlog.contextvars import get_contextvars

        bound = get_contextvars()
        coro = task.get_coro()
        LOG.error(
            "background_task_failed",
            extra={
                "op_id": bound.get("op_id"),
                "job_id": bound.get("job_id"),
                "task_name": getattr(coro, "__name__", None),
            },
            exc_info=exc,
        )


async def _use_active_catalog(self) -> None:
    state = await self.glossary.peek()
    version = (state or {}).get("active")
    ids = self.catalog.ids
    if version and str(version).startswith("g-"):
        with suppress(NotFound):
            ids = package_of(await self.glossary.document(version)).ids
    self.guard._catalog = frozenset(ids)


async def _versions_for(
    self, head: Head | None, events: list[dict], job_id: str | None = None
) -> Versions:
    current_g = head.versions.get("glossary", "none") if head else "none"
    if current_g in (None, "", "none"):
        state = await self.glossary.peek()
        chosen = (
            glossary_for_job(state, job_id)
            if state and job_id
            else (state or {}).get("active")
        )
        if chosen:
            current_g = chosen
    current_p = head.versions.get("profile", "p-0") if head else "p-0"
    await self.calibrators.active()
    base = self._versions(None if current_g == "none" else current_g)
    return Versions(
        glossary=base.glossary,
        taxonomy=base.taxonomy,
        calibrator=base.calibrator,
        profile=await self._profile_version(events, current_p),
        embed_model=base.embed_model,
        rerank_model=base.rerank_model,
        clm_model=base.clm_model,
        model_types=self.model_types.version,
        model_type_seq=_model_type_seq(events),
        sheet_roles=self.sheet_roles_version,
    )


async def _profile_version(self, events: list[dict], current: str) -> str:
    chosen = None
    for event in fold(events).values():
        if event.get("type") == "profile.set" and isinstance(event.get("value"), str):
            chosen = event["value"]
    if not chosen:
        return current
    ref = await self.glossary.profile_ref(chosen)
    return ref or current


async def _book_package(self, version: str, events: list[dict]):
    package = await self.books.package_for(version)
    profile = _profile_name(events)
    if not profile or not str(version or "").startswith("g-"):
        return package
    try:
        return with_profile(package, await self.glossary.document(version), profile)
    except NotFound:
        return package


def _versions(self, glossary: str | None = None) -> Versions:
    return Versions(
        glossary=glossary or "none",
        calibrator=self.calibrators.version,
        embed_model=self.settings.embed_model,
        rerank_model=self.settings.rerank_model,
        clm_model=self.settings.clm_model,
        model_types=self.model_types.version,
        sheet_roles=self.sheet_roles_version,
    )


async def _write_attempt(
    self, job_id: str, build: str, attempt: str, tables: dict[str, list[dict]]
) -> dict:
    files = {}
    for dataset, rows in tables.items():
        if dataset not in keys.PROJECTION:
            continue
        payload, count = await self.parquet.write(dataset, rows, build_key=build)
        rel = f"a/{attempt}/projection/{dataset}.parquet"
        key = keys.projection_key(job_id, build, attempt, dataset)
        await self.store.put_if_absent(key, payload)
        files[rel] = {
            "sha256": sha256_bytes(payload),
            "rows": count,
            "bytes": len(payload),
            "schema": await self.parquet.schema_tag(dataset),
        }
    return files


async def settle(self) -> None:
    """Дождаться фоновых задач (тесты, drain)."""

    while self._tasks:
        await asyncio.gather(*list(self._tasks), return_exceptions=True)


def _book_lock_attempts(self) -> int:
    # shortcut: LOAD_SYNC_SEC плюс один TTL; поднять, если держатель живёт
    # дольше, а операция всё ещё обязана завершиться успехом.
    ttl_sec = self.settings.lock_ttl_ms / 1000
    if ttl_sec <= 0:
        return 2
    return max(2, math.ceil(self.settings.load_sync_sec / ttl_sec) + 1)


async def _under_book_lock(self, job_id: str, work):
    last: BaseException | None = None
    for _ in range(self._book_lock_attempts()):
        held = self.support.lock(f"book:{job_id}", self.settings.lock_ttl_ms)
        try:
            fence = await held.__aenter__()
        except TimeoutError as exc:
            last = exc
            LOG.warning(
                "lock_timeout",
                extra={"lock_name": f"book:{job_id}", "job_id": job_id},
            )
            continue
        try:
            return await work(fence)
        finally:
            await held.__aexit__(None, None, None)
    raise _LockTimeout(job_id) from last


async def _known_etag(self, job_id: str, head: Head) -> str | None:
    """ETag для `If-None-Match`. Сборка старой проекции его не получает.

    Иначе builder ответит `304`, и сборка не перестроится, хотя версия
    проекции сменилась (§4.10). Manifest без поля — проекция 1.
    """

    try:
        manifest = await self.books.manifest(job_id, head.build_key)
    except NotFound:
        return None
    if projection_of(manifest) != FAS_PROJECTION_VERSION:
        return None
    return (manifest.get("builder_ref") or {}).get("summary_etag")


async def refresh_owner_lease(self) -> None:
    ttl = max(int(self.settings.op_heartbeat_sec) * 3, 5)
    await self.support.cache_set(f"fas:api:{self.ops.instance_id}", b"1", ttl)


def hold_owner(self) -> None:
    if self._owner_held:
        return
    self._owner_held = True
    self.spawn(self.owner_lease())


async def owner_lease(self) -> None:
    while not self.draining:
        with suppress(Exception):  # аренда обновится на следующем круге
            await self.refresh_owner_lease()
        for _ in range(max(int(self.settings.op_heartbeat_sec), 1)):
            if self.draining:
                return
            await asyncio.sleep(1)


async def sweep_orphans(self) -> int:
    """Закрывает операции, которые остались в работе после смерти процесса API.

    Метод обходит незавершённые операции один раз при старте. Если у
    операции есть очередь Taskiq, свежая метка живости или живая
    аренда владельца, её не трогает: её доделает воркер или другой
    процесс API. Остальные помечает проваленными с ошибкой
    `interrupted` («операция прервана перезапуском», её можно
    повторить). Возвращает число закрытых операций. Периодическая
    проверка зависших операций повторяет это правило позже.
    Истёкшая аренда или пропавшая метка живости либо продолжает
    операцию, у которой в нагрузке есть шаг, либо закрывает её.
    Повтор без шага успехом не считается.
    """

    closed = 0
    for op in await self.ops.list_ops(kind=None, job_id=None, status=None):
        if is_terminal(op.get("status") or ""):
            continue
        if api_book_load(op):
            try:
                terminal = await recover_load_terminal(self.store, op["id"])
                if terminal is None and not await self._worker_or_live_owner(op):
                    terminal = await claim_load_terminal(
                        self.store,
                        op["id"],
                        "failed",
                        error=_operation_problem(Interrupted()),
                    )
                if terminal is not None:
                    await self.ops.finish_op(op["id"], **terminal)
                    closed += 1
            except (FasError, OSError, ValueError, TypeError):
                LOG.warning(
                    "не удалось восстановить исход загрузки %s", op["id"], exc_info=True
                )
            continue
        if await self._worker_or_live_owner(op):
            continue
        error = _operation_problem(Interrupted())
        if op.get("kind") == "book.decisions":
            error.update(decision_orphan_evidence(op))
        await self.ops.finish_op(op["id"], "failed", error=error)
        closed += 1
    return closed


async def _worker_or_live_owner(self, op: dict) -> bool:
    payload = op.get("payload") or {}
    if payload.get("queue"):
        return True
    if await self.support.cache_get(f"fas:op:{op['id']}:hb"):
        return True
    owner = op.get("owner")
    if owner == self.ops.instance_id:
        return True
    return bool(owner and await self.support.cache_get(f"fas:api:{owner}"))


async def _type_guess(self, job_id: str, head: Head):
    """Score типов по привязанным понятиям и именам листов. `other` не голосует."""

    try:
        bindings = await self.books.dataset_rows(job_id, head, "bindings")
    except (NotFound, StopIteration):
        bindings = []
    try:
        rows = await self.books.dataset_rows(job_id, head, "dim_row")
    except (NotFound, StopIteration):
        rows = []
    return infer(
        self.model_types,
        bound=frozenset(primaries(bindings)),
        sheets=frozenset(str(row["sheet"]) for row in rows if row.get("sheet")),
        accept=self.settings.model_type_accept,
        gap=self.settings.model_type_gap,
    )


async def _submit(self, kind: str, queue: str, actor: Actor, payload: dict) -> Accepted:
    """Ставит операцию в очередь Taskiq и возвращает её как принятую.

    `kind` — вид операции. `queue` — имя очереди, которую передал маршрут.
    `actor` — пользователь и клиент, от имени которых записывается операция.
    `payload` — аргументы шага: воркер прочитает их сам. Метод не выполняет
    шаг. Если очередь на сервисе не настроена, метод поднимает ошибку
    `dependency_unavailable` с текстом «очередь задач не настроена».
    Возвращает `Accepted`: тело операции. HTTP-слой отвечает 202.
    """

    if self.jobs is None:
        raise DependencyUnavailable("очередь задач не настроена")
    operation = await self.jobs.submit(kind, payload, queue=queue, actor=actor)
    return Accepted(operation)


async def _glossary_writable(self, op_id: str) -> bool:
    """Можно ли ещё писать данные от имени этой операции.

    Проверка зависших операций могла уже записать статус `failed`.
    Клиент мог поставить флаг `fas:op:{id}:cancel`. В обоих случаях
    поздняя запись оставила бы новую голову при закрытой операции.
    Метод отвечает и за переход глоссария, и за подбор сопоставления.
    """

    if await self.support.cache_get(f"fas:op:{op_id}:cancel"):
        return False
    current = await self.ops.get_op(op_id)
    return not is_terminal(current["status"])


async def _close_cancelled_glossary(self, op_id: str) -> None:
    """Закрывает операцию как отменённую, если запись глоссария уже пропущена.

    Отмена сначала ставит флаг, и только потом помечает операцию. Если
    статус ещё `running`, здесь он становится `cancelled`. Уже закрытую
    операцию, в том числе проваленную проверкой зависания, метод не трогает.
    """

    current = await self.ops.get_op(op_id)
    if current["status"] == "running":
        await self.ops.finish_op(op_id, "cancelled")


def _profile_id(events: list[dict]) -> str | None:
    chosen = None
    for event in fold(events).values():
        if event.get("type") == "profile.set" and isinstance(event.get("value"), str):
            chosen = event["value"]
    return chosen


def _profile_name(events: list[dict]) -> str | None:
    raw = _profile_id(events)
    if not isinstance(raw, str) or not raw:
        return None
    name = raw.split("@", 1)[0]
    if not name or name == "p-0":
        return None
    return name


def _glossary_seq(version: str) -> int:
    if not version.startswith("g-"):
        return 0
    number = version[2:].split(":", 1)[0]
    return int(number) if number.isdigit() else 0


DECISION_KINDS = _DECISION_KINDS
LockTimeout = _LockTimeout
dumps = _dumps
model_type_seq = _model_type_seq
model_type_value = _model_type_value
profile_id = _profile_id

book_lock_attempts = _book_lock_attempts
book_package = _book_package
close_cancelled_glossary = _close_cancelled_glossary
finish_background = _finish_background
glossary_writable = _glossary_writable
known_etag = _known_etag
profile_version = _profile_version
submit = _submit
type_guess = _type_guess
under_book_lock = _under_book_lock
use_active_catalog = _use_active_catalog
versions = _versions
versions_for = _versions_for
worker_or_live_owner = _worker_or_live_owner
write_attempt = _write_attempt
