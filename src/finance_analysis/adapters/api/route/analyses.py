"""Анализы, сравнение, отчёт и находки."""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from finance_analysis.adapters.api.deps import ServiceDep
from finance_analysis.adapters.queue.names import INTERACTIVE
from finance_analysis.application.report import REPORT_FORMATS, choose_format
from finance_analysis.application.trace_tail import LLCR_TRACE_MEDIA, prefer_llcr_trace
from finance_analysis.domain.kernel import job_id as check_job


def register(app, settings, *, actor, limited, support, calc, findings_read) -> None:
    @app.post("/v1/books/{job_id}/analyses")
    async def run_analysis(job_id: str, request: Request, service: ServiceDep):
        async def run(checked, body, who, *, wait_sec):
            return await service.analyses.run(
                checked, body, who, wait_sec=wait_sec, queue=INTERACTIVE
            )

        return await calc(
            job_id,
            request,
            run,
            prefer_async=True,
            coalesce=False,
            service=service,
        )

    @app.post("/v1/books/{job_id}:compare")
    async def compare(job_id: str, request: Request, service: ServiceDep):
        return await calc(
            job_id,
            request,
            service.compare.run,
            prefer_async=True,
            service=service,
        )

    @app.get("/v1/books/{job_id}/analyses")
    async def list_analyses(
        job_id: str,
        request: Request,
        service: ServiceDep,
        type: str | None = None,
        status: str | None = None,
        page_size: int = 50,
        page_token: str | None = None,
    ):
        checked = check_job(job_id)
        who = actor(request)
        await limited(request, who)
        try:
            async with support().user_inflight(who):
                return await service.analyses.history(
                    checked,
                    kind=type,
                    status=status,
                    page_size=page_size,
                    page_token=page_token,
                )
        finally:
            app.state.inflight -= 1

    @app.delete("/v1/books/{job_id}/analyses/{analysis_id}")
    async def delete_analysis(
        job_id: str, analysis_id: str, request: Request, service: ServiceDep
    ):
        checked = check_job(job_id)
        who = actor(request)
        await limited(request, who)
        try:
            async with support().user_inflight(who):
                return await service.analyses.delete(checked, analysis_id)
        finally:
            app.state.inflight -= 1

    @app.get("/v1/books/{job_id}/analyses/{analysis_id}")
    async def get_analysis(
        job_id: str, analysis_id: str, request: Request, service: ServiceDep
    ):
        checked = check_job(job_id)
        who = actor(request)
        await limited(request, who)
        try:
            async with support().user_inflight(who):
                return await service.analyses.result(checked, analysis_id)
        finally:
            app.state.inflight -= 1

    @app.get("/v1/books/{job_id}/analyses/{analysis_id}/report")
    async def get_report(
        job_id: str,
        analysis_id: str,
        request: Request,
        service: ServiceDep,
        format: str | None = None,
    ):
        checked = check_job(job_id)
        who = actor(request)
        fmt = choose_format(format, request.headers.get("accept"), REPORT_FORMATS)
        await limited(request, who)
        try:
            async with support().user_inflight(who):
                body, media = await service.analyses.report(checked, analysis_id, fmt)
        finally:
            app.state.inflight -= 1
        return Response(content=body, media_type=media)

    @app.get("/v1/books/{job_id}/analyses/{analysis_id}/traces")
    async def list_calculation_traces(
        job_id: str,
        analysis_id: str,
        request: Request,
        service: ServiceDep,
    ):
        checked = check_job(job_id)
        who = actor(request)
        await limited(request, who)
        try:
            async with support().user_inflight(who):
                return await service.analyses.traces(checked, analysis_id)
        finally:
            app.state.inflight -= 1

    @app.get("/v1/books/{job_id}/analyses/{analysis_id}/traces/{execution_id}")
    async def get_calculation_trace(
        job_id: str,
        analysis_id: str,
        execution_id: str,
        request: Request,
        service: ServiceDep,
    ):
        checked = check_job(job_id)
        who = actor(request)
        await limited(request, who)
        accept = request.headers.get("accept")
        try:
            async with support().user_inflight(who):
                body = await service.analyses.trace(
                    checked, analysis_id, execution_id, accept=accept
                )
        finally:
            app.state.inflight -= 1
        media = LLCR_TRACE_MEDIA if prefer_llcr_trace(accept) else "application/json"
        return JSONResponse(body, media_type=media, headers={"Vary": "Accept"})

    @app.get("/v1/books/{job_id}/findings")
    async def list_findings(job_id: str, request: Request, service: ServiceDep):
        async def read(checked, who, query):
            return await service.analyses.findings(
                checked, who, query, wait_sec=settings.load_sync_sec
            )

        return await findings_read(job_id, request, read)

    @app.get("/v1/books/{job_id}/findings/{fingerprint}")
    async def explain_finding(
        job_id: str, fingerprint: str, request: Request, service: ServiceDep
    ):
        async def read(checked, who, query):
            return await service.analyses.finding(
                checked,
                fingerprint,
                who,
                query,
                wait_sec=settings.load_sync_sec,
            )

        return await findings_read(job_id, request, read)
