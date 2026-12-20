"""Wren MDL на книгу, RLAC и пул движков (§7, §4.13.3)."""

from __future__ import annotations

import asyncio
import base64
import functools
import json
import logging
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from importlib.resources import files

import anyio
import pyarrow as pa
from wren.config import WrenConfig
from wren.engine import WrenEngine
from wren.model.data_source import DataSource

from finance_analysis.domain.kernel import BookBusy, InvalidArgument
from finance_analysis.domain.kernel import job_id as check_job
from finance_analysis.settings import Settings

LOG = logging.getLogger("fas.wren")
_COLD_START_WARN_SEC = 2.0


def _q(path: str) -> str:
    return path.replace("'", "''")


@functools.lru_cache(maxsize=1)
def _series_ref_template() -> str:
    return (
        files("finance_analysis.adapters.wren")
        .joinpath("sql", "series_ref.sql")
        .read_text(encoding="utf-8")
    )


@functools.lru_cache(maxsize=1)
def _mdl_template() -> str:
    return (
        files("finance_analysis.adapters.wren")
        .joinpath("mdl", "series_mdl.json")
        .read_text(encoding="utf-8")
    )


def series_ref_sql(paths: dict[str, str]) -> str:
    return (
        _series_ref_template()
        .removesuffix("\n")
        .format(
            fact=_q(paths["fact_observation"]),
            dim_row=_q(paths["dim_row"]),
            dim_period=_q(paths["dim_period"]),
            bindings=_q(paths["bindings"]),
            row_sem=_q(paths["row_semantics"]),
            period_sem=_q(paths["period_semantics"]),
        )
    )


def build_mdl(job_id: str, paths: dict[str, str]) -> dict:
    checked = check_job(job_id)
    for name, path in paths.items():
        if checked not in path:
            raise InvalidArgument(f"путь {name} не принадлежит книге")
    mdl = json.loads(_mdl_template())
    mdl["models"][0]["refSql"] = series_ref_sql(paths)
    return mdl


def _source(settings: Settings):
    if settings.wren_source == "local_file":
        return DataSource.local_file, {
            "url": settings.fas_data_dir,
            "format": "parquet",
        }
    if settings.wren_source == "minio_file":
        endpoint = settings.fas_s3_endpoint or ""
        endpoint = endpoint.removeprefix("http://").removeprefix("https://").rstrip("/")
        return DataSource.minio_file, {
            "url": "/",
            "format": "parquet",
            "endpoint": endpoint,
            "ssl_enabled": settings.fas_s3_ssl,
            "bucket": settings.fas_s3_bucket,
            "access_key": settings.fas_s3_access_key,
            "secret_key": settings.fas_s3_secret_key,
        }
    return DataSource.s3_file, {
        "url": "/",
        "format": "parquet",
        "bucket": settings.fas_s3_bucket,
        "region": settings.fas_s3_region,
        "access_key": settings.fas_s3_access_key,
        "secret_key": settings.fas_s3_secret_key,
    }


class EngineStartInterrupted(Exception):
    """Создание движка прервано. Ожидающие запросы могут повторить попытку."""


def _apply_limits(engine: WrenEngine, settings: Settings) -> dict:
    connector = engine._get_connector()
    connection = connector.connection
    connection.execute(f"SET memory_limit='{int(settings.wren_duckdb_memory_mb)}MB'")
    connection.execute(f"SET threads={int(settings.wren_duckdb_threads)}")
    for statement in (
        "SET enable_http_metadata_cache=true",
        "SET parquet_metadata_cache=true",
    ):
        with suppress(Exception):  # необязательный SET не должен ронять пул
            connection.execute(statement)
    row = connection.execute(
        "SELECT current_setting('memory_limit'), current_setting('threads')"
    ).fetchone()
    return {"memory_limit": row[0], "threads": int(row[1]), "set_ok": True}


@dataclass
class _Slot:
    engine: WrenEngine
    mdl_json: str
    refs: int = 0
    waiters: int = 0
    last_used: float = field(default_factory=time.monotonic)
    limits: dict = field(default_factory=dict)
    sem: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(1))


def _choose_slot(slots, settings):
    chosen = None
    for slot in slots:
        if slot.waiters < settings.wren_engine_queue_max:
            chosen = slot
            break
    if chosen is None and slots and len(slots) < settings.wren_engines_per_book:
        if slots[0].waiters >= settings.wren_hot_queue:
            return None
        LOG.warning("wren_book_busy", extra={"reason": "engine_queue_full"})
        raise BookBusy("очередь движка переполнена", extra={"retry_after": 1})
    if chosen is None and slots:
        LOG.warning("wren_book_busy", extra={"reason": "engine_queue_full"})
        raise BookBusy("очередь движка переполнена", extra={"retry_after": 1})
    return chosen


class EnginePool:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._slots: dict[tuple, list[_Slot]] = {}
        self._inflight: dict[tuple, asyncio.Future] = {}
        self._guard = asyncio.Lock()
        self.cold_starts: list[float] = []

    def _live(self) -> list[tuple[tuple, _Slot]]:
        return [(key, slot) for key, slots in self._slots.items() for slot in slots]

    async def _evict_if_needed(self) -> None:
        live = self._live()
        if len(live) < self.settings.engine_pool_size:
            return
        now = time.monotonic()
        idle = [
            (key, slot)
            for key, slot in live
            if slot.refs == 0 and slot.waiters == 0 and now - slot.last_used >= 0
        ]
        idle.sort(key=lambda item: item[1].last_used)
        while len(self._live()) >= self.settings.engine_pool_size and idle:
            key, slot = idle.pop(0)
            if slot.refs or slot.waiters:
                continue
            self._slots[key].remove(slot)
            if not self._slots[key]:
                del self._slots[key]
            await anyio.to_thread.run_sync(slot.engine.close)

    def _note_cold_start(self, cold: float) -> None:
        self.cold_starts.append(cold)
        if cold >= _COLD_START_WARN_SEC:
            LOG.warning("wren_cold_start", extra={"latency_ms": int(cold * 1000)})

    async def lease(self, key: tuple, factory):
        async with self._guard:
            slots = self._slots.get(key, [])
            chosen = _choose_slot(slots, self.settings)
            if chosen is None:
                await self._evict_if_needed()
                future = self._inflight.get(key)
                if future is None:
                    future = asyncio.get_running_loop().create_future()
                    self._inflight[key] = future
                    created_here = True
                else:
                    created_here = False
            else:
                created_here = False
                future = None
        if chosen is None:
            if created_here:
                started = time.perf_counter()
                try:
                    slot = await factory()
                    slot.last_used = time.monotonic()
                    async with self._guard:
                        self._slots.setdefault(key, []).append(slot)
                        self._inflight.pop(key, None)
                        if future is not None and not future.done():
                            future.set_result(slot)
                    self._note_cold_start(time.perf_counter() - started)
                    chosen = slot
                except BaseException as exc:
                    task = asyncio.current_task()
                    paused = 0
                    if task is not None:
                        while task.cancelling():
                            task.uncancel()
                            paused += 1
                    try:
                        async with self._guard:
                            self._inflight.pop(key, None)
                            if future is not None and not future.done():
                                err = (
                                    exc
                                    if isinstance(exc, Exception)
                                    else EngineStartInterrupted()
                                )
                                future.set_exception(err)
                                future.exception()
                    finally:
                        if task is not None:
                            for _ in range(paused):
                                task.cancel()
                    raise
            else:
                assert future is not None
                chosen = await asyncio.shield(future)
        chosen.waiters += 1
        acquired = False
        try:
            await chosen.sem.acquire()
            acquired = True
            chosen.refs += 1
        except BaseException:
            if acquired:
                chosen.sem.release()
            raise
        finally:
            chosen.waiters -= 1

        @asynccontextmanager
        async def _cm():
            try:
                yield chosen
            finally:
                chosen.refs -= 1
                chosen.last_used = time.monotonic()
                chosen.sem.release()

        return _cm()


class WrenQuery:
    def __init__(
        self, settings: Settings, limiter: anyio.CapacityLimiter | None = None
    ) -> None:
        self.settings = settings
        self.pool = EnginePool(settings)
        self._limiter = limiter or anyio.CapacityLimiter(settings.wren_threads)
        self._source_name, self._source_info = _source(settings)
        self.limit_notes: dict = {}

    def mdl_for(self, job_id: str, head: dict, paths: dict[str, str]) -> dict:
        del head
        return build_mdl(job_id, paths)

    async def _create(self, job_id: str, paths: dict[str, str]) -> _Slot:
        mdl = build_mdl(job_id, paths)
        encoded = base64.b64encode(json.dumps(mdl).encode()).decode()
        source_name = self._source_name
        info = self._source_info

        def _build() -> WrenEngine:
            return WrenEngine(
                encoded,
                source_name,
                info,
                config=WrenConfig(strict_mode=True),
            )

        engine = await anyio.to_thread.run_sync(_build, limiter=self._limiter)
        try:
            notes = await anyio.to_thread.run_sync(
                lambda: _apply_limits(engine, self.settings)
            )
        except Exception:
            await anyio.to_thread.run_sync(engine.close)
            raise
        self.limit_notes = notes
        return _Slot(engine=engine, mdl_json=json.dumps(mdl), limits=notes)

    async def sql(
        self, job_id: str, sql: str, limit: int = 5000, pin: dict | None = None
    ) -> pa.Table:
        checked = check_job(job_id)
        if not pin or "paths" not in pin:
            raise InvalidArgument("запрос без закреплённой книги не планируется")
        key = (checked, pin.get("build_key"), pin.get("derive_key"))

        async def factory() -> _Slot:
            return await self._create(checked, pin["paths"])

        async with await self.pool.lease(key, factory) as slot:

            def _run() -> pa.Table:
                return slot.engine.query(
                    sql,
                    limit=limit,
                    properties={"session_model_id": f"'{checked}'"},
                )

            try:
                return await anyio.to_thread.run_sync(_run, limiter=self._limiter)
            except Exception:
                LOG.warning(
                    "wren_engine_error",
                    extra={"job_id": job_id, "reason": "engine_error"},
                    exc_info=True,
                )
                raise

    async def cube(self, job_id: str, query: dict, pin: dict | None = None) -> pa.Table:
        if not pin or "paths" not in pin:
            raise InvalidArgument("запрос без закреплённой книги не планируется")
        mdl = build_mdl(job_id, pin["paths"])
        from wren_core import cube_query_to_sql

        sql = cube_query_to_sql(json.dumps(query), json.dumps(mdl))
        return await self.sql(job_id, sql, pin=pin)
