"""Чтение книги: голова, манифест, маркер _done и строки наборов.

Семантические наборы и coverage читаются только из _done, даже если манифест сборки называет тот же файл.
Нет coverage.parquet в маркере — ключа coverage в paths нет, путь из манифеста сборки не подставляется.
"""

from __future__ import annotations

import json
from typing import Protocol

from finance_analysis.application import keys
from finance_analysis.application.acceptance import (
    Accepted,
    Freshness,
    serve,
)
from finance_analysis.application.ports import ParquetPort
from finance_analysis.domain.book import Actor, Head
from finance_analysis.domain.kernel import NotFound
from finance_analysis.domain.periods import package_of
from finance_analysis.settings import Settings

PINNED_DATASETS = frozenset({"bindings", "period_semantics", "row_semantics"})
_COVERAGE = "coverage"


class BookStore(Protocol):
    async def get(self, key: str) -> bytes: ...

    async def stat(self, key: str): ...

    def physical(self, key: str) -> str: ...


class GlossaryDocument(Protocol):
    async def document(self, version: str) -> dict: ...


class BookRead(Protocol):
    async def read_head(self, job_id: str) -> tuple[Head | None, str | None]: ...

    async def manifest(self, job_id: str, build: str) -> dict: ...

    async def done(self, job_id: str, build: str, derive: str) -> dict: ...

    def paths(
        self, job_id: str, build: str, manifest: dict, done: dict
    ) -> dict[str, str]: ...

    async def pin(self, job_id: str, head: Head) -> dict: ...

    async def dataset_rows(
        self, job_id: str, head: Head, dataset: str, *, columns: list[str] | None = None
    ) -> list[dict]: ...

    async def package_for(self, version: str): ...

    async def head_ready(
        self, job_id: str, actor: Actor, wait_sec: float
    ) -> Head | Accepted: ...

    async def served(
        self, job_id: str, actor: Actor, wait_sec: float
    ) -> Accepted | tuple[Head | None, bool]: ...


class BookReader:
    def __init__(
        self,
        store: BookStore,
        parquet: ParquetPort,
        glossary: GlossaryDocument,
        catalog,
        *,
        ensure,
        settings: Settings,
    ) -> None:
        self._store = store
        self._parquet = parquet
        self._glossary = glossary
        self._catalog = catalog
        self._ensure = ensure
        self._settings = settings

    async def read_head(self, job_id: str) -> tuple[Head | None, str | None]:
        key = keys.head_key(job_id)
        meta = await self._store.stat(key)
        if meta is None:
            return None, None
        payload = json.loads(await self._store.get(key))
        head = Head(
            build_key=payload["build_key"],
            state_seq=int(payload.get("state_seq") or 0),
            derive_key=payload["derive_key"],
            versions=payload.get("versions") or {},
            mdl_version=str(payload.get("mdl_version") or "1"),
            fence=int(payload.get("fence") or 0),
            token=meta.etag,
            next_binding_occurrence=int(payload.get("next_binding_occurrence", 0)),
            retired_binding_keys=tuple(payload.get("retired_binding_keys", ())),
            binding_review=tuple(payload.get("binding_review", ())),
        )
        return head, meta.etag

    async def manifest(self, job_id: str, build: str) -> dict:
        manifest = json.loads(await self._store.get(keys.manifest_key(job_id, build)))
        # The immutable manifest predates decisions submitted on later builds.
        # Missing targets belong to the current activation of the build.
        head, _ = await self.read_head(job_id)
        if head and head.build_key == build and head.binding_review:
            warnings = manifest.setdefault("warnings", [])
            known = {
                w["params"]["binding_key"]
                for w in warnings
                if w.get("code") == "binding_review_required"
            }
            for key in head.binding_review:
                if key in known:
                    continue
                warning = {
                    "code": "binding_review_required",
                    "params": {"binding_key": key},
                }
                warnings.append(warning)
        return manifest

    async def done(self, job_id: str, build: str, derive: str) -> dict:
        return json.loads(
            await self._store.get(keys.derived_done(job_id, build, derive))
        )

    def paths(
        self, job_id: str, build: str, manifest: dict, done: dict
    ) -> dict[str, str]:
        files_manifest = manifest.get("files") or {}
        files_done = done.get("files") or {}
        wanted = {
            "fact_observation": _rel(files_manifest, "fact_observation.parquet"),
            "dim_row": _rel(files_manifest, "dim_row.parquet"),
            "dim_period": _rel(files_manifest, "dim_period.parquet"),
            "bindings": _rel(files_done, "bindings.parquet"),
            "row_semantics": _rel(files_done, "row_semantics.parquet"),
            "period_semantics": _rel(files_done, "period_semantics.parquet"),
        }
        coverage = next(
            (rel for rel in files_done if rel.endswith("coverage.parquet")), None
        )
        if coverage is not None:
            wanted["coverage"] = coverage
        return {
            name: self._store.physical(f"books/{job_id}/{build}/{rel}")
            for name, rel in wanted.items()
        }

    async def pin(self, job_id: str, head: Head) -> dict:
        manifest = await self.manifest(job_id, head.build_key)
        done = await self.done(job_id, head.build_key, head.derive_key)
        return {
            "build_key": head.build_key,
            "derive_key": head.derive_key,
            "head": head.as_dict(),
            "paths": self.paths(job_id, head.build_key, manifest, done),
            "manifest": manifest,
        }

    async def dataset_rows(
        self, job_id: str, head: Head, dataset: str, *, columns: list[str] | None = None
    ) -> list[dict]:
        suffix = f"{dataset}.parquet"
        if (
            dataset in keys.PROJECTION
            and dataset not in PINNED_DATASETS
            and dataset != _COVERAGE
        ):
            files = (await self.manifest(job_id, head.build_key)).get("files") or {}
        else:
            files = (await self.done(job_id, head.build_key, head.derive_key)).get(
                "files"
            ) or {}
        rel = next(
            item
            for item in files
            if str(item).endswith("/" + suffix) or str(item).endswith(suffix)
        )
        raw = await self._store.get(f"books/{job_id}/{head.build_key}/{rel}")
        if columns is not None:
            return await self._parquet.read(raw, columns=columns)
        return await self._parquet.read(raw)

    async def package_for(self, version: str):
        if not version or version == "none" or not str(version).startswith("g-"):
            return self._catalog
        try:
            return package_of(await self._glossary.document(version))
        except NotFound:
            return self._catalog

    async def head_ready(
        self, job_id: str, actor: Actor, wait_sec: float
    ) -> Head | Accepted:
        ensured = await self._ensure(
            job_id, actor, wait_sec=min(wait_sec, self._settings.load_sync_sec)
        )
        if isinstance(ensured, Accepted):
            return ensured
        head = ensured.head if isinstance(ensured, Freshness) else ensured
        if head is None:
            raise NotFound("книга не загружена")
        return head

    async def served(
        self, job_id: str, actor: Actor, wait_sec: float
    ) -> Accepted | tuple[Head | None, bool]:
        ensured = await self._ensure(
            job_id, actor, wait_sec=min(wait_sec, self._settings.load_sync_sec)
        )
        if isinstance(ensured, Accepted):
            return ensured
        return serve(ensured)


def _rel(files: dict, suffix: str) -> str:
    return next(rel for rel in files if rel.endswith(suffix))
