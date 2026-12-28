"""Книга, сборки и расчёты по уже загруженным числам."""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse

from finance_analysis.adapters.api.deps import ServiceDep
from finance_analysis.adapters.api.http import (
    idem_abort,
    idem_begin,
    idem_finish,
    idem_key,
    idem_response,
    op_headers,
    prefer_async,
    resource_fingerprint,
)
from finance_analysis.application.acceptance import Accepted, Freshness
from finance_analysis.domain.kernel import InvalidArgument
from finance_analysis.domain.kernel import build_key as check_build
from finance_analysis.domain.kernel import job_id as check_job


def register(app, settings, *, actor, limited, support, calc) -> None:
    _register_book_load(app, settings, actor=actor, limited=limited, support=support)
    _register_book_reads(app, settings, actor=actor, limited=limited, support=support)
    _register_book_calcs(app, calc=calc)


def _register_book_load(app, settings, *, actor, limited, support) -> None:
    @app.post("/v1/books/{job_id}:load")
    async def load_book(job_id: str, request: Request, service: ServiceDep):
        checked = check_job(job_id)
        who = actor(request)
        runtime = await limited(request, who)
        method, route = "POST", "/v1/books/{job_id}:load"
        raw = b""
        pending = False
        try:
            raw = resource_fingerprint(checked, await request.body())
            cached = await idem_begin(runtime, who, method, route, request, raw)
            if cached is not None:
                return idem_response(cached)
            pending = idem_key(request) is not None
            async with runtime.user_inflight(who):
                result = await service.ensure(
                    checked,
                    who,
                    wait_sec=settings.load_sync_sec,
                    prefer_async=prefer_async(request),
                )
            if isinstance(result, Accepted):
                response = JSONResponse(
                    result.operation, status_code=202, headers=op_headers(result)
                )
                await idem_finish(
                    runtime, who, method, route, request, raw, result.operation, 202
                )
                pending = False
                return response
            if isinstance(result, Freshness):
                view = await service.describe(checked, result.head, fresh=True)
            else:
                view = await service.describe(checked, result, fresh=False)
            if isinstance(view, Accepted):
                response = JSONResponse(
                    view.operation, status_code=202, headers=op_headers(view)
                )
                await idem_finish(
                    runtime, who, method, route, request, raw, view.operation, 202
                )
                pending = False
                return response
            await idem_finish(runtime, who, method, route, request, raw, view.body, 200)
            pending = False
            return view.body
        except BaseException:
            if pending:
                await idem_abort(runtime, who, method, route, request, raw)
            raise
        finally:
            app.state.inflight -= 1


def _register_book_reads(app, settings, *, actor, limited, support) -> None:
    @app.get("/v1/books/{job_id}/builds")
    async def list_builds(
        job_id: str,
        request: Request,
        service: ServiceDep,
        page_size: int = 50,
        page_token: str | None = None,
    ):
        checked = check_job(job_id)
        who = actor(request)
        await limited(request, who)
        try:
            if page_size < 1 or page_size > 1000:
                raise InvalidArgument("page_size должен быть от 1 до 1000")
            async with support().user_inflight(who):
                return await service.list_builds(
                    checked, page_size=page_size, page_token=page_token
                )
        finally:
            app.state.inflight -= 1

    @app.get("/v1/books/{job_id}/builds/{build_key}")
    async def get_build(
        job_id: str, build_key: str, request: Request, service: ServiceDep
    ):
        checked = check_job(job_id)
        build = check_build(build_key)
        who = actor(request)
        await limited(request, who)
        try:
            async with support().user_inflight(who):
                return await service.get_build(checked, build)
        finally:
            app.state.inflight -= 1

    @app.get("/v1/books/{job_id}")
    async def get_book(
        job_id: str,
        request: Request,
        service: ServiceDep,
        min_state_seq: int | None = None,
    ):
        checked = check_job(job_id)
        who = actor(request)
        await limited(request, who)
        try:
            async with support().user_inflight(who):
                view = await service.book_view(
                    checked,
                    who,
                    wait_sec=settings.load_sync_sec,
                    min_state_seq=min_state_seq,
                )
        finally:
            app.state.inflight -= 1
        if isinstance(view, Accepted):
            return JSONResponse(
                view.operation, status_code=202, headers=op_headers(view)
            )
        return view.body


def _register_book_calcs(app, *, calc) -> None:
    @app.post("/v1/books/{job_id}/series")
    async def series(job_id: str, request: Request, service: ServiceDep):
        return await calc(job_id, request, service.queries.series, service=service)

    @app.post("/v1/books/{job_id}/slice")
    async def slice_route(job_id: str, request: Request, service: ServiceDep):
        return await calc(job_id, request, service.queries.slice, service=service)

    @app.post("/v1/books/{job_id}/expression")
    async def expression(job_id: str, request: Request, service: ServiceDep):
        return await calc(job_id, request, service.queries.expression, service=service)

    @app.post("/v1/books/{job_id}/periods:resolve")
    async def periods(job_id: str, request: Request, service: ServiceDep):
        return await calc(job_id, request, service.resolve_periods, service=service)

    @app.post("/v1/books/{job_id}/decisions")
    async def decisions(job_id: str, request: Request, service: ServiceDep):
        header = request.headers.get("if-match")

        async def method(checked, body, who, *, wait_sec: float):
            return await service.submit_decisions(
                checked, body, who, wait_sec=wait_sec, if_match=header
            )

        return await calc(job_id, request, method, mutating=True, service=service)
