"""Хвост следа: объект в хранилище, указатель в DuckDB, журнал трёх счётчиков.

Запись объекта условная: S3 `PutObject` с `If-None-Match: *`
(https://docs.aws.amazon.com/AmazonS3/latest/API/API_PutObject.html).
Замок — GOVERNANCE, MinIO Object Lock
(https://www.min.io/docs/minio/linux/administration/object-management/object-retention.html).
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

from finance_analysis.domain.calculation import (
    OBJECT_BYTE_LIMIT,
    TraceLimitError,
    fit_object,
    limit_trace,
    retention_policy,
    view_from_evidence,
)
from finance_analysis.domain.kernel import AlreadyExists, InvalidArgument, NotFound

LOG = logging.getLogger("fas.trace")
# Представление книги LLCR того же следа. Старый application/json его не выбирает.
LLCR_TRACE_MEDIA = "application/vnd.fas.analysis-trace.llcr+json"
_JSON_MEDIA = "application/json"
_MISSING = {
    "reason": "pointer_missing",
    "status": "truncated",
    "evidence_complete": False,
    "cited_cells": [],
    "dropped_cell_count": 0,
    "periods": [],
    "fact_uses": [],
}


class TracePublishError(Exception):
    """Сбой публикации следа. Стадия — `put`, `retention` или `pointer`."""

    def __init__(self, stage: str, execution_id: str) -> None:
        super().__init__(stage)
        self.stage = stage
        self.execution_id = execution_id


def prefer_llcr_trace(accept: str | None) -> bool:
    """Книга LLCR, только если её q строго выше прежнего json.

    Нет заголовка, ``application/json``, ``application/*`` и ``*/*`` оставляют
    старое тело. Равенство q тоже. Это согласование одного ресурса, не второй URL.
    https://www.rfc-editor.org/rfc/rfc9110#name-content-negotiation
    """

    return chosen_trace_media(accept) == LLCR_TRACE_MEDIA


def chosen_trace_media(accept: str | None) -> str | None:
    """Конкретное представление и его q. Подстрока типа решением не является.

    ``q=0`` representation не выбирает. Нет ни одного типа с q > 0 — ``None``:
    отдавать ``application/json``, которого клиент не просил, нельзя.
    """

    if accept is None or not str(accept).strip():
        return _JSON_MEDIA
    llcr_q = _media_quality(accept, LLCR_TRACE_MEDIA)
    # application/problem+json — тело ошибки (RFC 9457), не успешный json.
    json_q = _media_quality(accept, _JSON_MEDIA)
    if llcr_q > 0 and llcr_q > json_q:
        return LLCR_TRACE_MEDIA
    if json_q > 0:
        return _JSON_MEDIA
    return None


def llcr_book_key(object_key: str) -> str:
    """Объект книги рядом со следом.

    ``delete_prefix`` ключа следа его не видит: список идёт по каталогу
    с хвостовым слэшем. Удаление следа снимает этот ключ отдельно.
    """

    return f"{object_key}.llcr"


def _media_quality(accept: str, media: str) -> float:
    """q самого конкретного подходящего диапазона. Нет диапазона — 0."""

    type_, _subtype = media.split("/", 1)
    best_spec = -1
    best_q = 0.0
    for name, quality in _accept_qualities(accept):
        if name == media:
            spec = 3
        elif name == f"{type_}/*":
            spec = 2
        elif name == "*/*":
            spec = 1
        else:
            continue
        if spec > best_spec or (spec == best_spec and quality > best_q):
            best_spec = spec
            best_q = quality
    return best_q if best_spec >= 0 else 0.0


def _accept_qualities(accept: str):
    for part in str(accept).split(","):
        bits = [item.strip() for item in part.split(";") if item.strip()]
        if not bits:
            continue
        media = bits[0].lower()
        quality = 1.0
        for bit in bits[1:]:
            if not bit.lower().startswith("q="):
                continue
            try:
                quality = float(bit.split("=", 1)[1])
            except ValueError:
                quality = 0.0
        if quality < 0:
            quality = 0.0
        if quality > 1:
            quality = 1.0
        yield media, quality


def record_llcr_book_unavailable(
    analysis_id: str, execution_id: str, reason: str
) -> None:
    """Книга не опубликована. Заглушка и статус основного следа не меняются."""

    from finance_analysis.application.metrics import LLCR_BOOK_UNAVAILABLE

    LLCR_BOOK_UNAVAILABLE.labels(reason=reason).inc()
    LOG.error(
        "llcr_book_unavailable analysis_id=%s execution_id=%s reason=%s",
        analysis_id,
        execution_id,
        reason,
    )


def record_trace_failure(
    analysis_id: str, execution_id: str, stage: str, exc: BaseException
) -> None:
    """ERROR для повтора: идентификаторы, стадия и тип исключения. Значений нет."""

    from finance_analysis.application.metrics import TRACE_WRITE_FAILURES

    TRACE_WRITE_FAILURES.inc()
    LOG.error(
        "trace_write_failed analysis_id=%s execution_id=%s stage=%s exception_type=%s",
        analysis_id,
        execution_id,
        stage,
        type(exc).__name__,
        exc_info=exc,
    )


def log_trace_metrics(*, cells: int, dropped: int, additions: int) -> None:
    LOG.info(
        "calculation_trace_cells=%s calculation_trace_dropped=%s sums_additions=%s",
        cells,
        dropped,
        additions,
    )


def _trace_payload(
    analysis_id,
    execution_id,
    *,
    periods,
    fact_uses,
    evidence,
    retention,
    moment,
    execution_source,
    actor_fields,
):
    view = (
        view_from_evidence(evidence)
        if evidence is not None
        else limit_trace(periods or [], fact_uses=fact_uses)
    )
    if execution_source is not None:
        view["execution_source"] = execution_source
    for key in (
        "actor_type",
        "actor_id",
        "confirmation_kind",
        "binding_key",
        "state_seq",
        "inputs",
    ):
        if actor_fields is not None and key in actor_fields:
            view[key] = actor_fields[key]
    policy = retention_policy(retention, now=moment)
    dropped = list(view.pop("dropped_cells", []))
    key = _object_key(analysis_id, execution_id)
    envelope = {
        "analysis_id": analysis_id,
        "execution_id": execution_id,
        "dropped_cells": dropped,
    }
    body = fit_object(view, envelope, byte_limit=OBJECT_BYTE_LIMIT)
    return view, body, key, policy


async def _write_trace_object(
    store, pointer, analysis_id, execution_id, key, body, policy
):
    wrote = False
    try:
        await store.put_if_absent(key, body)
        wrote = True
    except AlreadyExists:
        wrote = False
    except Exception as exc:
        raise TracePublishError("put", execution_id) from exc
    if not wrote:
        try:
            found = await store.get(key)
        except Exception as exc:
            raise TracePublishError("put", execution_id) from exc
        if found != body:
            raise TracePublishError("put", execution_id) from InvalidArgument(
                "след с этим execution_id уже записан другим телом"
            )
    slot = "pending_retention" if policy is not None else "pending_commit"
    try:
        pointer.set_state(analysis_id, execution_id, slot)
    except Exception as exc:
        raise TracePublishError("pointer", execution_id) from exc
    return slot


async def _hold_trace_object(pointer, analysis_id, execution_id, key, policy, retainer):
    if policy is None or retainer is None:
        raise TracePublishError("retention", execution_id) from InvalidArgument(
            "для удержания нужен замок объекта"
        )
    try:
        await retainer.hold(key, mode=policy.mode, until=policy.until)
    except Exception as exc:
        raise TracePublishError("retention", execution_id) from exc
    slot = "pending_commit"
    try:
        pointer.set_state(analysis_id, execution_id, slot)
    except Exception as exc:
        raise TracePublishError("pointer", execution_id) from exc
    return slot


async def publish_trace(
    store,
    pointer,
    *,
    analysis_id: str,
    execution_id: str,
    periods: list[dict] | None = None,
    fact_uses: list[dict] | None = None,
    evidence=None,
    retention: str = "analysis",
    sums_additions: int = 0,
    now: datetime | None = None,
    retainer=None,
    execution_source: str | None = None,
    actor_fields: dict | None = None,
    llcr_book=None,
    llcr_fields: dict | None = None,
) -> dict:
    """Резервирует слот, пишет объект, держит замок, затем подтверждает указатель.

    Книга LLCR пишется до ``commit``. Срыв указателя оставляет её на диске:
    сверка подтверждает строку и представление становится читаемым.

    Состояния: `pending_object`, `pending_retention`, `pending_commit`, `committed`.
    Тот же `execution_id` слот повторно не занимает. Сбой оставляет строку:
    без объекта — `pending_object`, без замка — `pending_retention`. Сверка
    не подтверждает строку, пока обязательный замок не пройден.
    """

    moment = now or datetime.now(UTC)
    view, body, key, policy = _trace_payload(
        analysis_id,
        execution_id,
        periods=periods,
        fact_uses=fact_uses,
        evidence=evidence,
        retention=retention,
        moment=moment,
        execution_source=execution_source,
        actor_fields=actor_fields,
    )
    retained = None if policy is None else policy.until.isoformat()
    try:
        slot = pointer.reserve(
            analysis_id,
            execution_id,
            object_key=key,
            evidence_complete=view["evidence_complete"],
            dropped_cell_count=view["dropped_cell_count"],
            retained_until=retained,
        )
    except TraceLimitError:
        raise
    except Exception as exc:
        raise TracePublishError("pointer", execution_id) from exc
    if slot == "committed":
        # Ограничение этой версии: подтверждённый след возвращается как есть.
        # Повтор спутника без пересчёта метрики — работа следующей версии.
        return await read_trace(
            store, pointer, analysis_id=analysis_id, execution_id=execution_id
        )
    if slot in {"reserved", "pending_object", "pending"}:
        slot = await _write_trace_object(
            store, pointer, analysis_id, execution_id, key, body, policy
        )
    if slot in {"pending_retention", "pending_commit"}:
        await _require_same_body(
            store,
            key,
            body,
            execution_id,
            policy=policy,
            retainer=retainer,
        )
    if slot == "pending_retention":
        slot = await _hold_trace_object(
            pointer, analysis_id, execution_id, key, policy, retainer
        )
    row = {
        "analysis_id": analysis_id,
        "execution_id": execution_id,
        "object_key": key,
        "evidence_complete": view["evidence_complete"],
        "dropped_cell_count": view["dropped_cell_count"],
        "retained_until": retained,
        "state": "committed",
    }
    if llcr_book is not None:
        try:
            await publish_llcr_book(
                store,
                pointer,
                analysis_id=analysis_id,
                execution_id=execution_id,
                evidence=llcr_book,
                execution_source=execution_source,
                actor_fields=llcr_fields,
                retention=retention,
                retainer=retainer,
                now=moment,
            )
        except TracePublishError as exc:
            record_llcr_book_unavailable(analysis_id, execution_id, exc.stage)
    try:
        pointer.commit(row)
    except Exception as exc:
        raise TracePublishError("pointer", execution_id) from exc
    additions = sums_additions if evidence is None else evidence.sums_additions
    log_trace_metrics(
        cells=len(view["cited_cells"]),
        dropped=view["dropped_cell_count"],
        additions=additions,
    )
    return view


async def publish_llcr_book(
    store,
    pointer,
    *,
    analysis_id: str,
    execution_id: str,
    evidence,
    execution_source: str | None = None,
    actor_fields: dict | None = None,
    retention: str = "analysis",
    retainer=None,
    now: datetime | None = None,
) -> None:
    """Пишет книгу LLCR отдельно от заглушки. Сбой книги заглушку не откатывает."""

    if (
        getattr(evidence, "metric", None) != "llcr"
        or evidence.evidence_status != "evidence_available"
    ):
        return
    row = pointer.get(analysis_id, execution_id)
    if row is None:
        return
    view = view_from_evidence(evidence)
    if execution_source is not None:
        view["execution_source"] = execution_source
    for key in (
        "actor_type",
        "actor_id",
        "confirmation_kind",
        "binding_key",
        "state_seq",
        "inputs",
    ):
        if actor_fields is not None and key in actor_fields:
            view[key] = actor_fields[key]
    moment = now or datetime.now(UTC)
    policy = retention_policy(retention, now=moment)
    dropped = list(view.pop("dropped_cells", []))
    key = llcr_book_key(row["object_key"])
    envelope = {
        "analysis_id": analysis_id,
        "execution_id": execution_id,
        "dropped_cells": dropped,
    }
    try:
        body = fit_object(view, envelope, byte_limit=OBJECT_BYTE_LIMIT)
    except TraceLimitError:
        await _mark_llcr_unavailable(
            store, key, analysis_id, execution_id, "over_limit"
        )
        record_llcr_book_unavailable(analysis_id, execution_id, "over_limit")
        return
    try:
        await store.put_if_absent(key, body)
    except AlreadyExists:
        await _keep_same_book(store, key, body, analysis_id, execution_id)
    except Exception as exc:
        raise TracePublishError("put", execution_id) from exc
    # Повтор и первая запись ставят один и тот же замок, если режим его требует.
    # https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock.html
    if policy is None:
        return
    if retainer is None:
        await store.delete_prefix(key)
        raise TracePublishError("retention", execution_id) from InvalidArgument(
            "для удержания нужен замок объекта"
        )
    try:
        await retainer.hold(key, mode=policy.mode, until=policy.until)
    except Exception as exc:
        await store.delete_prefix(key)
        raise TracePublishError("retention", execution_id) from exc


async def _keep_same_book(
    store, key: str, body: bytes, analysis_id: str, execution_id: str
) -> None:
    """Повтор той же книги остаётся. Чужое тело не затирает первое."""

    try:
        found = await store.get(key)
    except NotFound as exc:
        raise TracePublishError("put", execution_id) from exc
    if found != body:
        LOG.error(
            "llcr_book_conflict analysis_id=%s execution_id=%s",
            analysis_id,
            execution_id,
        )
        raise TracePublishError("put", execution_id) from InvalidArgument(
            "книга llcr с этим execution_id уже записана другим телом"
        )


async def _mark_llcr_unavailable(
    store, key: str, analysis_id: str, execution_id: str, reason: str
) -> None:
    """Метка вместо книги. Заглушка её не читает: в теле нет ``trace``."""

    body = json.dumps(
        {"analysis_id": analysis_id, "execution_id": execution_id, "reason": reason},
        ensure_ascii=False,
    ).encode()
    try:
        await store.put_if_absent(key, body)
    except AlreadyExists:
        return
    except Exception as exc:
        raise TracePublishError("put", execution_id) from exc


async def llcr_unavailable_reason(
    store, pointer, *, analysis_id: str, execution_id: str
) -> str | None:
    """Почему книги нет. Нет метки — причины нет, заглушка всё равно читается."""

    row = pointer.get(analysis_id, execution_id)
    if row is None or str(row.get("state") or "committed") != "committed":
        return None
    try:
        raw = await store.get(llcr_book_key(row["object_key"]))
    except NotFound:
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or "trace" in payload:
        return None
    reason = payload.get("reason")
    return str(reason) if reason else None


async def read_llcr_book(
    store, pointer, *, analysis_id: str, execution_id: str
) -> dict | None:
    """Книга LLCR подтверждённого следа. Нет объекта — представления нет."""

    row = pointer.get(analysis_id, execution_id)
    if row is None or str(row.get("state") or "committed") != "committed":
        return None
    try:
        raw = await store.get(llcr_book_key(row["object_key"]))
    except NotFound:
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    trace = payload.get("trace") if isinstance(payload, dict) else None
    if not isinstance(trace, dict):
        return None
    if (
        trace.get("metric") != "llcr"
        or trace.get("evidence_status") != "evidence_available"
    ):
        return None
    return trace


async def read_trace(store, pointer, *, analysis_id: str, execution_id: str) -> dict:
    """Компактный DTO. Отброшенные ячейки сюда не возвращаются."""

    payload = await _payload(
        store, pointer, analysis_id=analysis_id, execution_id=execution_id
    )
    trace = payload.get("trace")
    if not isinstance(trace, dict):
        return dict(_MISSING)
    return trace


async def read_trace_archive(
    store, pointer, *, analysis_id: str, execution_id: str
) -> dict:
    """Полный объект, включая `dropped_cells`."""

    payload = await _payload(
        store, pointer, analysis_id=analysis_id, execution_id=execution_id
    )
    if not isinstance(payload.get("trace"), dict):
        return {"dropped_cells": [], "trace": dict(_MISSING)}
    return payload


async def reconcile_traces(store, pointer, *, retainer=None) -> dict:
    """Подтверждает только строку, у которой пройдены все обязательные стадии.

    `pending_retention` и строка с `retained_until` без пройденного замка не становятся
    `committed`. Строка без объекта тоже не подтверждается: она в `unfinished`.
    Старый `pending` без `retained_until` — режим analysis, замок не требовался.
    Спутник LLCR пишется до commit. Подтверждение строки поднимает уже лежащий объект:
    это восстановление нового представления. Нет объекта книги — заглушка всё равно
    подтверждается, если её собственный объект есть.
    Если режим требует Object Lock, спутник не считается опубликованным, пока замок
    не поставлен. sec_17a4 и credit_org_395_1 — GOVERNANCE.
    https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock.html
    """

    present = await _trace_keys(store)
    known = {row["object_key"] for row in pointer.list_all()}
    companions = {llcr_book_key(key) for key in known}
    committed = []
    held = []
    unfinished = []
    for row in pointer.list_all():
        state = row.get("state") or "pending"
        if state == "committed":
            continue
        exists = row["object_key"] in present
        key = row["object_key"]
        lock_pending = state == "pending_retention" or (
            state in {"pending", "pending_object"} and row.get("retained_until")
        )
        if lock_pending or not exists:
            unfinished.append(key)
            if lock_pending and exists:
                held.append(key)
            continue
        if state in {"pending_commit", "pending", "pending_object"}:
            companion = llcr_book_key(key)
            needs_lock = bool(row.get("retained_until")) and companion in present
            if needs_lock and retainer is None:
                unfinished.append(key)
                continue
            if needs_lock:
                await retainer.hold(
                    companion,
                    mode="GOVERNANCE",
                    until=datetime.fromisoformat(row["retained_until"]),
                )
            pointer.commit(row)
            committed.append(key)
    return {
        "orphans": sorted((present - known) - companions),
        "committed": committed,
        "held": held,
        "unfinished": unfinished,
    }


async def delete_analysis_traces(
    store, pointer, analysis_id: str, *, now: datetime | None = None
) -> None:
    """До `retained_until` объект остаётся. После даты удаляются объект и строка."""

    moment = now or datetime.now(UTC)
    for row in pointer.list_analysis(analysis_id):
        if _still_held(row, moment):
            continue
        await store.delete_prefix(row["object_key"])
        await store.delete_prefix(llcr_book_key(row["object_key"]))
        pointer.delete(analysis_id, row["execution_id"])


async def sweep_expired_traces(store, pointer, *, now: datetime) -> int:
    """Отдельный проход: срок вышел, анализ ещё не удаляли."""

    from finance_analysis.application.metrics import TRACE_SWEPT

    removed = 0
    for row in pointer.list_all():
        if _still_held(row, now) or not row.get("retained_until"):
            continue
        await store.delete_prefix(row["object_key"])
        await store.delete_prefix(llcr_book_key(row["object_key"]))
        pointer.delete(row["analysis_id"], row["execution_id"])
        removed += 1
    if removed:
        TRACE_SWEPT.inc(removed)
    return removed


async def _require_same_body(
    store, key: str, body: bytes, execution_id: str, *, policy, retainer
) -> None:
    """Чужое тело — конфликт. Пропавший объект на этой стадии восстанавливается, а не подтверждается."""

    try:
        found = await store.get(key)
    except NotFound:
        await _recover_missing_object(
            store, key, body, execution_id, policy=policy, retainer=retainer
        )
        return
    if found != body:
        raise TracePublishError("put", execution_id) from InvalidArgument(
            "след с этим execution_id уже записан другим телом"
        )


async def _recover_missing_object(
    store, key: str, body: bytes, execution_id: str, *, policy, retainer
) -> None:
    """Пишет тело заново через put_if_absent, сверяет его и ставит замок, если он нужен.

    Возврат из этой функции значит, что объект уже лежит и совпадает с телом.
    Указатель подтверждается только после этого.
    """

    try:
        await store.put_if_absent(key, body)
    except AlreadyExists:
        pass
    except Exception as exc:
        raise TracePublishError("put", execution_id) from exc
    try:
        found = await store.get(key)
    except NotFound as exc:
        raise TracePublishError("put", execution_id) from exc
    if found != body:
        raise TracePublishError("put", execution_id) from InvalidArgument(
            "след с этим execution_id уже записан другим телом"
        )
    if policy is None:
        return
    if retainer is None:
        raise TracePublishError("retention", execution_id) from InvalidArgument(
            "для удержания нужен замок объекта"
        )
    try:
        await retainer.hold(key, mode=policy.mode, until=policy.until)
    except Exception as exc:
        raise TracePublishError("retention", execution_id) from exc


async def _payload(store, pointer, *, analysis_id: str, execution_id: str) -> dict:
    row = pointer.get(analysis_id, execution_id)
    if row is None:
        return {"trace": dict(_MISSING)}
    try:
        payload = json.loads(await store.get(row["object_key"]))
    except NotFound:
        return {"trace": dict(_MISSING)}
    if not isinstance(payload, dict):
        return {"trace": dict(_MISSING)}
    return payload


async def _trace_keys(store) -> set[str]:
    found = set()
    async for item in store.list("traces/"):
        found.add(item.key)
    return found


def _still_held(row: dict, now: datetime) -> bool:
    raw = row.get("retained_until")
    if not raw:
        return False
    moment = datetime.fromisoformat(raw)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment > now


def _object_key(analysis_id: str, execution_id: str) -> str:
    for value in (analysis_id, execution_id):
        if not isinstance(value, str) or not value or "/" in value or "\\" in value:
            raise InvalidArgument("идентификатор следа недопустим")
    return f"traces/{analysis_id}/{execution_id}.json"
