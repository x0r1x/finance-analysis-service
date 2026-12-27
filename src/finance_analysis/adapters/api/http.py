"""Общие куски HTTP: актёр, Accept, идемпотентность, заголовки операции."""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse

from finance_analysis.application.acceptance import Accepted
from finance_analysis.application.trace_tail import chosen_trace_media
from finance_analysis.domain.book import Actor
from finance_analysis.domain.kernel import Forbidden, InvalidId, actor_token


def _analysis_trace_item(path: str) -> bool:
    parts = path.split("/")
    return (
        len(parts) == 8
        and parts[1] == "v1"
        and parts[2] == "books"
        and parts[4] == "analyses"
        and parts[6] == "traces"
        and bool(parts[7])
    )


def note_trace_vary(path: str, response):
    """Vary: Accept на каждый ответ следа, включая 406.

    Иначе кэш отдаёт отказ другому Accept.
    https://www.rfc-editor.org/rfc/rfc9110#name-vary
    """

    if _analysis_trace_item(path):
        response.headers["Vary"] = "Accept"
    return response


def accept_ok(path: str, accept: str) -> bool:
    """json везде. markdown — отчёт. SSE — только поток событий.

    След анализа судит конкретный тип и его q, как ``chosen_trace_media``.
    ``application/*`` — старое тело. ``q=0`` и пустой выбор — 406.
    """

    header = accept.lower()
    if path == "/metrics":
        return True
    if _analysis_trace_item(path):
        return chosen_trace_media(accept) is not None
    if (
        "application/json" in header
        or "*/*" in header
        or "application/problem+json" in header
    ):
        return True
    if path.endswith("/report"):
        return "text/markdown" in header
    return (
        path.startswith("/v1/operations/")
        and path.endswith("/events")
        and "text/event-stream" in header
    )


def actor(request: Request) -> Actor:
    """Opaque actor labels for audit, quotas, and idempotency — not authentication.

    Raw ``X-User-Id`` / ``X-Client-Id`` are never verified. Prod must not treat them as
    proof of identity; privileged glossary writes use ``FAS_ADMIN_TOKEN`` instead.
    """

    user = request.headers.get("x-user-id")
    client = request.headers.get("x-client-id")
    if user:
        user = actor_token(user, header="X-User-Id")
    if client:
        client = actor_token(client, header="X-Client-Id")
    return Actor(user_id=user or "anonymous", client_id=client or "anonymous")


def require_admin(request: Request, settings) -> None:
    """Gate privileged writes when ``FAS_ADMIN_TOKEN`` is set.

    Call before idempotency begin so a replay without ``X-Admin-Token`` is 403,
    not a cached admin success.
    """

    expected = settings.fas_admin_token
    if not expected:
        return
    if request.headers.get("x-admin-token") != expected:
        raise Forbidden("нужен токен администратора")


def prefer_async(request: Request) -> bool:
    prefer = (request.headers.get("prefer") or "").lower()
    return "respond-async" in prefer


def route_template(request: Request) -> str:
    route = request.scope.get("route")
    return getattr(route, "path", request.url.path)


def op_headers(result: Accepted) -> dict:
    op_id = result.operation["id"]
    return {
        "Operation-Location": f"/v1/operations/{op_id}",
        "Location": f"/v1/operations/{op_id}",
        "Retry-After": str(result.retry_after),
    }


def idem_key(request: Request) -> str | None:
    return request.headers.get("idempotency-key") or None


def resource_fingerprint(resource_id: str, body: bytes) -> bytes:
    # Проверенные идентификаторы книг и профилей состоят из ASCII без NUL.
    return resource_id.encode("ascii") + b"\0" + body


async def idem_abort(
    support,
    who,
    method,
    route,
    request: Request,
    raw: bytes,
    *,
    owner: str | None = None,
) -> None:
    key = idem_key(request)
    if not key or support is None:
        return
    await support.idem_abort(who, method, route, key, raw, owner=owner)


async def idem_begin(
    support,
    who,
    method,
    route,
    request: Request,
    raw: bytes,
    *,
    owner: str | None = None,
):
    key = request.headers.get("idempotency-key")
    if not key:
        return None
    if len(key) > 200:
        raise InvalidId("Idempotency-Key слишком длинный")
    return await support.idem_begin(who, method, route, key, raw, owner=owner)


async def idem_finish(
    support,
    who,
    method,
    route,
    request: Request,
    raw: bytes,
    response: dict,
    status: int,
    *,
    owner: str | None = None,
) -> None:
    key = request.headers.get("idempotency-key")
    if not key:
        return
    await support.idem_finish(
        who, method, route, key, raw, response, status, owner=owner
    )


def idem_response(
    stored: dict, *, operation_headers: bool = False, request_id: str | None = None
):
    body = stored["response"]
    status = int(stored["http_status"])
    headers = (
        op_headers(Accepted(body)) if operation_headers and status == 202 else None
    )
    media_type = "application/problem+json" if status >= 400 else None
    if media_type is not None and request_id is not None:
        body = {**body, "instance": request_id}
    return JSONResponse(
        body, status_code=status, headers=headers, media_type=media_type
    )
