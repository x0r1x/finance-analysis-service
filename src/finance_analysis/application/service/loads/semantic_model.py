from __future__ import annotations

import contextlib
import json
from datetime import UTC, datetime

from finance_analysis.application import keys
from finance_analysis.application.service.context import dumps
from finance_analysis.domain.book import (
    Versions,
)
from finance_analysis.domain.catalog import (
    dumps_manifest,
    head_body,
    live_components,
    manifest_body,
    semantic_model_version_for,
    should_advance_head,
    validate_manifest,
)
from finance_analysis.domain.kernel import (
    AlreadyExists,
    DependencyUnavailable,
    PreconditionFailed,
)


async def ensure_semantic_model(self, glossary_version: str | None = None) -> str:
    """Гарантирует неизменяемый манифест конкретной версии; _head не трогает."""

    glossary = glossary_version or "none"
    components = live_components(
        glossary,
        model_types_version=self.model_types.version,
        metrics_version=self.financial_catalog.version,
        rules_versions=self._rules_versions,
    )
    version = semantic_model_version_for(components)
    created = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = validate_manifest(manifest_body(version, components, created_at_utc=created))
    with contextlib.suppress(AlreadyExists):
        await self.store.put_if_absent(
            keys.semantic_model_manifest(version), dumps_manifest(body)
        )
    return version


async def publish_semantic_model_head(
    self,
    version: str,
    *,
    glossary: str,
    glossary_seq: int,
) -> dict | None:
    """CAS-обновляет semantic_models/_head.json, если публикация не старше активной.

    Перед записью сверяет, что ``glossary`` всё ещё active и ``glossary_seq``
    не меньше seq в указателе — иначе отложенный publish старого релиза
    не перетирает более новый.
    """

    key = keys.semantic_model_head()
    updated = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    for _ in range(8):
        gloss = await self.glossary.peek()
        if gloss is None:
            return None
        # Активация ушла вперёд / другой релиз — отложенный publish не трогает указатель.
        if gloss.get("active") != glossary or int(gloss.get("seq") or 0) != int(
            glossary_seq
        ):
            return None
        meta = await self.store.stat(key)
        if meta is None:
            body = head_body(
                version,
                updated_at_utc=updated,
                seq=1,
                glossary=glossary,
                glossary_seq=glossary_seq,
            )
            if not should_advance_head(
                None, glossary=glossary, glossary_seq=glossary_seq, version=version
            ):
                return None
            try:
                await self.store.put_if_absent(key, dumps_manifest(body))
                return body
            except AlreadyExists:
                continue
        current = json.loads(await self.store.get(key))
        if not should_advance_head(
            current, glossary=glossary, glossary_seq=glossary_seq, version=version
        ):
            return current if current.get("active") == version else None
        body = head_body(
            version,
            updated_at_utc=updated,
            seq=int(current.get("seq") or 0) + 1,
            glossary=glossary,
            glossary_seq=glossary_seq,
        )
        try:
            await self.store.put_if_match(key, dumps_manifest(body), meta.etag)
            return body
        except PreconditionFailed:
            continue
    raise DependencyUnavailable("не удалось обновить semantic_models/_head")


async def publish_semantic_model(self, glossary_version: str | None = None) -> str:
    """Манифест + указатель, только если glossary_version всё ещё active.

    Исторический/отложенный вызов со старым релизом пишет манифест, но
    не двигает глобальный ``_head`` (защита от stale CAS).
    """

    version = await self.ensure_semantic_model(glossary_version)
    gloss = await self.glossary.peek()
    if gloss is None or not gloss.get("active"):
        return version
    active = str(gloss["active"])
    seq = int(gloss.get("seq") or 0)
    requested = glossary_version or "none"
    if requested not in (None, "", "none") and requested != active:
        return version
    # Публикуем SMV именно активного релиза (на случай recover без аргумента).
    if requested in (None, "", "none"):
        version = await self.ensure_semantic_model(active)
    await self.publish_semantic_model_head(version, glossary=active, glossary_seq=seq)
    return version


async def recover_semantic_model(self) -> str | None:
    """Идемпотентное восстановление указателя SMV для активного глоссария."""

    return await self.glossary.recover_semantic_model()


async def _versions_dict(self, versions: Versions) -> dict:
    payload = versions.as_dict()
    # Книга фиксирует SMV материализации; глобальный _head не откатывается.
    payload["semantic_model"] = await self.ensure_semantic_model(versions.glossary)
    return payload


async def _publish_head(
    self, job_id: str, body: dict, token: str | None, fence: int
) -> None:
    """Пишет голову по токену, прочитанному сейчас, а не по токену с начала загрузки.

    `token` остаётся в подписи для вызывающих. После перезапуска контейнера
    первая загрузка и пересчёт глоссария могут сменить голову, пока замок
    уже не держится. Запись со старым токеном тогда падает с «токен не совпал»,
    хотя свежий токен ещё позволяет записать голову с не меньшим fence.
    """

    del token
    current, current_token = await self.books.read_head(job_id)
    if current and fence < current.fence:
        raise PreconditionFailed(
            "устаревший fencing-токен", extra={"fence": current.fence}
        )
    payload = dumps(body)
    if current is None:
        try:
            await self.store.put_if_absent(keys.head_key(job_id), payload)
            return
        except AlreadyExists:
            current, current_token = await self.books.read_head(job_id)
            if current is None or fence < current.fence:
                raise PreconditionFailed(
                    "устаревший fencing-токен",
                    extra={"fence": current.fence if current else None},
                ) from None
    if not current_token:
        raise PreconditionFailed("токен не совпал")
    await self.store.put_if_match(keys.head_key(job_id), payload, current_token)


publish_head = _publish_head
versions_dict = _versions_dict
