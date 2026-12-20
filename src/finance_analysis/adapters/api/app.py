"""Оболочка HTTP: middleware, дедлайн и служебные маршруты."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

from finance_analysis.adapters.api.deps import ServiceDep
from finance_analysis.adapters.api.http import (
    accept_ok,
    actor,
    note_trace_vary,
    route_template,
)
from finance_analysis.adapters.api.problems import problem_response
from finance_analysis.adapters.api.route import register as register_routes
from finance_analysis.adapters.logging.context import (
    bind_incoming,
    clear_contextvars,
    resolve_request_id,
)
from finance_analysis.adapters.queue import embedded_workers_ready
from finance_analysis.domain.book import FAS_VERSION, Actor
from finance_analysis.domain.kernel import (
    Deadline,
    DeadlineExceeded,
    DependencyUnavailable,
    FasError,
    InternalError,
    NotAcceptable,
    bind_request_deadline,
    reset_request_deadline,
)
from finance_analysis.settings import Settings

LOG = logging.getLogger(__name__)

REQUESTS = Counter(
    "fas_http_requests_total", "HTTP-запросы", ["method", "path", "status"]
)
LATENCY = Histogram("fas_http_request_seconds", "Длительность HTTP", ["path"])
LOOP_LAG = Gauge("fas_event_loop_lag_seconds", "Задержка event loop")

_SYNC_SKIP = ("/health/", "/metrics", "/v1/operations", "/v1/capabilities")
_HEALTH_PATHS = ("/health/live", "/health/ready", "/metrics")
LOG_HTTP = logging.getLogger("fas.http")


def _job_id_from_path(path: str) -> str | None:
    parts = path.split("/")
    if len(parts) >= 4 and parts[1] == "v1" and parts[2] == "books":
        job = parts[3].split(":")[0]
        return job or None
    return None


def _access_level(
    path: str, status: int, log_health: bool, client_disconnected: bool
) -> int:
    if path in _HEALTH_PATHS and not log_health:
        return logging.DEBUG
    if client_disconnected:
        return logging.INFO
    if status >= 500:
        return logging.ERROR
    if status >= 400:
        return logging.WARNING
    return logging.INFO


def _error_code_of(response) -> str | None:
    body = getattr(response, "body", None)
    if not body:
        return None
    try:
        payload = json.loads(body)
    except (TypeError, ValueError):
        return None
    if isinstance(payload, dict):
        code = payload.get("code")
        return str(code) if code else None
    return None


def _log_http_request(
    request: Request,
    *,
    status: int,
    started: float,
    request_id: str,
    error_code: str | None,
    deadline_ms: int | None,
    client_disconnected: bool,
) -> None:
    settings = request.app.state.settings
    path = request.url.path
    extra = {
        "method": request.method,
        "route": route_template(request),
        "status": status,
        "duration_ms": int((time.perf_counter() - started) * 1000),
        "request_id": request_id,
        "error_code": error_code,
        "job_id": _job_id_from_path(path),
    }
    if deadline_ms is not None:
        extra["deadline_ms"] = deadline_ms
    if client_disconnected:
        extra["client_disconnected"] = True
    LOG_HTTP.log(
        _access_level(path, status, settings.log_health_access, client_disconnected),
        "http_request",
        extra=extra,
    )


def _internal_error(request: Request, exc: Exception) -> JSONResponse:
    request_id = (
        getattr(request.state, "request_id", None)
        or request.headers.get("x-request-id")
        or uuid.uuid4().hex
    )
    template = getattr(request.scope.get("route"), "path", "<unmatched>")
    LOG.exception(
        "Unexpected HTTP error request_id=%s method=%s route=%s",
        request_id,
        request.method,
        template,
        exc_info=exc,
    )
    return problem_response(InternalError("внутренняя ошибка"), request_id)


def _lifespan_for(settings: Settings, service, support):
    @asynccontextmanager
    async def _lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.service = service
        app.state.support = support
        app.state.inflight = 0
        stop = asyncio.Event()

        async def _lag() -> None:
            loop = asyncio.get_running_loop()
            while not stop.is_set():
                started = loop.time()
                await asyncio.sleep(0)
                LOOP_LAG.set(max(0.0, loop.time() - started))
                with suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=0.5)

        task = asyncio.create_task(_lag())
        yield
        stop.set()
        task.cancel()

    return _lifespan


async def _guard(request: Request, call_next):
    settings = request.app.state.settings
    clear_contextvars()
    request_id = resolve_request_id(request.headers.get("x-request-id"))
    bind_incoming(request_id, request.headers.get("traceparent"))
    request.state.request_id = request_id
    path = request.url.path
    started = time.perf_counter()
    error_code = None
    deadline_ms = None
    client_disconnected = False
    status = 500
    try:
        accept = request.headers.get("accept") or "*/*"
        if not accept_ok(path, accept):
            error_code = "not_acceptable"
            status = 406
            response = note_trace_vary(
                path,
                problem_response(
                    NotAcceptable(
                        "допустим application/json", extra={"formats": ["json"]}
                    ),
                    request_id,
                ),
            )
            response.headers["X-Request-Id"] = request_id
            return response
        synchronous = (
            not any(path.startswith(prefix) for prefix in _SYNC_SKIP)
            and ":load" not in path
        )
        limit_ms = settings.sync_deadline_ms
        raw_deadline = request.headers.get("x-fas-deadline-ms")
        explicit = bool(raw_deadline and raw_deadline.strip().isdigit())
        if explicit and raw_deadline is not None:
            limit_ms = max(1, min(int(raw_deadline.strip()), limit_ms))
        bound = bind_request_deadline(
            Deadline.after_ms(limit_ms) if synchronous or explicit else None
        )
        try:
            handler = asyncio.create_task(call_next(request))
        finally:
            reset_request_deadline(bound)
        try:
            if synchronous:
                response = await asyncio.wait_for(handler, timeout=limit_ms / 1000)
            else:
                response = await handler
        except TimeoutError:
            handler.cancel()
            error_code = "deadline_exceeded"
            deadline_ms = limit_ms
            response = problem_response(
                DeadlineExceeded("синхронный дедлайн истёк", extra={"retry_after": 1}),
                request_id,
            )
        except FasError as exc:
            error_code = exc.code
            response = problem_response(exc, request_id)
        except asyncio.CancelledError:
            handler.cancel()
            client_disconnected = True
            status = 499
            raise
        except Exception as exc:  # noqa: BLE001 — граница HTTP
            error_code = "internal_error"
            response = _internal_error(request, exc)
        response.headers["X-Request-Id"] = request_id
        status = response.status_code
        if error_code is None and status >= 400:
            error_code = getattr(request.state, "error_code", None) or _error_code_of(
                response
            )
        template = route_template(request)
        REQUESTS.labels(request.method, template, str(response.status_code)).inc()
        LATENCY.labels(template).observe(time.perf_counter() - started)
        return note_trace_vary(path, response)
    finally:
        _log_http_request(
            request,
            status=status,
            started=started,
            request_id=request_id,
            error_code=error_code,
            deadline_ms=deadline_ms,
            client_disconnected=client_disconnected,
        )
        clear_contextvars()


async def _fas_error(request: Request, exc: FasError):
    request.state.error_code = exc.code
    return problem_response(exc, getattr(request.state, "request_id", "unknown"))


async def _unexpected(request: Request, exc: Exception):
    if isinstance(exc, FasError):
        request.state.error_code = exc.code
        return problem_response(exc, getattr(request.state, "request_id", "unknown"))
    response = _internal_error(request, exc)
    request.scope["fas.fallback_error"] = exc
    return response


def _register_health(app: FastAPI) -> None:
    @app.get("/health/live")
    async def live():
        return {"status": "live"}

    @app.get("/health/ready")
    async def ready(service: ServiceDep):
        body = await service.ready()
        workers = embedded_workers_ready()
        if workers is not None and any(state != "up" for state in workers.values()):
            body["status"] = "degraded"
        body["workers"] = workers if workers is not None else "external"
        code = 200 if body["status"] == "ok" else 503
        return JSONResponse(body, status_code=code)

    @app.get("/metrics")
    async def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


def create_app(settings: Settings, *, service=None, support=None) -> CancelOnDisconnect:
    _lifespan = _lifespan_for(settings, service, support)

    app = FastAPI(
        title="finance-analysis-service",
        version=FAS_VERSION,
        lifespan=_lifespan,
        responses={
            500: {
                "description": "internal_error — внутренняя ошибка, retryable: false",
                "content": {"application/problem+json": {}},
            },
        },
    )
    app.state.settings = settings
    app.state.service = service
    app.state.support = support
    app.state.inflight = 0

    app.middleware("http")(_guard)
    app.exception_handler(FasError)(_fas_error)
    app.exception_handler(Exception)(_unexpected)
    _register_health(app)

    def _support():
        current = app.state.support
        if current is None:
            raise DependencyUnavailable("Redis не подключён")
        return current

    async def _limited(request: Request, who: Actor):
        runtime = _support()
        await runtime.rate_limit(who)
        app.state.inflight += 1
        if app.state.inflight > settings.api_max_inflight:
            app.state.inflight -= 1
            from finance_analysis.domain.kernel import Overloaded

            raise Overloaded("реплика перегружена", extra={"retry_after": 1})
        return runtime

    @app.get("/v1/capabilities")
    async def capabilities(request: Request, service: ServiceDep):
        who = actor(request)
        await _limited(request, who)
        try:
            return service.capabilities()
        finally:
            app.state.inflight -= 1

    register_routes(app, settings, actor=actor, limited=_limited, support=_support)

    wrapped = CancelOnDisconnect(app)
    wrapped.fastapi = app
    return wrapped


async def _feed_disconnect(receive, queue: asyncio.Queue, disconnected: asyncio.Event):
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            disconnected.set()
        await queue.put(message)
        if message["type"] == "http.disconnect":
            return


async def _watch_disconnect(handler: asyncio.Task, disconnected: asyncio.Event) -> None:
    while not handler.done():
        if disconnected.is_set():
            handler.cancel()
            return
        await asyncio.sleep(0.01)


class CancelOnDisconnect:
    """Отменяет обработчик, когда ASGI присылает http.disconnect."""

    fastapi: FastAPI

    def __init__(self, app: FastAPI) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        queue: asyncio.Queue = asyncio.Queue()
        disconnected = asyncio.Event()

        async def inner_receive():
            return await queue.get()

        fallback_error = None
        response_complete = False

        async def forward(message):
            nonlocal fallback_error, response_complete
            await send(message)
            if message["type"] == "http.response.start":
                fallback_error = scope.get("fas.fallback_error")
            elif message["type"] == "http.response.body" and not message.get(
                "more_body", False
            ):
                response_complete = True

        feeder = asyncio.create_task(_feed_disconnect(receive, queue, disconnected))
        handler = asyncio.create_task(self.app(scope, inner_receive, forward))
        watcher = asyncio.create_task(_watch_disconnect(handler, disconnected))
        try:
            await handler
        except asyncio.CancelledError:
            return
        except Exception as exc:
            # Starlette повторно поднимает исключение после ответа резервного обработчика.
            if not response_complete or exc is not fallback_error:
                raise
        finally:
            watcher.cancel()
            feeder.cancel()
