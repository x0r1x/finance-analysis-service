from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from datetime import UTC, datetime
from functools import partial

import anyio
from ulid import ULID

from finance_analysis.application import keys
from finance_analysis.application.acceptance import (
    Accepted,
    Freshness,
    serve,
)
from finance_analysis.application.analyses import (
    error_from_operation,
)
from finance_analysis.application.builds import (
    index_document,
    rebuild_reason,
)
from finance_analysis.application.metrics import (
    BUILDER_INCONSISTENT,
)
from finance_analysis.application.operations import (
    claim_load_terminal,
    is_terminal,
    stage_load_terminal,
)
from finance_analysis.application.operations import (
    operation_problem as _operation_problem,
)
from finance_analysis.application.project import (
    binding_evidence,
    project,
)
from finance_analysis.application.service.context import (
    LockTimeout,
    dumps,
)
from finance_analysis.application.service.loads.commits import (
    commit_derived,
    published_projection,
)
from finance_analysis.domain.book import (
    FAS_PROJECTION_VERSION,
    FAS_SCHEMA_VERSION,
    FAS_VERSION,
    Actor,
    BuilderRef,
    Head,
    NotModified,
    ReportNotReady,
    Summary,
    WorkbookSnapshot,
    build_key_for,
    publication_aligned,
    sha256_bytes,
    with_links,
)
from finance_analysis.domain.kernel import (
    AlreadyExists,
    BookBusy,
    BuilderUnstable,
    DependencyUnavailable,
    FasError,
    InvalidArgument,
    NotFound,
    PreconditionFailed,
    RequestInProgress,
    fold,
    sync_wait,
)
from finance_analysis.domain.kernel import job_id as check_job
from finance_analysis.domain.periods import PHASES, phase_targets

LOG = logging.getLogger("fas.service")

_LOAD_TERMINAL_RETRY_TIMEOUT_SEC = 5.0

_LOAD_TERMINAL_WRITE_DELAYS = (0, 0, 0.05, 0.1, 0.2, 0.4, 0.8, 1.6)


def _published_load_result(head: Head) -> dict:
    """Ключи снимка, который опубликовала эта загрузка.

    Повтор записи статуса использует тот же набор, даже если к этому моменту
    голова книги уже сменилась.
    """

    return {
        "build_key": head.build_key,
        "derive_key": head.derive_key,
        "state_seq": head.state_seq,
    }


def _load_failure(exc: BaseException) -> dict:
    return {"code": getattr(exc, "code", "failed"), "detail": str(exc)}


def _book_busy_error() -> dict:
    return _operation_problem(BookBusy("книга занята"))


async def _aligned_snapshot(self, job_id: str, etag: str) -> WorkbookSnapshot:
    for _ in range(3):
        context = await self.builder.context(job_id)
        if isinstance(context, ReportNotReady):
            continue
        links = await self.builder.graph(job_id)
        if isinstance(links, ReportNotReady):
            continue
        probed = await self.builder.head_summary(job_id, etag)
        if not isinstance(probed, NotModified):
            continue
        snapshot = with_links(context, links)
        if publication_aligned(snapshot):
            return snapshot
    BUILDER_INCONSISTENT.inc()
    LOG.warning(
        "builder_inconsistent",
        extra={"job_id": job_id, "reason": "context_graph_mismatch"},
    )
    raise BuilderUnstable("context.json и graph.json не согласованы")


async def load_consistent(self, job_id: str, *, known_etag: str | None):
    summary = await self.builder.summary(job_id, known_etag)
    if not isinstance(summary, Summary) or summary.status != "succeeded":
        return summary
    snapshot = await self._aligned_snapshot(job_id, summary.etag)
    return summary, snapshot


async def _claim_initial_build(store, job_id: str, build: str) -> bool:
    # An interrupted first load can leave an immutable manifest but no
    # head. Only the original claimant may issue the legacy path keys.
    key = keys.initial_binding_build_key(job_id)
    try:
        await store.put_if_absent(key, build.encode())
        return True
    except AlreadyExists:
        return await store.get(key) == build.encode()


async def _reserve_sources(store, key, meta, sources, manifest_key):
    # An existing manifest restores its own keys and cannot publish the
    # provisional matches. Reserve only for a new immutable projection.
    if await store.stat(manifest_key) is not None:
        return
    try:
        if meta is None:
            await store.put_if_absent(key, dumps(sources))
        else:
            await store.put_if_match(key, dumps(sources), meta.etag)
    except (AlreadyExists, PreconditionFailed) as exc:
        # A stale match must be recomputed against the winning intersection.
        raise BookBusy("изменились источники привязок") from exc


def _decision_targets(events: list[dict]) -> tuple[frozenset[str], set[str]]:
    """Separate row owners from axis/base targets stored in the same journal field."""
    rows, phases = set(), set()
    for event in fold(events).values():
        kind = event.get("type")
        target = event.get("binding_key") or event.get("target")
        if not target or target == "book":
            continue
        if kind == "phase.set":
            if event.get("value") in PHASES:
                phases.add(target)
        elif event.get("binding_key") or kind in {
            "sign.set",
            "unit.set",
            "concept.set",
            "concept.confirmed",
        }:
            rows.add(target)
    return frozenset(rows), phases


async def _previous_manifest(self, job_id, head):
    if not head:
        return None
    try:
        return await self.books.manifest(job_id, head.build_key)
    except NotFound:
        LOG.warning(
            "previous_manifest_missing",
            extra={"job_id": job_id, "build_key": head.build_key},
        )
        return None


async def _load_projection(
    self,
    job_id,
    head,
    build,
    derive,
    previous,
    previous_manifest,
    snapshot,
    summary,
    same_publication,
    ref,
    events,
    decision_keys,
    fence,
):
    manifest_key = keys.manifest_key(job_id, build)
    if await self.store.stat(manifest_key) is not None:
        return await published_projection(self, job_id, build)
    # A historical build can be pinned even after another build became head.
    if await self.store.stat(keys.build_index_key(job_id, build)) is not None or (
        await self.store.stat(keys.derived_done(job_id, build, derive)) is not None
    ):
        raise NotFound("утрачен манифест опубликованной сборки")
    attempt = str(ULID())
    previous_facts = (
        await self.books.dataset_rows(
            job_id,
            head,
            "fact_observation",
            columns=[
                "row_key",
                "axis_id",
                "period_id",
                "cell_id",
                "value_status",
                "value_raw",
            ],
        )
        if head and previous_manifest is not None and not same_publication
        else []
    )
    retired = frozenset(head.retired_binding_keys if head else ())

    initial = (
        head is None
        and not events
        and await _claim_initial_build(self.store, job_id, build)
    )
    evidence = binding_evidence(snapshot)
    source_key = keys.binding_sources_key(job_id)
    source_meta = await self.store.stat(source_key)
    original = json.loads(await self.store.get(source_key)) if source_meta else {}
    sources = original.copy()

    def _project():
        return project(
            snapshot,
            model_id=job_id,
            build=build,
            previous_rows=previous,
            previous_facts=previous_facts,
            previous_evidence=(previous_manifest or {}).get("binding_evidence"),
            current_evidence=evidence,
            initial_publication=initial,
            binding_sources=sources,
            same_publication=same_publication,
            retired_keys=retired,
            decision_keys=decision_keys,
        )

    tables, projection_warnings = await anyio.to_thread.run_sync(
        _project, limiter=self._cpu
    )
    previous_facts.clear()
    file_map = await self._write_attempt(job_id, build, attempt, tables)
    manifest = {
        "fas_schema_version": FAS_SCHEMA_VERSION,
        "fas_projection_version": FAS_PROJECTION_VERSION,
        "build_key": build,
        "builder_ref": ref.as_dict(),
        "attempt": attempt,
        "files": file_map,
        "builder_warnings": [str(item) for item in summary.warnings],
        "builder_counters": summary.counters,
        "warnings": projection_warnings,
        "binding_evidence": evidence,
        "loaded_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "loader_version": FAS_VERSION,
        "fence": fence,
    }
    # A failed derive can leave a reusable manifest without advancing head.
    # Commit the narrower source set first. A retry can only narrow it again.
    if sources != original:
        await _reserve_sources(
            self.store, source_key, source_meta, sources, manifest_key
        )
    try:
        await self.store.put_if_absent(manifest_key, dumps(manifest))
    except AlreadyExists:
        return await published_projection(self, job_id, build)
    return tables, manifest


async def perform_load(
    self,
    job_id: str,
    *,
    actor: Actor,
    fence: int,
    summary: Summary | None = None,
) -> Head:
    check_job(job_id)
    head, token = await self.books.read_head(job_id)
    if summary is None:
        known = None if head is None else await self._known_etag(job_id, head)
        loaded = await self.load_consistent(job_id, known_etag=known)
        if isinstance(loaded, NotModified):
            assert head is not None
            fresh = await self._fold_derived(job_id, head, token, fence)
            return fresh
        if not isinstance(loaded, tuple):
            if head is not None:
                return head
            raise NotFound("книга не загружена")
        summary, snapshot = loaded
    else:
        snapshot = await self._aligned_snapshot(job_id, summary.etag)
    build = build_key_for(job_id, summary.etag, FAS_PROJECTION_VERSION)
    if head and head.build_key == build:
        # A journal advance changes the derived state, never the base.
        await self.books.manifest(job_id, build)
        return await self._fold_derived(job_id, head, token, fence)
    events = await self.guard.read_all(job_id)
    versions = await self._versions_for(head, events, job_id)
    state_seq = int(events[-1]["seq"]) if events else (head.state_seq if head else 0)
    derive = versions.derive(state_seq)

    previous_manifest = await _previous_manifest(self, job_id, head)
    same_publication = (previous_manifest or {}).get("builder_ref", {}).get(
        "summary_etag"
    ) == summary.etag
    previous = (
        await self.books.dataset_rows(
            job_id,
            head,
            "dim_row",
            columns=[
                "sheet",
                "row_num",
                "label",
                "row_key",
                "binding_key",
                "block_id",
                "block_kind",
                "kind",
                "label_path_json",
                "line_code",
            ],
        )
        if head and previous_manifest is not None
        else []
    )
    decision_keys, phases = _decision_targets(events)
    ref = BuilderRef(
        job_id=job_id,
        summary_etag=summary.etag,
        context_schema_version=summary.context_schema_version,
        graph_schema_version=summary.graph_schema_version,
    )
    tables, manifest = await _load_projection(
        self,
        job_id,
        head,
        build,
        derive,
        previous,
        previous_manifest,
        snapshot,
        summary,
        same_publication,
        ref,
        events,
        decision_keys,
        fence,
    )
    reason = rebuild_reason(previous_manifest, ref, projection=FAS_PROJECTION_VERSION)
    index = index_document(
        build,
        manifest,
        previous=head.build_key if head else None,
        reason=reason,
        projection=FAS_PROJECTION_VERSION,
    )
    fresh_stats = index["stats"]
    fresh_stats["rows"] = len(tables["dim_row"])
    fresh_stats["periods"] = len(tables["dim_period"])
    fresh_stats["observations"] = len(tables["fact_observation"])
    with contextlib.suppress(AlreadyExists):
        await self.store.put_if_absent(
            keys.build_index_key(job_id, build), dumps(index)
        )
    versions_dict = await self._versions_dict(versions)
    derived = await self._derive(
        job_id,
        tables,
        state_seq=state_seq,
        derive=derive,
        versions=versions_dict,
        events=events,
        facts=tables.get("fact_observation"),
        links=tables.get("graph_links"),
    )
    d_attempt = str(ULID())
    d_files = await self.guard.persist_derived(
        job_id=job_id,
        build=build,
        derive=derive,
        attempt=d_attempt,
        tables=derived,
        parquet=self.parquet,
        row_keys=frozenset(row["row_key"] for row in tables["dim_row"]),
    )
    done = {
        "derive_key": derive,
        "state_seq": state_seq,
        "attempt": d_attempt,
        "files": d_files,
    }
    await commit_derived(self, job_id, build, done, manifest=manifest)
    await self.glossary.note_bindings(job_id, derived["bindings"])
    # Build-scoped issuance prevents key reuse after rollback or a
    # failed publication. Keep only recent departures and missing targets.
    active = {row["binding_key"] for row in tables["dim_row"]}
    departed = {row["binding_key"] for row in previous} - active
    phases.difference_update(phase_targets(tables["dim_period"], events))
    body = {
        "retired_binding_keys": sorted(departed | (decision_keys - active)),
        "binding_review": sorted((decision_keys - active) | phases),
        "build_key": build,
        "state_seq": state_seq,
        "derive_key": derive,
        "versions": versions_dict,
        "mdl_version": "1",
        "fence": fence,
    }
    try:
        await self._publish_head(job_id, body, token, fence)
    except PreconditionFailed:
        fresh, _token = await self.books.read_head(job_id)
        if fresh is None or fresh.build_key != build:
            raise
        return fresh
    fresh, _token = await self.books.read_head(job_id)
    assert fresh is not None
    return fresh


async def ensure(
    self,
    job_id: str,
    actor: Actor,
    *,
    wait_sec: float,
    prefer_async: bool = False,
    coalesce_preparation: bool = False,
) -> Head | Accepted | Freshness:
    if self.draining:
        raise DependencyUnavailable("сервис завершает работу")
    check_job(job_id)
    if prefer_async:
        return await self._defer_load(job_id, actor)
    head, _token = await self.books.read_head(job_id)
    known = None if head is None else await self._known_etag(job_id, head)
    try:
        probe = await self.builder.summary(job_id, known)
    except DependencyUnavailable:
        return Freshness(head)
    if isinstance(probe, NotModified) and head is not None:
        derive = await self._current_derive(job_id, head)
        if derive == head.derive_key:
            return head
        target = ["rederive", head.build_key, head.state_seq, derive]
        prepare = partial(self._rederive_under_lock, job_id)
    elif (
        isinstance(probe, ReportNotReady)
        or not isinstance(probe, Summary)
        or probe.status != "succeeded"
    ):
        return Freshness(head)
    else:
        target = [
            "load",
            head.build_key if head else None,
            head.state_seq if head else None,
            head.derive_key if head else None,
            probe.etag,
        ]
        prepare = partial(self._load_under_lock, job_id, actor, probe)
    if coalesce_preparation:
        return await self._prepare_coalesced(job_id, actor, target, prepare, wait_sec)
    return await self._wait_preparation(job_id, actor, self.spawn(prepare()), wait_sec)


async def _prepare_coalesced(
    self,
    job_id: str,
    actor: Actor,
    target: list,
    prepare,
    wait_sec: float,
) -> Head | Accepted:
    # Keep operation IDs within the caller scope. The version floor is
    # checked by each caller after preparation, not shared by the flight.
    scope = [job_id, actor.user_id, actor.client_id, target]
    flight = "prepare:" + sha256_bytes(
        json.dumps(scope, separators=(",", ":")).encode()
    )
    pending_key = f"fas:{flight}:pending"

    async def claim():
        # The lock protects only choosing/publishing an operation ID.
        async with self.support.lock(f"prepare:{job_id}", self.settings.lock_ttl_ms):
            active = await self._prepared_operation(pending_key, job_id, actor)
            if active is not None:
                return active
            op = await self.ops.create_op("book.load", job_id, actor, {})
            try:
                await self.support.cache_set(
                    pending_key,
                    op["id"].encode(),
                    self.settings.idempotency_ttl,
                )
            except DependencyUnavailable as exc:
                await self.ops.finish_op(
                    op["id"], "failed", error=_operation_problem(exc)
                )
                raise
            self.spawn(self._finish_preparation(op["id"], prepare))
            return op

    # A request deadline must not interrupt registration after the pointer
    # became visible but before the actual preparation was started.
    active = await asyncio.shield(self.spawn(claim(), log_failure=False))
    if isinstance(active, Head):
        return active

    current = await self.ops.wait_op(active["id"], int(sync_wait(wait_sec) * 1000))
    if current["status"] == "failed":
        raise error_from_operation(current.get("error") or {})
    if current["status"] == "succeeded":
        head, _ = await self.books.read_head(job_id)
        if head is not None:
            return head
    return Accepted(current)


async def _prepared_operation(
    self, key: str, job_id: str, actor: Actor
) -> dict | Head | None:
    raw = await self.support.cache_get(key)
    if not raw:
        return None
    try:
        op = await self.ops.get_op(raw.decode())
    except NotFound:
        return None
    owner = op.get("actor") or {}
    if (
        op["kind"] != "book.load"
        or op["job_id"] != job_id
        or owner.get("user_id") != actor.user_id
        or owner.get("client_id") != actor.client_id
    ):
        return None
    if not is_terminal(op["status"]):
        return op
    if op["status"] == "succeeded":
        # The current request may have read the previous head while the
        # shared load was finishing. Reuse publication, not its old ID.
        head, _ = await self.books.read_head(job_id)
        if head is not None and head.build_key == (op.get("result") or {}).get(
            "build_key"
        ):
            return head
    return None


async def _finish_preparation(self, op_id: str, prepare) -> None:
    try:
        head = await prepare()
    except LockTimeout:
        await self._complete_load_op(op_id, "failed", error=_book_busy_error())
    except Exception as exc:  # noqa: BLE001 — операция должна сохранить ошибку фоновой подготовки
        await self._complete_load_op(op_id, "failed", error=_operation_problem(exc))
    else:
        await self._complete_load_op(
            op_id, "succeeded", result=_published_load_result(head)
        )


async def _wait_preparation(
    self,
    job_id: str,
    actor: Actor,
    task: asyncio.Task,
    wait_sec: float,
) -> Head | Accepted:
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=sync_wait(wait_sec))
    except LockTimeout:
        return await self._defer_load(job_id, actor)
    except TimeoutError:
        if not task.done():
            op = await self.ops.create_op("book.load", job_id, actor, {})
            self.spawn(self._attach(task, op["id"]))
            return Accepted(op)
        if task.cancelled():
            raise
        exc = task.exception()
        if exc is not None:
            raise exc from None
        return task.result()


async def _load_under_lock(self, job_id: str, actor: Actor, probe: Summary | None):
    async def work(fence):
        return await self.perform_load(
            job_id, actor=actor, fence=fence.fence, summary=probe
        )

    return await self._under_book_lock(job_id, work)


async def _attach(self, task: asyncio.Task, op_id: str) -> None:
    try:
        head = await task
    except LockTimeout:
        await self._complete_load_op(op_id, "failed", error=_book_busy_error())
        return
    except Exception as exc:  # noqa: BLE001 — ошибка загрузки не есть ошибка записи её статуса
        await self._complete_load_op(op_id, "failed", error=_load_failure(exc))
        return
    await self._complete_load_op(
        op_id, "succeeded", result=_published_load_result(head)
    )


async def _defer_load(self, job_id: str, actor: Actor) -> Accepted:
    op = await self.ops.create_op("book.load", job_id, actor, {})

    async def _run() -> None:
        try:
            head = await self._load_under_lock(job_id, actor, None)
        except LockTimeout:
            await self._complete_load_op(op["id"], "failed", error=_book_busy_error())
            return
        except Exception as exc:  # noqa: BLE001 — ошибка загрузки не есть ошибка записи её статуса
            await self._complete_load_op(op["id"], "failed", error=_load_failure(exc))
            return
        await self._complete_load_op(
            op["id"], "succeeded", result=_published_load_result(head)
        )

    self.spawn(_run())
    return Accepted(op)


async def _complete_load_op(self, op_id: str, status: str, **fields) -> dict | None:
    """Save a finished load; reconciliation never repeats the load itself."""

    staged = None
    durable = False
    try:
        # Preserve the storage client's own timeouts for the original two writes.
        # Only the extra recovery phase has a separate wall-clock budget.
        async with asyncio.timeout(None) as retry_budget:
            for attempt, delay in enumerate(_LOAD_TERMINAL_WRITE_DELAYS):
                if attempt == 2:
                    if durable:
                        # A watcher can already recover from object storage.
                        break
                    retry_budget.reschedule(
                        asyncio.get_running_loop().time()
                        + _LOAD_TERMINAL_RETRY_TIMEOUT_SEC
                    )
                if delay:
                    await asyncio.sleep(delay)
                try:
                    current = await self.ops.get_op(op_id)
                    if is_terminal(current["status"]):
                        await self._wake_operation(op_id, current["status"])
                        return current
                    owner = current.get("owner")
                    if (
                        owner
                        and owner != self.ops.instance_id
                        and await self.support.cache_get(f"fas:api:{owner}")
                    ):
                        return current
                    if staged is None:
                        try:
                            staged = await stage_load_terminal(
                                self.store, op_id, status, **fields
                            )
                        except (FasError, OSError, ValueError, TypeError):
                            # Staging failure does not preclude sealing the same outcome.
                            LOG.warning(
                                "не удалось отложить исход загрузки %s",
                                op_id,
                                exc_info=True,
                            )
                        else:
                            durable = staged is not None
                    terminal = await claim_load_terminal(
                        self.store,
                        op_id,
                        **(
                            staged
                            if staged is not None
                            else {"status": status, **fields}
                        ),
                    )
                    if terminal is None or terminal["status"] != status:
                        return await self.ops.get_op(op_id)
                    durable = True
                    return await self.ops.finish_op(op_id, **terminal)
                except (
                    Exception
                ):  # an unsuccessful write or lost ACK is not a new load outcome
                    LOG.warning(
                        "не удалось сохранить статус загрузки %s", op_id, exc_info=True
                    )
    except TimeoutError:
        job_id = None
        try:
            job_id = (await self.ops.get_op(op_id)).get("job_id")
        except Exception:  # noqa: BLE001 — статус уже не записан, id операции достаточно
            job_id = None
        LOG.error(
            "load_status_write_timeout",
            extra={"op_id": op_id, "job_id": job_id, "status": status},
        )
    return None


async def _wake_operation(self, op_id: str, status: str) -> None:
    try:
        await self.support.publish(f"fas:op:{op_id}", status)
    except Exception:  # журнал уже содержит терминал, сигнал только будит подписчика
        LOG.warning("не удалось опубликовать статус загрузки %s", op_id, exc_info=True)


async def ensure_for_read(
    self,
    job_id: str,
    actor: Actor,
    *,
    wait_sec: float,
    min_state_seq: int | None = None,
    latest_if_builder_unavailable: bool = False,
) -> Head | Accepted | Freshness:
    if min_state_seq is not None and (
        type(min_state_seq) is not int or min_state_seq < 0
    ):
        raise InvalidArgument("min_state_seq должен быть целым неотрицательным числом")
    ensured = await self.ensure(
        job_id, actor, wait_sec=wait_sec, coalesce_preparation=True
    )
    floor = min_state_seq
    if isinstance(ensured, Accepted):
        if floor is None:
            return ensured
        head, fresh = None, False
    else:
        head, fresh = serve(ensured)
    if fresh and head is not None and latest_if_builder_unavailable:
        # Builder freshness is independent of publication of local decisions.
        floor = max(floor or 0, await self.guard.last_seq(job_id))
    if floor is not None and (head is None or head.state_seq < floor):
        # Publication may have won a race with the first _head read.
        head, _token = await self.books.read_head(job_id)
        if head is None or head.state_seq < floor:
            raise RequestInProgress(
                "опубликованная версия книги ещё не включает запрошенные решения",
                extra={
                    "min_state_seq": floor,
                    "state_seq": head.state_seq if head else None,
                },
            )
        if isinstance(ensured, Accepted):
            # A decision floor does not validate the file projection. Do
            # not cache the load as an accepted analysis under this key.
            raise RequestInProgress(
                "обновлённая версия файла ещё загружается",
                extra={"min_state_seq": floor, "state_seq": head.state_seq},
            )
        return Freshness(head) if fresh else head
    return ensured


aligned_snapshot = _aligned_snapshot
attach = _attach
complete_load_op = _complete_load_op
defer_load = _defer_load
finish_preparation = _finish_preparation
load_under_lock = _load_under_lock
prepare_coalesced = _prepare_coalesced
prepared_operation = _prepared_operation
wait_preparation = _wait_preparation
wake_operation = _wake_operation
