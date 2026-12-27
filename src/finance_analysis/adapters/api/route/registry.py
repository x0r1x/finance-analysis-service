"""Регистрация маршрутов. Общий обвес живёт здесь, пути — в соседних модулях."""

from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import AsyncExitStack, suppress
from functools import partial
from uuid import uuid4

from fastapi import Request
from fastapi.responses import JSONResponse

from finance_analysis.adapters.api.http import (
    idem_abort,
    idem_begin,
    idem_finish,
    idem_key,
    idem_response,
    op_headers,
    require_admin,
    resource_fingerprint,
    route_template,
)
from finance_analysis.adapters.api.http import (
    prefer_async as header_async,
)
from finance_analysis.adapters.api.problems import problem_response
from finance_analysis.adapters.api.route import (
    analyses,
    book_views,
    books,
    glossary,
    metrics_catalog,
    operations,
    profiles,
)
from finance_analysis.application.acceptance import Accepted
from finance_analysis.domain.kernel import (
    DecisionApplyFailed,
    FasError,
    InvalidArgument,
)
from finance_analysis.domain.kernel import job_id as check_job


def _json_object(raw: bytes) -> dict:
    """Возвращает тело запроса как JSON-объект. Пустое тело считается пустым объектом."""

    try:
        body = json.loads(raw) if raw else {}
    except Exception as exc:
        raise InvalidArgument("Тело запроса не является корректным JSON.") from exc
    if not isinstance(body, dict):
        raise InvalidArgument("Тело запроса должно быть JSON-объектом.")
    return body


async def write(
    app,
    settings,
    actor,
    limited,
    request: Request,
    run,
    *,
    service,
    fingerprint=None,
    profile_id: str | None = None,
    admin: bool = False,
):
    # fingerprint(raw, body) добавляет к телу то, что меняет смысл запроса.
    # admin=True: require_admin before idem_begin so replays without token stay 403.
    who = actor(request)
    runtime = await limited(request, who)
    method = request.method
    route = route_template(request)
    raw = b""
    hashed = b""
    pending = False
    try:
        if admin:
            require_admin(request, settings)
        raw = await request.body()
        parsed = _json_object(raw) if fingerprint is not None else None
        hashed = raw if fingerprint is None else fingerprint(raw, parsed)
        if profile_id is not None:
            hashed = resource_fingerprint(profile_id, hashed)
        cached = await idem_begin(runtime, who, method, route, request, hashed)
        if cached is not None:
            response = idem_response(cached)
            if profile_id is not None:
                response.headers["ETag"] = cached["response"]["etag"]
            return response
        pending = bool(request.headers.get("idempotency-key"))
        body = parsed if parsed is not None else _json_object(raw)
        result = await run(service.glossary, body, request.headers.get("if-match"))
        if isinstance(result, Accepted):
            await idem_finish(
                runtime, who, method, route, request, hashed, result.operation, 202
            )
            pending = False
            return JSONResponse(
                result.operation, status_code=202, headers=op_headers(result)
            )
        etag = result.get("etag") if isinstance(result, dict) else None
        encoded = result if isinstance(result, dict) else {"ok": True}
        await idem_finish(runtime, who, method, route, request, hashed, encoded, 200)
        pending = False
        if etag and isinstance(result, dict):
            return JSONResponse(result, headers={"ETag": etag})
        return result
    except BaseException:
        if pending:
            await idem_abort(runtime, who, method, route, request, hashed)
        raise
    finally:
        app.state.inflight -= 1


async def read(app, actor, limited, request: Request, load):
    who = actor(request)
    await limited(request, who)
    try:
        return await load(who)
    finally:
        app.state.inflight -= 1


async def book_get(app, actor, limited, support, job_id: str, request: Request, method):
    checked = check_job(job_id)
    who = actor(request)
    await limited(request, who)
    try:
        async with support().user_inflight(who):
            result = await method(checked, who)
        if isinstance(result, Accepted):
            return JSONResponse(
                result.operation, status_code=202, headers=op_headers(result)
            )
        return result
    finally:
        app.state.inflight -= 1


async def _release_after(completion: asyncio.Task, lease: AsyncExitStack):
    async with lease:
        await asyncio.shield(completion)


async def _calc_run(runtime, settings, service, method, checked, body, who):
    async with AsyncExitStack() as lease:
        await lease.enter_async_context(runtime.user_inflight(who))
        result = await method(
            checked, body, who, wait_sec=settings.sync_deadline_ms / 1000
        )
        if isinstance(result, Accepted) and result.completion is not None:
            service.spawn(_release_after(result.completion, lease.pop_all()))
        return result


async def _calc_respond(
    runtime,
    request: Request,
    *,
    mutating: bool,
    coalesce: bool,
    checked: str,
    route: str,
    raw: bytes,
    body: dict,
    owner,
    who,
    run,
):
    try:
        if mutating or not coalesce:
            result = await run()
        else:
            digest = hashlib.sha256(raw or b"{}").hexdigest()
            flight = f"{checked}:{route}:{digest}:{body.get('async') is True}"
            result = await runtime.singleflight(flight, run)
        if isinstance(result, Accepted):
            await idem_finish(
                runtime,
                who,
                "POST",
                route,
                request,
                raw,
                result.operation,
                202,
                owner=owner,
            )
            return JSONResponse(
                result.operation,
                status_code=202,
                headers=op_headers(result),
            )
        await idem_finish(
            runtime,
            who,
            "POST",
            route,
            request,
            raw,
            result,
            200,
            owner=owner,
        )
        return result
    except DecisionApplyFailed as exc:
        # The journal write was confirmed; freeing this key could
        # start a second application after a dropped HTTP response.
        response = problem_response(exc, request.state.request_id)
        await idem_finish(
            runtime,
            who,
            "POST",
            route,
            request,
            raw,
            json.loads(bytes(response.body)),
            exc.status,
            owner=owner,
        )
        return response
    except BaseException:
        await idem_abort(runtime, who, "POST", route, request, raw, owner=owner)
        raise


async def _observe_after_disconnect(task: asyncio.Task) -> None:
    # После закрытия HTTP некому записать неожиданную ошибку задачи.
    with suppress(FasError):
        await task


async def calc(
    app,
    settings,
    actor,
    limited,
    job_id: str,
    request: Request,
    method,
    *,
    service,
    prefer_async: bool = False,
    mutating: bool = False,
    coalesce: bool = True,
):
    checked = check_job(job_id)
    who = actor(request)
    runtime = await limited(request, who)
    route = route_template(request)
    raw = b""
    pending = False
    key = idem_key(request)
    owner = uuid4().hex if mutating and key else None
    try:
        payload = await request.body()
        raw = resource_fingerprint(checked, payload)
        cached = await idem_begin(
            runtime, who, "POST", route, request, raw, owner=owner
        )
        if cached is not None:
            return idem_response(
                cached,
                operation_headers=mutating,
                request_id=request.state.request_id,
            )
        pending = key is not None
        body = _json_object(payload)
        if prefer_async and header_async(request):
            body = {**body, "async": True}

        async def run():
            return await _calc_run(
                runtime, settings, service, method, checked, body, who
            )

        async def respond():
            return await _calc_respond(
                runtime,
                request,
                mutating=mutating,
                coalesce=coalesce,
                checked=checked,
                route=route,
                raw=raw,
                body=body,
                owner=owner,
                who=who,
                run=run,
            )

        async def protected_response():
            if not key or not owner:
                return await respond()
            # Renewal belongs to the shielded mutation, not to the HTTP connection.
            async with runtime.idem_keepalive(who, "POST", route, key, raw, owner):
                return await respond()

        if not mutating:
            pending = False
            return await respond()
        # Решение может записаться после обрыва HTTP. Резервом ключа владеет
        # задача, которая сохраняет результат, даже если клиент уже отключился.
        task = service.spawn(
            protected_response(), inherit_deadline=True, log_failure=False
        )
        pending = False
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            service.spawn(_observe_after_disconnect(task))
            raise
    except BaseException:
        if pending:
            await idem_abort(runtime, who, "POST", route, request, raw, owner=owner)
        raise
    finally:
        app.state.inflight -= 1


async def findings_read(
    app, actor, limited, support, job_id: str, request: Request, load
):
    checked = check_job(job_id)
    who = actor(request)
    await limited(request, who)
    try:
        async with support().user_inflight(who):
            result = await load(checked, who, dict(request.query_params))
    finally:
        app.state.inflight -= 1
    if isinstance(result, Accepted):
        return JSONResponse(
            result.operation, status_code=202, headers=op_headers(result)
        )
    return result


def register(app, settings, *, actor, limited, support) -> None:
    write_route = partial(write, app, settings, actor, limited)
    read_route = partial(read, app, actor, limited)
    book_get_route = partial(book_get, app, actor, limited, support)
    calc_route = partial(calc, app, settings, actor, limited)
    findings_read_route = partial(findings_read, app, actor, limited, support)

    books.register(
        app, settings, actor=actor, limited=limited, support=support, calc=calc_route
    )
    analyses.register(
        app,
        settings,
        actor=actor,
        limited=limited,
        support=support,
        calc=calc_route,
        findings_read=findings_read_route,
    )
    operations.register(app, settings, actor=actor, limited=limited, support=support)
    glossary.register(app, settings, write=write_route, read=read_route)
    profiles.register(app, write=write_route, read=read_route)
    metrics_catalog.register(app, read=read_route)
    book_views.register(
        app, settings, book_get=book_get_route, read=read_route, op_headers=op_headers
    )
