from __future__ import annotations

import asyncio
import logging

import anyio
from ulid import ULID

from finance_analysis.application import keys
from finance_analysis.application.project import (
    attach_graph_links,
    derive_rows,
    prepare_rows,
)
from finance_analysis.application.service.context import (
    dumps,
    model_type_seq,
    profile_id,
)
from finance_analysis.application.service.loads.commits import (
    commit_derived,
    published_projection,
)
from finance_analysis.domain.book import (
    FAS_PROJECTION_VERSION,
    Head,
    Versions,
)
from finance_analysis.domain.kernel import (
    NotFound,
    effective,
    fold,
)
from finance_analysis.domain.periods import phase_targets

LOG = logging.getLogger("fas.service")


async def materialize_derived(
    self, job_id: str, *, glossary_version: str, projected: dict | None = None
) -> str:
    head, token = await self.books.read_head(job_id)
    if head is None:
        raise NotFound("книга не загружена")
    # Сохраняем прочие поля головы, меняется только глоссарий и derive_key.
    versions_dict = dict(head.versions)
    versions_dict["glossary"] = glossary_version
    events = await self.guard.read_all(job_id)
    versions_dict["model_types"] = (
        versions_dict.get("model_types") or self.model_types.version
    )
    versions_dict["model_type_seq"] = model_type_seq(events)
    versions_dict["sheet_roles"] = (
        versions_dict.get("sheet_roles") or self.sheet_roles_version
    )
    versions_dict["semantic_model"] = await self.ensure_semantic_model(glossary_version)
    derive = Versions(
        glossary=glossary_version,
        taxonomy=versions_dict.get("taxonomy", "core-1"),
        calibrator=versions_dict.get("calibrator", "none"),
        profile=versions_dict.get("profile", "p-0"),
        embed_model=(versions_dict.get("models") or {}).get("embed", ""),
        rerank_model=(versions_dict.get("models") or {}).get("rerank", ""),
        clm_model=(versions_dict.get("models") or {}).get("clm", ""),
        model_types=versions_dict.get("model_types") or self.model_types.version,
        model_type_seq=model_type_seq(events),
        sheet_roles=versions_dict["sheet_roles"],
    ).derive(head.state_seq)
    if projected is None:
        projected = await self._projected_from_store(job_id, head.build_key)
    derived = await self._derive(
        job_id,
        projected,
        state_seq=head.state_seq,
        derive=derive,
        versions=versions_dict,
        events=events,
        facts=projected.get("fact_observation"),
        links=projected.get("graph_links"),
    )
    attempt = str(ULID())
    files = await self.guard.persist_derived(
        job_id=job_id,
        build=head.build_key,
        derive=derive,
        attempt=attempt,
        tables=derived,
        parquet=self.parquet,
        row_keys=frozenset(row["row_key"] for row in projected["dim_row"]),
    )
    done = {
        "derive_key": derive,
        "state_seq": head.state_seq,
        "attempt": attempt,
        "files": files,
        "inputs": versions_dict,
    }
    await commit_derived(self, job_id, head.build_key, done)
    new_head = {
        **head.as_dict(),
        "derive_key": derive,
        "versions": versions_dict,
    }
    if token:
        await self.store.put_if_match(keys.head_key(job_id), dumps(new_head), token)
    return derive


async def derive_for_build(self, job_id: str, head: Head, build: str) -> str:
    """Производное состояние прошлой сборки на текущем `state_seq` (§3.2 «Выбор сборки»).

    Подтверждения хранятся по `binding_key`, поэтому журнал книги
    применяется к строкам той сборки. `derive_key` от сборки не зависит:
    папка `derived/{derive_key}` пишется в каталог прошлой сборки,
    `_head.json` не меняется.
    """

    past = Head(
        build_key=build,
        state_seq=head.state_seq,
        derive_key=head.derive_key,
        versions=head.versions,
        mdl_version=head.mdl_version,
        fence=head.fence,
    )
    projected = {
        "dim_row": await self.books.dataset_rows(job_id, past, "dim_row"),
        "dim_period": await self.books.dataset_rows(job_id, past, "dim_period"),
    }
    try:
        links = await self.books.dataset_rows(job_id, past, "graph_links")
    except (NotFound, StopIteration):
        links = []
    projected = attach_graph_links(projected, links)
    facts = await self.books.dataset_rows(job_id, past, "fact_observation")
    events = [
        event
        for event in await self.guard.read_all(job_id)
        if int(event["seq"]) <= head.state_seq
    ]
    derived = await self._derive(
        job_id,
        projected,
        state_seq=head.state_seq,
        derive=head.derive_key,
        versions=dict(head.versions),
        events=events,
        facts=facts,
        links=projected.get("graph_links"),
        learn=False,
    )
    attempt = str(ULID())
    files = await self.guard.persist_derived(
        job_id=job_id,
        build=build,
        derive=head.derive_key,
        attempt=attempt,
        tables=derived,
        parquet=self.parquet,
        row_keys=frozenset(row["row_key"] for row in projected["dim_row"]),
    )
    done = {
        "derive_key": head.derive_key,
        "state_seq": head.state_seq,
        "attempt": attempt,
        "files": files,
    }
    await commit_derived(self, job_id, build, done)
    return head.derive_key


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
    """Привязка книги: правила + стадии моделей (§5.5). Сбор сигналов и unknown-строк — в фоне.

    `learn=False` — свёртка на прошлой сборке: сигналы этой сборки уже собраны при её загрузке.
    Подготовка строк и свёртка синхронные и идут в рабочем потоке, как проекция.
    """

    package = await self._book_package(versions.get("glossary", "none"), events)
    calibrator = await self.calibrators.active()

    def _prepare():
        return prepare_rows(projected, events, package, facts)

    prepared = await anyio.to_thread.run_sync(_prepare, limiter=self._cpu)
    scored = None
    if self.pipeline.enabled:
        scored = await self.pipeline.score(
            job_id,
            derive,
            prepared,
            package,
            glossary_version=versions.get("glossary", "none"),
            deadline=effective(self.settings.mapping_deadline_ms),
            skip=_human_keys(events),
            calibrator=calibrator,
        )
    evidence = None if scored is None else scored.evidence

    def _bind():
        return derive_rows(
            projected,
            state_seq=state_seq,
            derive=derive,
            versions=versions,
            events=events,
            glossary=package,
            facts=facts,
            evidence=evidence,
            calibrator=calibrator,
            prepared=prepared,
        )

    derived = await anyio.to_thread.run_sync(_bind, limiter=self._cpu)
    if not learn:
        return derived
    nearest = {}
    if scored is not None:
        for key, found in scored.evidence.items():
            ranked = sorted(
                (c for c in found.candidates if c.recall_cos is not None),
                key=lambda c: -(c.recall_cos or 0),
            )
            nearest[key] = ranked[0].concept if ranked else None
    self.spawn(
        self._after_derive(
            job_id,
            prepared=prepared,
            bindings=derived["bindings"],
            facts=facts or [],
            links=links or [],
            embeddings={} if scored is None else scored.embeddings,
            nearest=nearest,
            package=package,
            versions=versions,
            events=events,
        )
    )
    return derived


async def _after_derive(
    self, job_id: str, *, versions: dict, events: list[dict], **kwargs
) -> None:
    try:
        await self.learning.after_derive(
            job_id,
            glossary_version=versions.get("glossary", "none"),
            profile=profile_id(events),
            identities=self.identities,
            **kwargs,
        )
    except Exception:
        LOG.exception("after_derive %s", job_id)


async def _projected_from_store(self, job_id: str, build: str) -> dict[str, list[dict]]:
    """Повторная материализация derived читает уже записанные строки проекции через pyarrow в адаптере нет.
    Для смены глоссария проекцию пересобирают из тех же dict, которые передаёт вызывающий.
    """
    raise NotFound("проекция для повторного derive не передана")


async def _current_derive(self, job_id: str, head: Head) -> str:
    events = await self.guard.read_all(job_id)
    versions = await self._versions_for(head, events, job_id)
    state_seq = int(events[-1]["seq"]) if events else head.state_seq
    return versions.derive(state_seq)


async def _rederive_under_lock(self, job_id: str) -> Head:
    async def work(fence):
        head, token = await self.books.read_head(job_id)
        if head is None:
            raise NotFound("книга не загружена")
        return await self._fold_derived(job_id, head, token, fence.fence)

    return await self._under_book_lock(job_id, work)


async def _fold_coalesced(self, job_id: str) -> Head:
    lock = self._fold_locks.setdefault(job_id, asyncio.Lock())
    await asyncio.sleep(0)
    async with (
        lock,
        self.support.lock(f"book:{job_id}", self.settings.lock_ttl_ms) as held,
    ):
        head, token = await self.books.read_head(job_id)
        if head is None:
            raise NotFound("книга не загружена")
        return await self._fold_derived(job_id, head, token, held.fence)


async def _fold_derived(
    self, job_id: str, head: Head, token: str | None, fence: int
) -> Head:
    await self._use_active_catalog()
    events = await self.guard.read_all(job_id)
    state_seq = int(events[-1]["seq"]) if events else head.state_seq
    versions = await self._versions_for(head, events, job_id)
    derive = versions.derive(state_seq)
    if state_seq == head.state_seq and derive == head.derive_key:
        return head
    manifest = await self.books.manifest(job_id, head.build_key)
    if manifest.get("fas_projection_version") == FAS_PROJECTION_VERSION:
        projected, manifest = await published_projection(
            self, job_id, head.build_key, manifest
        )
        facts, links = projected["fact_observation"], projected["graph_links"]
    else:
        projected = {
            "dim_row": await self.books.dataset_rows(job_id, head, "dim_row"),
            "dim_period": await self.books.dataset_rows(job_id, head, "dim_period"),
        }
        facts = await self.books.dataset_rows(job_id, head, "fact_observation")
        try:
            links = await self.books.dataset_rows(job_id, head, "graph_links")
        except (NotFound, StopIteration):
            links = []
        projected = attach_graph_links(projected, links)
    versions_dict = await self._versions_dict(versions)
    derived = await self._derive(
        job_id,
        projected,
        state_seq=state_seq,
        derive=derive,
        versions=versions_dict,
        events=events,
        facts=facts,
        links=links,
    )
    attempt = str(ULID())
    files = await self.guard.persist_derived(
        job_id=job_id,
        build=head.build_key,
        derive=derive,
        attempt=attempt,
        tables=derived,
        parquet=self.parquet,
        row_keys=frozenset(row["row_key"] for row in projected["dim_row"]),
    )
    done = {
        "derive_key": derive,
        "state_seq": state_seq,
        "attempt": attempt,
        "files": files,
    }
    await commit_derived(self, job_id, head.build_key, done, manifest=manifest)
    body = {
        **head.as_dict(),
        "binding_review": sorted(
            set(head.binding_review).difference(
                phase_targets(projected["dim_period"], events)
            )
        ),
        "derive_key": derive,
        "state_seq": state_seq,
        "versions": versions_dict,
    }
    await self._publish_head(job_id, body, token, fence)
    await self.glossary.note_bindings(job_id, derived["bindings"])
    self.fold_runs += 1
    fresh, _token = await self.books.read_head(job_id)
    return fresh or head


def _human_keys(events: list[dict]) -> frozenset[str]:
    found = set()
    for event in fold(events).values():
        if event.get("type") in {"concept.set", "concept.confirmed", "concept.ignored"}:
            key = str(event.get("binding_key") or event.get("target") or "")
            if key and key != "book":
                found.add(key)
    return frozenset(found)


after_derive = _after_derive
current_derive = _current_derive
derive = _derive
fold_coalesced = _fold_coalesced
fold_derived = _fold_derived
projected_from_store = _projected_from_store
rederive_under_lock = _rederive_under_lock
