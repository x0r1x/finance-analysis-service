"""Порты hexagonal (§4.14.2). Все методы асинхронные."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import pyarrow as pa

from finance_analysis.domain.book import (
    Actor,
    Changed,
    GraphLink,
    NotModified,
    ReportNotReady,
    Summary,
    WorkbookSnapshot,
)
from finance_analysis.domain.kernel import Deadline


@dataclass(frozen=True)
class ObjMeta:
    key: str
    size: int
    etag: str | None
    mtime: datetime | None


@dataclass(frozen=True)
class Fence:
    token: str
    fence: int


class ObjectStorePort(Protocol):
    url: str
    backend: str
    conditional_writes: str

    async def get(self, key: str) -> bytes: ...

    async def stat(self, key: str) -> ObjMeta | None: ...

    async def put(self, key: str, data: bytes) -> ObjMeta: ...

    async def put_if_absent(self, key: str, data: bytes) -> ObjMeta: ...

    async def put_if_match(self, key: str, data: bytes, token: str) -> ObjMeta: ...

    async def list(self, prefix: str) -> AsyncIterator[ObjMeta]: ...

    async def delete_prefix(self, prefix: str) -> int: ...

    async def selftest(self) -> None: ...


class ParquetPort(Protocol):
    async def write(
        self, dataset: str, rows: list[dict], *, build_key: str
    ) -> tuple[bytes, int]: ...

    async def read(
        self, payload: bytes, *, columns: list[str] | None = None
    ) -> list[dict]: ...

    async def schema_tag(self, dataset: str) -> str: ...


class BuilderPort(Protocol):
    async def summary(
        self, job_id: str, etag: str | None
    ) -> Summary | NotModified | ReportNotReady: ...

    async def head_summary(
        self, job_id: str, etag: str
    ) -> NotModified | Changed | ReportNotReady: ...

    async def context(self, job_id: str) -> WorkbookSnapshot | ReportNotReady: ...

    async def graph(self, job_id: str) -> tuple[GraphLink, ...] | ReportNotReady: ...

    async def trace(
        self, job_id: str, origin: str, *, direction: str, depth: int
    ) -> dict | ReportNotReady: ...

    async def breaker_state(self) -> str: ...


class SemanticQueryPort(Protocol):
    async def sql(
        self, job_id: str, sql: str, limit: int = 5000, pin: dict | None = None
    ) -> pa.Table: ...

    async def cube(
        self, job_id: str, query: dict, pin: dict | None = None
    ) -> pa.Table: ...

    async def mdl_for(self, job_id: str, head: dict, paths: dict[str, str]) -> dict: ...


class CachePort(Protocol):
    async def get(self, key: str) -> bytes | None: ...

    async def set(self, key: str, value: bytes, ttl: int) -> None: ...

    async def delete(self, key: str) -> None: ...


class LockPort(Protocol):
    async def lock(
        self, name: str, ttl_ms: int
    ) -> AbstractAsyncContextManager[Fence]: ...

    async def held(self, name: str) -> bool: ...


class JobQueuePort(Protocol):
    async def submit(
        self, kind: str, payload: dict, *, queue: str, actor: Actor
    ) -> dict: ...


class OperationPort(Protocol):
    instance_id: str

    async def create_op(
        self, kind: str, job_id: str | None, actor: Actor, payload: dict
    ) -> dict: ...

    async def get_op(self, op_id: str) -> dict: ...

    async def finish_op(self, op_id: str, status: str, **fields) -> dict: ...

    async def wait_op(self, op_id: str, wait_ms: int) -> dict: ...

    async def cancel_op(self, op_id: str, actor: Actor) -> dict: ...

    async def list_ops(
        self, *, kind: str | None, job_id: str | None, status: str | None
    ) -> list[dict]: ...

    async def progress_op(self, op_id: str, stage: str) -> None: ...

    async def beat(self, op_id: str, stop: asyncio.Event) -> None: ...


# --- модели (§10.3) и векторы (§10.4). Отказ стадии — ModelDegraded, анализ не падает. ---


class EmbedPort(Protocol):
    model: str

    async def breaker_state(self) -> str: ...

    async def embed(
        self, texts: list[str], *, deadline: Deadline
    ) -> list[list[float]]: ...


class RerankPort(Protocol):
    model: str

    async def breaker_state(self) -> str: ...

    async def rerank(
        self, query: str, documents: list[str], *, deadline: Deadline, top_n: int
    ) -> list[tuple[int, float]]: ...


BeforeSend = Callable[[], Awaitable[None]]


class ChoiceModelPort(Protocol):
    model: str

    async def breaker_state(self) -> str: ...

    async def choose(
        self, state: str, questions: dict, *, deadline: Deadline
    ) -> dict[str, dict]: ...

    async def choose_for_mapping(
        self,
        state: str,
        questions: dict,
        *,
        deadline: Deadline,
        reserve: BeforeSend,
    ) -> dict[str, dict]:
        """Дождаться слота в пределах deadline, затем вызвать reserve перед отправкой."""
        ...


class LlmPort(Protocol):
    model: str

    async def breaker_state(self) -> str: ...

    async def complete(
        self, messages: list[dict], *, deadline: Deadline, max_tokens: int = 800
    ) -> str: ...


class VectorIndexPort(Protocol):
    async def replace(
        self, vectors: list[list[float]], payloads: list[dict]
    ) -> None: ...

    async def search(
        self, vectors: list[list[float]], k: int
    ) -> list[list[tuple[float, dict]]]: ...

    async def size(self) -> int: ...


class ClusterPort(Protocol):
    async def cluster(
        self, vectors: list[list[float]], *, min_cluster_size: int
    ) -> list[int]: ...


@dataclass
class Models:
    """Серверы моделей, каких нет — None; конвейер деградирует до lexical + structure + numeric."""

    embed: EmbedPort | None = None
    rerank: RerankPort | None = None
    clm: ChoiceModelPort | None = None
    llm: LlmPort | None = None

    async def breaker_states(self) -> dict[str, str]:
        out = {}
        for name in ("embed", "rerank", "clm", "llm"):
            client = getattr(self, name)
            out[name] = "absent" if client is None else await client.breaker_state()
        return out
