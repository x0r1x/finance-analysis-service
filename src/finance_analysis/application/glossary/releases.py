"""Жизненный цикл релиза: публикация, переход, канарейка и откат."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import (
    Awaitable,
    Callable,
)

from finance_analysis.application.catalog import load_git_document
from finance_analysis.application.glossary.persistence import (
    dumps,
    now,
    provenance_of,
    shadow_summary,
    state_of,
    write_allowed,
)
from finance_analysis.application.glossary.persistence import (
    token as _token,
)
from finance_analysis.domain.book import (
    canonical_json,
    sha256_bytes,
)
from finance_analysis.domain.kernel import (
    AlreadyExists,
    GlossaryRegression,
    InvalidArgument,
    InvalidTransition,
    NotFound,
    PreconditionFailed,
    PreconditionRequired,
    StaleParent,
)
from finance_analysis.domain.periods import (
    apply_ops,
    label_diff,
    package_of,
    version_for,
)

LOG = logging.getLogger("fas.glossary")

_ORIGIN = {"git_base": "base_git", "auto": "auto"}


def check_transition_request(
    status: str, version: str | None, *, force: bool, reason: str | None
) -> None:
    """Проверяет тело запроса на переход релиза до постановки операции.

    `status` — целевой статус: `canary`, `active` или `rejected`. `version` —
    непустой идентификатор релиза. `force` разрешает переход несмотря на
    регресс только вместе с непустым `reason`. Метод ничего не записывает.
    Статус вне этих трёх значений поднимает ошибку недопустимого перехода.
    Пустая версия и `force` без причины поднимают ошибку некорректного
    аргумента.
    """

    if status not in {"canary", "active", "rejected"}:
        raise InvalidTransition("переход только в canary, active или rejected")
    if not version:
        raise InvalidArgument("нужна version")
    if force and not (isinstance(reason, str) and reason.strip()):
        raise InvalidArgument("force требует reason")


def git_base_sha() -> str:
    return hashlib.sha256(canonical_json(load_git_document()).encode()).hexdigest()


async def bootstrap(self) -> dict:
    """Публикует git-пакет как первый релиз, если головы ещё нет.

    Повторный вызов возвращает текущую голову без записи. При наличии
    Redis берёт `fas:lock:glossary`, чтобы параллельные API/worker не
    оставили релиз без головы. Частичная публикация (релизы есть, головы
    нет) дописывается при повторе.
    """

    async with self._lock:
        return await self._bootstrap_locked()


async def _bootstrap_locked(self) -> dict:
    head, etag = await self._read()
    if head is not None:
        return head
    if self.support is not None:
        async with self.support.lock("glossary", self.lock_ttl_ms):
            head, etag = await self._read()
            if head is not None:
                return head
            return await self._publish_git_safe(etag)
    return await self._publish_git_safe(etag)


async def _publish_git_safe(self, etag: str | None) -> dict:
    """Пишет git-базу; при гонке за голову возвращает уже записанную."""

    try:
        return await self._publish_git(etag)
    except (AlreadyExists, PreconditionFailed):
        head, _token = await self._read()
        if head is not None:
            return head
        raise


async def recover_semantic_model(self) -> str | None:
    """Повторно публикует SMV для активного глоссария (идемпотентно)."""

    head = await self.peek()
    if head is None or not head.get("active"):
        return None
    if self.on_publish is None:
        return None
    return await self.on_publish(head["active"])


async def release(
    self,
    ops: list,
    if_match: str | None,
    *,
    dry_run: bool = False,
    source: str = "api",
    document: dict | None = None,
) -> dict:
    if document is not None and ops:
        raise InvalidArgument("replace не сочетается с ops")
    if not isinstance(ops, list):
        raise InvalidArgument("ops должен быть списком")
    if document is not None and not isinstance(document, dict):
        raise InvalidArgument("document должен быть объектом")
    async with self._lock:
        head, etag = await self._ensure_locked()
        self._match(head, if_match)
        parent = head["active"]
        current = await self._document(parent)
        if document is not None:
            package_of(document)
            updated = document
        else:
            updated = apply_ops(current, ops) if ops else current
        diff = label_diff(current, updated)
        if dry_run:
            return {"dry_run": True, "diff": diff, "state": state_of(head)}
        return await self._commit(
            head,
            etag,
            updated,
            ops,
            parent=parent,
            source=source,
            diff=diff,
            activate=False,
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

    head = await self.ensure()
    self._match(head, if_match)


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
    check_transition_request(status, version, force=force, reason=reason)
    async with self._lock:
        head, etag = await self._ensure_locked()
        self._match(head, if_match)
        if status == "canary":
            return await self._to_canary(
                head, etag, version, force=force, reason=reason, may_commit=may_commit
            )
        if status == "rejected":
            if not await write_allowed(may_commit):
                return {"skipped": True}
            return await self._reject(head, etag, version, reason=reason)
        report = None
        if version != head.get("previous"):
            report = await self._shadow(version)
            if report is not None and not report.get("passed") and not force:
                raise GlossaryRegression(
                    "доля ложных привязок выросла или покрытие упало",
                    extra={"version": version, "shadow": shadow_summary(report)},
                )
        if not await write_allowed(may_commit):
            return {"skipped": True}
        result = await self._activate(
            head, etag, version, forced={"reason": reason} if force else None
        )
        if report is not None:
            result["shadow"] = shadow_summary(report)
        return result


async def _shadow(self, version: str) -> dict | None:
    if self.gate is None:
        return None
    return await self.gate(version)


async def shadow_report(self, version: str) -> dict:
    try:
        return json.loads(
            await self.store.get(f"glossary/releases/{version}/shadow.json")
        )
    except NotFound:
        raise NotFound("shadow-отчёта нет") from None


async def rollback(self, if_match: str | None) -> dict:
    async with self._lock:
        head, etag = await self._ensure_locked()
        previous = head.get("previous")
        if not previous:
            raise InvalidArgument("откатывать некуда")
        self._match(head, if_match)
        return await self._activate(head, etag, previous, source="rollback")


async def releases(self) -> dict:
    head = await self.ensure()
    return {"releases": state_of(head)["history"], "state": state_of(head)}


async def release_view(self, version: str) -> dict:
    record = await self._release_record(version)
    try:
        shadow = shadow_summary(await self.shadow_report(version))
    except NotFound:
        shadow = None
    return {"release": record, "shadow": shadow, "state": state_of(await self.ensure())}


async def _publish_git(self, etag: str | None) -> dict:
    document = load_git_document()
    digest = sha256_bytes(canonical_json(document).encode())
    version = version_for(1, document)
    release: dict[str, object] = {
        "version": version,
        "parent_version": None,
        "base_git_sha": digest,
        "ops": [],
        "source": "git_base",
        "status": "active",
        "seq": 1,
        "provenance": provenance_of(
            label_diff({"glossaries": {}}, document),
            {},
            origin="base_git",
            seq=1,
            version=version,
            proposals=None,
        ),
    }
    await self._put_release(version, release, document)
    await self._event(1, {"type": "release", "version": version, "source": "git_base"})
    head = {
        "seq": 1,
        "active": version,
        "previous": None,
        "canary": None,
        "canary_share": None,
        "pending": None,
        "base_git_sha": digest,
        "fence": 1,
        "history": [
            {
                "version": version,
                "status": "active",
                "parent_version": None,
                "source": "git_base",
                "seq": 1,
            }
        ],
    }
    await self._write_head(head, etag)
    await self._notify(version)
    return head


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
    seq = int(head["seq"]) + 1
    version = version_for(seq, document)
    try:
        inherited = dict((await self._release_record(parent)).get("provenance") or {})
    except NotFound:
        inherited = {}
    release = {
        "version": version,
        "parent_version": parent,
        "base_git_sha": head.get("base_git_sha"),
        "ops": ops,
        "source": source,
        "status": "active" if activate else "ready",
        "seq": seq,
        "provenance": provenance_of(
            diff,
            inherited,
            origin=origin or _ORIGIN.get(source, "review"),
            seq=seq,
            version=version,
            proposals=proposals,
        ),
    }
    await self._put_release(version, release, document)
    await self._event(seq, {"type": "release", "version": version, "source": source})
    history = list(head.get("history") or [])
    history.append(
        {
            "version": version,
            "status": release["status"],
            "parent_version": parent,
            "source": source,
            "seq": seq,
        }
    )
    updated = {
        **head,
        "seq": seq,
        "pending": None if activate else version,
        "fence": int(head.get("fence") or 0) + 1,
        "history": history,
    }
    if activate:
        updated["previous"] = head["active"]
        updated["active"] = version
    await self._write_head(updated, etag)
    if activate:
        await self._notify(version)
    return {
        "version": version,
        "status": release["status"],
        "diff": diff,
        "state": state_of(updated),
        "etag": f"h-{seq}",
    }


def _status(self, head: dict, version: str) -> str | None:
    found = None
    for item in head.get("history") or []:
        if item.get("version") == version:
            found = item.get("status")
    return found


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
    if version == head.get("active") or self._status(head, version) in {
        "rejected",
        "active",
        "retired",
    }:
        raise InvalidTransition(
            "в canary только готовый релиз",
            extra={"version": version, "state": state_of(head)},
        )
    record = await self._release_record(version)
    parent = record.get("parent_version")
    if parent != head["active"]:
        raise StaleParent(
            "родитель релиза не активен",
            extra={"parent": parent, "active": head["active"], "state": state_of(head)},
        )
    report = await self._shadow(version)
    if report is not None and not report.get("passed") and not force:
        raise GlossaryRegression(
            "доля ложных привязок выросла или покрытие упало",
            extra={"version": version, "shadow": shadow_summary(report)},
        )
    if not await write_allowed(may_commit):
        return {"skipped": True}
    history = []
    for item in head.get("history") or []:
        row = dict(item)
        if row.get("version") == version:
            row["status"] = "canary"
        history.append(row)
    seq = int(head["seq"]) + 1
    history.append(
        {
            "version": version,
            "status": "canary",
            "parent_version": parent,
            "source": record.get("source"),
            "seq": seq,
        }
    )
    record["status"] = "canary"
    await self.store.put(self._release_key(version), dumps(record))
    updated = {
        **head,
        "seq": seq,
        "canary": version,
        "canary_share": int(self.canary_share or 10),
        "canary_since": now(),
        "pending": None if head.get("pending") == version else head.get("pending"),
        "fence": int(head.get("fence") or 0) + 1,
        "history": history,
    }
    event = {"type": "canary", "version": version, "share": updated["canary_share"]}
    if force:
        event["force"] = True
        event["reason"] = reason
    await self._event(seq, event)
    await self._write_head(updated, etag)
    result = {
        "version": version,
        "status": "canary",
        "state": state_of(updated),
        "etag": f"h-{seq}",
    }
    if report is not None:
        result["shadow"] = shadow_summary(report)
    return result


async def _reject(
    self, head: dict, etag: str | None, version: str, *, reason: str | None
) -> dict:
    if self._status(head, version) not in {"ready", "canary"}:
        raise InvalidTransition(
            "отклонить можно ready или canary",
            extra={"version": version, "state": state_of(head)},
        )
    record = await self._release_record(version)
    history = []
    for item in head.get("history") or []:
        row = dict(item)
        if row.get("version") == version and row.get("status") in {"ready", "canary"}:
            row["status"] = "rejected"
        history.append(row)
    seq = int(head["seq"]) + 1
    history.append(
        {
            "version": version,
            "status": "rejected",
            "parent_version": record.get("parent_version"),
            "source": record.get("source"),
            "seq": seq,
        }
    )
    record["status"] = "rejected"
    await self.store.put(self._release_key(version), dumps(record))
    updated = {
        **head,
        "seq": seq,
        "fence": int(head.get("fence") or 0) + 1,
        "history": history,
    }
    if head.get("canary") == version:
        updated["canary"] = None
        updated["canary_share"] = None
        updated["canary_since"] = None
    if head.get("pending") == version:
        updated["pending"] = None
    await self._event(seq, {"type": "rejected", "version": version, "reason": reason})
    await self._write_head(updated, etag)
    return {
        "version": version,
        "status": "rejected",
        "state": state_of(updated),
        "etag": f"h-{seq}",
    }


async def _activate(
    self,
    head: dict,
    etag: str | None,
    version: str,
    *,
    source: str = "activate",
    forced: dict | None = None,
) -> dict:
    record = await self._release_record(version)
    parent = record.get("parent_version")
    rollback = version == head.get("previous")
    if not rollback and parent != head["active"]:
        raise StaleParent(
            "родитель релиза не активен",
            extra={"parent": parent, "active": head["active"], "state": state_of(head)},
        )
    history = []
    for item in head.get("history") or []:
        row = dict(item)
        if row.get("version") == head["active"] and row.get("status") == "active":
            row["status"] = "retired"
        if row.get("version") == version:
            row["status"] = "active"
        history.append(row)
    seq = int(head["seq"]) + 1
    history.append(
        {
            "version": version,
            "status": "active",
            "parent_version": parent,
            "source": source,
            "seq": seq,
        }
    )
    record["status"] = "active"
    await self.store.put(self._release_key(version), dumps(record))
    updated = {
        **head,
        "seq": seq,
        "active": version,
        "previous": head["active"],
        "canary": None,
        "canary_share": None,
        "canary_since": None,
        "pending": None,
        "fence": int(head.get("fence") or 0) + 1,
        "history": history,
    }
    event: dict[str, object] = {"type": source, "version": version}
    if source == "rollback":
        event["reason"] = "rolled_back"
    if forced:
        event["force"] = True
        event["reason"] = forced.get("reason")
    await self._event(seq, event)
    await self._write_head(updated, etag)
    await self._notify(version)
    return {
        "version": version,
        "status": "active",
        "state": state_of(updated),
        "etag": f"h-{seq}",
    }


def _match(self, head: dict, if_match: str | None) -> None:
    token = _token(if_match)
    if token is None:
        raise PreconditionRequired("нужен If-Match")
    current = f"h-{head['seq']}"
    if token != current:
        raise PreconditionFailed(
            "If-Match не совпал", extra={"state": state_of(head), "etag": current}
        )


async def _publish_smv(self, version: str) -> None:
    """Публикует SMV; ошибки не откатывают уже записанную голову глоссария."""

    if self.on_publish is None:
        return
    try:
        await self.on_publish(version)
    except Exception:
        LOG.exception("публикация SemanticModelVersion для %s не удалась", version)


async def _notify(self, version: str) -> None:
    await self._publish_smv(version)
    if self.support is None:
        return
    await self.support.publish("fas:glossary:changed", version)
    await self.support.cache_set("fas:glossary:version", version.encode(), 86_400)


activate = _activate
bootstrap_locked = _bootstrap_locked
commit = _commit
match = _match
notify = _notify
publish_git = _publish_git
publish_git_safe = _publish_git_safe
publish_smv = _publish_smv
reject = _reject
shadow = _shadow
status = _status
to_canary = _to_canary
