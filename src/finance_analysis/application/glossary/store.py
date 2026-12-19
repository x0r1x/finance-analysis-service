"""Тонкий GlossaryStore: состояние здесь, сценарии в соседних модулях."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from finance_analysis.application.glossary import (
    persistence,
    profiles,
    proposals,
    reads,
    releases,
)


class GlossaryStore:
    def __init__(
        self,
        store,
        support=None,
        *,
        lock_ttl_ms: int = 15_000,
        model_type_max_labels: int = 3,
    ) -> None:
        self.store = store
        self.support = support
        self.lock_ttl_ms = lock_ttl_ms
        self.model_type_max_labels = model_type_max_labels
        self._lock = asyncio.Lock()
        # Shadow-гейт (§5.11.3): async (version) -> отчёт с passed. Ставит composition root.
        self.gate = None
        # Публикация SemanticModelVersion при релизе/активации глоссария (фаза 2).
        self.on_publish: Callable[[str], Awaitable[str]] | None = None
        self.canary_share = 10

    async def peek(self) -> dict | None:
        return await persistence.peek(self)

    async def ensure(self) -> dict:
        """Читает голову. Без релиза — `NotFound`, git-базу не публикует."""
        return await persistence.ensure(self)

    async def bootstrap(self) -> dict:
        """Публикует git-пакет как первый релиз, если головы ещё нет.

        Повторный вызов возвращает текущую голову без записи. При наличии
        Redis берёт `fas:lock:glossary`, чтобы параллельные API/worker не
        оставили релиз без головы. Частичная публикация (релизы есть, головы
        нет) дописывается при повторе.
        """
        return await releases.bootstrap(self)

    async def _bootstrap_locked(self) -> dict:
        return await releases.bootstrap_locked(self)

    async def _publish_git_safe(self, etag: str | None) -> dict:
        """Пишет git-базу; при гонке за голову возвращает уже записанную."""
        return await releases.publish_git_safe(self, etag)

    async def recover_semantic_model(self) -> str | None:
        """Повторно публикует SMV для активного глоссария (идемпотентно)."""
        return await releases.recover_semantic_model(self)

    async def release(
        self,
        ops: list,
        if_match: str | None,
        *,
        dry_run: bool = False,
        source: str = "api",
        document: dict | None = None,
    ) -> dict:
        return await releases.release(
            self, ops, if_match, dry_run=dry_run, source=source, document=document
        )

    async def require_match(self, if_match: str | None) -> None:
        """Сверяет If-Match с головой глоссария, не дожидаясь теневой проверки.

        Теневая проверка держит замок хранилища всё своё время. Этот метод
        читает голову без этого замка, чтобы второй запрос не ждал её и не
        обрывался по дедлайну запроса. `if_match` — значение заголовка
        If-Match. Если заголовка нет, поднимается ошибка 428. Если метка не
        совпала с `h-{seq}`, поднимается ошибка 412. Голову метод не меняет.
        Если головы ещё нет — `NotFound` (нужен `POST /v1/glossary/bootstrap`).
        В момент записи перехода метка сверяется ещё раз уже под замком.
        """
        return await releases.require_match(self, if_match)

    async def transition(
        self,
        version: str | None,
        status: str,
        if_match: str | None,
        *,
        force: bool = False,
        reason: str | None = None,
        may_commit: Callable[[], Awaitable[bool]] | None = None,
    ) -> dict:
        return await releases.transition(
            self,
            version,
            status,
            if_match,
            force=force,
            reason=reason,
            may_commit=may_commit,
        )

    async def _shadow(self, version: str) -> dict | None:
        return await releases.shadow(self, version)

    async def shadow_report(self, version: str) -> dict:
        return await releases.shadow_report(self, version)

    async def rollback(self, if_match: str | None) -> dict:
        return await releases.rollback(self, if_match)

    async def releases(self) -> dict:
        return await releases.releases(self)

    async def release_view(self, version: str) -> dict:
        return await releases.release_view(self, version)

    async def events(self) -> dict:
        return await reads.events(self)

    async def diff(self, source: str | None, target: str | None) -> dict:
        return await reads.diff(self, source, target)

    async def concepts(self) -> dict:
        return await reads.concepts(self)

    async def composed_of(self, version: str | None) -> dict[str, tuple[str, ...]]:
        """Проекция связей сверки релиза, с которым построено состояние книги.

        Реестр пускает в сверку только composed_of. related_to и прочие смысловые
        связи сюда не входят и одно понятие другим не подменяют. Сумму частей
        проекция не считает и во вход метрики не подставляет.
        """
        return await reads.composed_of(self, version)

    async def semantic_targets(
        self, concept_id: str, kind: str, version: str | None = None
    ) -> tuple[str, ...]:
        """Семантические цели понятия в релизе. Записанные рёбра не меняются.

        То же чтение, что `GlossaryPackage.semantic_targets`. В сверку и
        подстановку эти цели не входят.
        """
        return await reads.semantic_targets(self, concept_id, kind, version)

    async def concept_dimensions(self, version: str | None) -> dict[str, str]:
        """Размерность каждого понятия релиза, с которым построено состояние книги."""
        return await reads.concept_dimensions(self, version)

    async def concept_price_facts(
        self, version: str | None
    ) -> tuple[dict[str, str], dict[str, str]]:
        """Основа тарифа и расчётный период мощности. Пусто, если у понятия их нет."""
        return await reads.concept_price_facts(self, version)

    async def list_profiles(self) -> dict:
        return await profiles.list_profiles(self)

    async def content(self, version: str | None, fmt: str) -> tuple[bytes, str]:
        return await reads.content(self, version, fmt)

    async def resolve(self, body: dict, *, rank=None) -> dict:
        """Стадии 1 и 4 одной строки. Модели вызывает rank, если лексика не дала понятие."""
        return await reads.resolve(self, body, rank=rank)

    async def labels(self, query: str) -> dict:
        return await reads.labels(self, query)

    async def _active_provenance(self) -> dict:
        return await reads.active_provenance(self)

    async def impact(self) -> dict:
        """Устаревший stub. Контракт — `GET …/releases/{version}/impact` (ещё не реализован)."""
        return await reads.impact(self)

    async def export_patch(self) -> str:
        return await reads.export_patch(self)

    async def active_document(self) -> dict:
        return await reads.active_document(self)

    async def document(self, version: str) -> dict:
        return await reads.document(self, version)

    async def put_profile(
        self,
        profile: str,
        body: dict,
        *,
        if_match: str | None,
        if_none_match: str | None,
    ) -> dict:
        return await profiles.put_profile(
            self, profile, body, if_match=if_match, if_none_match=if_none_match
        )

    async def profile_ref(self, profile: str) -> str | None:
        return await profiles.profile_ref(self, profile)

    async def profile_body(self, profile: str) -> dict | None:
        return await profiles.profile_body(self, profile)

    async def add_proposal(self, body: dict) -> dict:
        """Предложение в очередь ревью (§5.10.4). Открытое с тем же ключом обновляется, а не дублируется."""
        return await proposals.add_proposal(self, body)

    async def proposals(
        self, *, status: str | None = None, order_by: str | None = None
    ) -> dict:
        return await proposals.proposals(self, status=status, order_by=order_by)

    async def proposal(self, proposal_id: str) -> dict:
        return await proposals.proposal(self, proposal_id)

    async def decide_proposals(
        self,
        decisions: list,
        *,
        may_commit: Callable[[], Awaitable[bool]] | None = None,
    ) -> dict:
        return await proposals.decide_proposals(self, decisions, may_commit=may_commit)

    async def note_bindings(self, job_id: str, bindings: list[dict]) -> None:
        return await proposals.note_bindings(self, job_id, bindings)

    async def jobs(self) -> list[str]:
        return await proposals.jobs(self)

    async def _active_document(self) -> dict:
        return await reads.active_document(self)

    async def _ensure_locked(self) -> tuple[dict, str | None]:
        """Читает голову под замком вызывающего. Без релиза — `NotFound`."""
        return await persistence.ensure_locked(self)

    async def _publish_git(self, etag: str | None) -> dict:
        return await releases.publish_git(self, etag)

    async def _commit(
        self,
        head: dict,
        etag: str | None,
        document: dict,
        ops: list,
        *,
        parent: str,
        source: str,
        diff: list,
        activate: bool,
        origin: str | None = None,
        proposals: list[str] | None = None,
    ) -> dict:
        return await releases.commit(
            self,
            head,
            etag,
            document,
            ops,
            parent=parent,
            source=source,
            diff=diff,
            activate=activate,
            origin=origin,
            proposals=proposals,
        )

    def _status(self, head: dict, version: str) -> str | None:
        return releases.status(self, head, version)

    async def _to_canary(
        self,
        head: dict,
        etag: str | None,
        version: str,
        *,
        force: bool,
        reason: str | None,
        may_commit: Callable[[], Awaitable[bool]] | None = None,
    ) -> dict:
        return await releases.to_canary(
            self, head, etag, version, force=force, reason=reason, may_commit=may_commit
        )

    async def _reject(
        self, head: dict, etag: str | None, version: str, *, reason: str | None
    ) -> dict:
        return await releases.reject(self, head, etag, version, reason=reason)

    async def _activate(
        self,
        head: dict,
        etag: str | None,
        version: str,
        *,
        source: str = "activate",
        forced: dict | None = None,
    ) -> dict:
        return await releases.activate(
            self, head, etag, version, source=source, forced=forced
        )

    def _match(self, head: dict, if_match: str | None) -> None:
        return releases.match(self, head, if_match)

    async def _read(self) -> tuple[dict | None, str | None]:
        return await persistence.read(self)

    async def _write_head(self, head: dict, etag: str | None) -> None:
        return await persistence.write_head(self, head, etag)

    async def _document(self, version: str) -> dict:
        return await persistence.document(self, version)

    async def _release_record(self, version: str) -> dict:
        return await persistence.release_record(self, version)

    def _release_key(self, version: str) -> str:
        return persistence.release_key(self, version)

    async def _put_release(self, version: str, release: dict, document: dict) -> None:
        return await persistence.put_release(self, version, release, document)

    async def _put_absent_or_same(self, key: str, data: bytes) -> None:
        """Пишет объект один раз; повтор с теми же байтами — успех, иначе конфликт."""
        return await persistence.put_absent_or_same(self, key, data)

    async def _event(self, seq: int, payload: dict) -> None:
        return await persistence.event(self, seq, payload)

    async def _publish_smv(self, version: str) -> None:
        """Публикует SMV; ошибки не откатывают уже записанную голову глоссария."""
        return await releases.publish_smv(self, version)

    async def _notify(self, version: str) -> None:
        return await releases.notify(self, version)

    async def _profile(self, profile: str) -> tuple[dict | None, str | None]:
        return await persistence.profile(self, profile)

    async def _write_profile(
        self, profile: str, seq: int, body: dict, etag: str | None
    ) -> dict:
        return await persistence.write_profile(self, profile, seq, body, etag)

    async def _proposals(self) -> tuple[dict, str | None]:
        return await persistence.proposals(self)

    async def _write_json(self, key: str, payload: dict, etag: str | None) -> None:
        return await persistence.write_json(self, key, payload, etag)
