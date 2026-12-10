"""События операции в object store (§4.14.4)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime

from finance_analysis.application import keys
from finance_analysis.domain.book import Actor
from finance_analysis.domain.errors import AlreadyExists, NotFound, PreconditionFailed

_TERMINAL = {"succeeded", "failed", "cancelled"}
_LOAD_OUTCOME = {"succeeded": "commit", "failed": "fail", "cancelled": "cancel"}
# 0.2, 0.4, 0.6, 0.8, 0.9 — позиция стадии в конвейере, не доля сделанной работы.
# evaluating может занять почти всё время и остаться 0.8. 1 — только succeeded.
_STAGE_AT = {
    "loading": 0.2,
    "semantics": 0.4,
    "mapping": 0.6,
    "evaluating": 0.8,
    "rendering": 0.9,
}


def dumps(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode()


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


async def create_op(
    store, kind: str, job_id: str | None, actor: Actor, payload: dict,
    *, owner: str | None = None, op_id: str | None = None,
) -> dict:
    from ulid import ULID

    op_id = op_id or str(ULID())
    now = _now()
    body = {
        "id": op_id,
        "kind": kind,
        "status": "running",
        "job_id": job_id,
        "actor": {"user_id": actor.user_id, "client_id": actor.client_id},
        "created_at": now,
        "updated_at": now,
        "progress": 0,
        "payload": payload,
        "result": None,
        "error": None,
        "run_attempt": 0,
        "owner": owner,
    }
    await store.put_if_absent(keys.operation_key(op_id), dumps(body))
    return body


async def claim_outcome(store, op_id: str, outcome: str) -> str:
    """Один условный create решает исход. Второй вызов читает уже записанный.

    `put_if_absent` — compare-and-swap на отсутствие ключа. Локальное
    хранилище делает его через `link` (EEXIST), S3 — через `if_not_exists`.
    Повтор не переписывает первое решение и не добавляет поле в `op.json`.
    """

    stored = await _claim_seal(store, op_id, {"outcome": outcome})
    return str(stored.get("outcome") or "")


async def _claim_seal(store, op_id: str, seal: dict) -> dict:
    key = keys.operation_seal_key(op_id)
    try:
        await store.put_if_absent(key, dumps(seal))
    except AlreadyExists:
        return json.loads(await store.get(key))
    return seal


def api_book_load(operation: Mapping) -> bool:
    """API-owned preparation has no Taskiq stage to reschedule."""

    payload = operation.get("payload") or {}
    return operation.get("kind") == "book.load" and not (payload.get("stage") or payload.get("queue"))


def _nonempty_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _terminal_record(document: object) -> dict | None:
    """Only these fields of a persisted API book.load may become a terminal event."""

    if not isinstance(document, dict):
        return None
    status = document.get("status")
    if status == "succeeded":
        result = document.get("result")
        if not isinstance(result, dict):
            return None
        build, derive, seq = (result.get(key) for key in ("build_key", "derive_key", "state_seq"))
        if _nonempty_text(build) and _nonempty_text(derive) and type(seq) is int and seq >= 0:
            return {"status": status, "result": {"build_key": build, "derive_key": derive, "state_seq": seq}}
    elif status == "failed":
        error = document.get("error")
        if not isinstance(error, dict) or not _nonempty_text(error.get("code")):
            return None
        if any(key in error and not isinstance(error[key], str) for key in ("type", "title", "detail")):
            return None
        if ("status" in error and type(error["status"]) is not int) or (
            "retryable" in error and type(error["retryable"]) is not bool
        ):
            return None
        return {"status": status, "error": error}
    elif status == "cancelled":
        result = document.get("result")
        if isinstance(result, dict) and _nonempty_text(result.get("actor")):
            return {"status": status, "result": {"actor": result["actor"]}}
    return None


def _load_terminal(seal: object) -> dict | None:
    if not isinstance(seal, dict):
        return None
    terminal = _terminal_record(seal.get("terminal"))
    if terminal is not None and _LOAD_OUTCOME[terminal["status"]] == seal.get("outcome"):
        return terminal
    if seal.get("outcome") == "cancel":
        # A pre-upgrade seal proves cancellation but has no requester metadata.
        return {"status": "cancelled"}
    return None


async def stage_load_terminal(store, op_id: str, status: str, **fields) -> dict | None:
    """Keep the proven outcome even when the separate seal write is unavailable."""

    terminal = _terminal_record({"status": status, **fields})
    if terminal is None or terminal["status"] == "cancelled":
        raise ValueError("invalid staged book.load terminal")
    key = keys.operation_load_terminal_key(op_id)
    try:
        await store.put_if_absent(key, dumps(terminal))
    except AlreadyExists:
        previous = _terminal_record(json.loads(await store.get(key)))
        return previous if previous is not None and previous["status"] != "cancelled" else None
    return terminal


async def claim_load_terminal(store, op_id: str, status: str, **fields) -> dict | None:
    """Seal the exact publication or failure/cancellation, respecting the first claim."""

    terminal = _terminal_record({"status": status, **fields})
    if terminal is None:
        raise ValueError("invalid book.load terminal")
    seal = {"outcome": _LOAD_OUTCOME[status], "terminal": terminal}
    return _load_terminal(await _claim_seal(store, op_id, seal))


async def recover_load_terminal(store, op_id: str) -> dict | None:
    try:
        return _load_terminal(json.loads(await store.get(keys.operation_seal_key(op_id))))
    except NotFound:
        pass
    try:
        terminal = _terminal_record(json.loads(await store.get(keys.operation_load_terminal_key(op_id))))
    except (NotFound, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if terminal is None or terminal["status"] == "cancelled":
        return None
    # Cancellation may have won after staging and before the seal. The staged
    # result alone is not permission to overwrite it.
    return await claim_load_terminal(store, op_id, **terminal)


async def append_event(store, op_id: str, event: dict, *, terminal_once: bool = False) -> dict:
    stamp = _now()
    for seq in range(1, 64):
        body = {"seq": seq, "at": stamp, **event}
        key = keys.operation_event_key(op_id, seq)
        try:
            await store.put_if_absent(key, dumps(body))
        except AlreadyExists:
            if terminal_once:
                # Stageless API book.load never requeues. Other operations may
                # legitimately have more than one terminal separated by requeue.
                previous = json.loads(await store.get(key))
                if previous.get("status") in _TERMINAL:
                    return previous
            continue
        return body
    raise PreconditionFailed("слишком много событий операции")


async def read_events(store, op_id: str, after: int = 0) -> list[dict]:
    found = []
    start = after + 1 if after > 0 else 1
    for seq in range(start, 64):
        meta = await store.stat(keys.operation_event_key(op_id, seq))
        if meta is None:
            break
        found.append(json.loads(await store.get(keys.operation_event_key(op_id, seq))))
    return found


async def read_op(store, op_id: str) -> dict:
    body = json.loads(await store.get(keys.operation_key(op_id)))
    closed = False
    for seq in range(1, 64):
        meta = await store.stat(keys.operation_event_key(op_id, seq))
        if meta is None:
            break
        event = json.loads(await store.get(keys.operation_event_key(op_id, seq)))
        # requeue пишет running после failed и снова открывает операцию.
        # Поздний succeeded после cancelled статус не переписывает.
        if closed and event.get("status") in _TERMINAL:
            body["updated_at"] = event.get("at", body["updated_at"])
            continue
        # Новая попытка не наследует прогресс: requeue (закрыта → running) или больший
        # run_attempt. Повтор Taskiq после падения без терминального события пишет
        # run.started, пока операция ещё running.
        reopened = closed and event.get("status") == "running"
        attempt = event.get("run_attempt")
        current_attempt = body.get("run_attempt")
        new_attempt = (
            isinstance(attempt, int) and isinstance(current_attempt, int) and attempt > current_attempt
        )
        if "status" in event:
            body["status"] = event["status"]
            closed = event["status"] in _TERMINAL
        if event.get("status") == "succeeded":
            body["progress"] = 1
        elif reopened or new_attempt:
            body["progress"] = 0
            body.pop("stage", None)
        elif event.get("type") == "progress" and not closed:
            stage = event.get("stage")
            if isinstance(stage, str):
                body["stage"] = stage
                if stage in _STAGE_AT:
                    body["progress"] = _STAGE_AT[stage]
        if "result" in event:
            body["result"] = event["result"]
        if "error" in event:
            body["error"] = event["error"]
        if isinstance(event.get("payload"), dict):
            # Поздний курсор пересчёта дописывается в нагрузку, чтобы повтор
            # задачи увидел шаг и место, с которого продолжать.
            merged = dict(body.get("payload") or {})
            for key, value in event["payload"].items():
                if isinstance(value, dict) and isinstance(merged.get(key), dict):
                    merged[key] = {**merged[key], **value}
                else:
                    merged[key] = value
            body["payload"] = merged
        if "run_attempt" in event:
            body["run_attempt"] = event["run_attempt"]
        body["updated_at"] = event.get("at", body["updated_at"])
    return body


def is_terminal(status: str) -> bool:
    return status in _TERMINAL


def decision_orphan_evidence(operation: dict) -> dict:
    """A persisted apply stage proves a journal write, not publication."""
    payload = operation.get("payload") or {}
    seq = payload.get("recorded_state_seq")
    if payload.get("stage") == "decisions.apply" and type(seq) is int and seq > 0:
        return {"recorded_state_seq": seq, "publication_status": "unconfirmed"}
    return {}
