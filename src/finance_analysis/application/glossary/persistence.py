"""Низкоуровневое JSON-хранилище глоссария и общие примитивы."""

from __future__ import annotations

import json
from collections.abc import (
    Awaitable,
    Callable,
)
from datetime import (
    UTC,
    datetime,
)

import yaml

from finance_analysis.domain.book import canonical_json
from finance_analysis.domain.kernel import (
    AlreadyExists,
    NotFound,
    PreconditionFailed,
)
from finance_analysis.domain.mapping import label_id

HEAD = "glossary/_head.json"

PROPOSALS = "glossary/proposals.json"

INDEX = "glossary/_label_index.json"


def _dumps(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _token(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if text.startswith("W/"):
        text = text[2:].strip()
    return text.strip('"') or None


def state_of(head: dict) -> dict:
    return {
        "seq": head["seq"],
        "active": head["active"],
        "previous": head.get("previous"),
        "canary": head.get("canary"),
        "canary_share": head.get("canary_share"),
        "pending": head.get("pending"),
        "base_git_sha": head.get("base_git_sha"),
        "fence": head.get("fence"),
        "etag": f"h-{head['seq']}",
        "history": list(head.get("history") or []),
    }


def provenance_of(
    diff: list[dict],
    inherited: dict,
    *,
    origin: str,
    seq: int,
    version: str,
    proposals: list[str] | None,
) -> dict:
    """Провенанс меток (§5.11.3): родитель ⊕ diff. Удалённые метки уходят, добавленные получают origin."""

    out = dict(inherited)
    for change in diff:
        ident = label_id(change["concept"], change["kind"], change["text"])
        if change["change"] == "remove":
            out.pop(ident, None)
            continue
        out[ident] = {
            "origin": origin,
            "event_seq": seq,
            "proposal_id": (proposals or [None])[0]
            if proposals and len(proposals) == 1
            else None,
            "proposals": list(proposals or []),
            "promoted_in": version,
        }
    return out


async def _write_allowed(may_commit: Callable[[], Awaitable[bool]] | None) -> bool:
    """Решает, можно ли менять голову глоссария после теневой проверки.

    `may_commit` передаёт операция. Если проверка зависших операций уже
    закрыла её или клиент поставил флаг отмены, запись пропускается: иначе
    релиз стал бы активным, а клиент видел бы отмену или провал. Если
    вызывающий код проверку не передал, запись разрешена, как у прямого
    вызова из обучения.
    """

    if may_commit is None:
        return True
    return bool(await may_commit())


def _shadow_summary(report: dict) -> dict:
    return {
        key: report.get(key) for key in ("passed", "reasons", "eval", "books", "path")
    }


async def peek(self) -> dict | None:
    head, _etag = await self._read()
    return head


async def ensure(self) -> dict:
    """Читает голову. Без релиза — `NotFound`, git-базу не публикует."""

    head, _etag = await self._read()
    if head is None:
        raise NotFound("глоссарий не инициализирован")
    return head


async def _ensure_locked(self) -> tuple[dict, str | None]:
    """Читает голову под замком вызывающего. Без релиза — `NotFound`."""

    head, etag = await self._read()
    if head is None:
        raise NotFound("глоссарий не инициализирован")
    return head, etag


async def _read(self) -> tuple[dict | None, str | None]:
    try:
        raw = await self.store.get(HEAD)
    except NotFound:
        return None, None
    meta = await self.store.stat(HEAD)
    return json.loads(raw), None if meta is None else meta.etag


async def _write_head(self, head: dict, etag: str | None) -> None:
    data = _dumps(head)
    try:
        if etag is None:
            await self.store.put_if_absent(HEAD, data)
        else:
            await self.store.put_if_match(HEAD, data, etag)
    except AlreadyExists:
        raise PreconditionFailed("голова глоссария уже создана") from None
    except PreconditionFailed:
        fresh, _token = await self._read()
        extra = {"state": state_of(fresh)} if fresh else {}
        raise PreconditionFailed("голова глоссария изменилась", extra=extra) from None


async def _document(self, version: str) -> dict:
    try:
        return json.loads(
            await self.store.get(f"glossary/releases/{version}/glossary.json")
        )
    except NotFound:
        raise NotFound("релиз не найден") from None


async def _release_record(self, version: str) -> dict:
    try:
        return json.loads(await self.store.get(self._release_key(version)))
    except NotFound:
        raise NotFound("релиз не найден") from None


def _release_key(self, version: str) -> str:
    return f"glossary/releases/{version}/release.json"


async def _put_release(self, version: str, release: dict, document: dict) -> None:
    await self._put_absent_or_same(
        f"glossary/releases/{version}/glossary.json",
        canonical_json(document).encode(),
    )
    await self._put_absent_or_same(self._release_key(version), _dumps(release))


async def _put_absent_or_same(self, key: str, data: bytes) -> None:
    """Пишет объект один раз; повтор с теми же байтами — успех, иначе конфликт."""

    try:
        await self.store.put_if_absent(key, data)
    except AlreadyExists:
        existing = await self.store.get(key)
        if existing != data:
            raise PreconditionFailed(f"конфликт объекта {key}") from None


async def _event(self, seq: int, payload: dict) -> None:
    body = {"seq": seq, "at_utc": _now(), **payload}
    try:
        await self.store.put_if_absent(f"glossary/events/{seq:020d}.json", _dumps(body))
    except AlreadyExists:
        return


async def _profile(self, profile: str) -> tuple[dict | None, str | None]:
    key = f"profiles/{profile}/_head.json"
    try:
        raw = await self.store.get(key)
    except NotFound:
        return None, None
    meta = await self.store.stat(key)
    return json.loads(raw), None if meta is None else meta.etag


async def _write_profile(
    self, profile: str, seq: int, body: dict, etag: str | None
) -> dict:
    text = yaml.safe_dump(body, allow_unicode=True, sort_keys=True).encode()
    await self.store.put(f"profiles/{profile}/v/{seq:06d}.yaml", text)
    saved = {"id": profile, "seq": seq, "etag": f"p-{seq}", "body": body}
    key = f"profiles/{profile}/_head.json"
    data = _dumps(saved)
    if etag is None:
        await self.store.put_if_absent(key, data)
    else:
        await self.store.put_if_match(key, data, etag)
    return saved


async def _proposals(self) -> tuple[dict, str | None]:
    try:
        raw = await self.store.get(PROPOSALS)
    except NotFound:
        return {}, None
    meta = await self.store.stat(PROPOSALS)
    payload = json.loads(raw)
    return dict(payload.get("items") or {}), None if meta is None else meta.etag


async def _write_json(self, key: str, payload: dict, etag: str | None) -> None:
    data = _dumps(payload)
    if etag is None:
        try:
            await self.store.put_if_absent(key, data)
        except AlreadyExists:
            meta = await self.store.stat(key)
            await self.store.put_if_match(key, data, meta.etag)
    else:
        await self.store.put_if_match(key, data, etag)


dumps = _dumps
now = _now
shadow_summary = _shadow_summary
token = _token
write_allowed = _write_allowed

document = _document
ensure_locked = _ensure_locked
event = _event
profile = _profile
proposals = _proposals
put_absent_or_same = _put_absent_or_same
put_release = _put_release
read = _read
release_key = _release_key
release_record = _release_record
write_head = _write_head
write_json = _write_json
write_profile = _write_profile
