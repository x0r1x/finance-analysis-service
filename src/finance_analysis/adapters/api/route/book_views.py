"""Представления книги: семантика, привязка, вопросы, покрытие, решения."""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse

from finance_analysis.adapters.api.deps import ServiceDep
from finance_analysis.adapters.queue.names import INTERACTIVE
from finance_analysis.domain.identities import CashProfileQuery
from finance_analysis.domain.kernel import job_id as check_job


def register(app, settings, *, book_get, read, op_headers) -> None:
    @app.get("/v1/books/{job_id}/semantics")
    async def book_semantics(job_id: str, request: Request, service: ServiceDep):
        return await book_get(
            job_id,
            request,
            lambda checked, who: service.semantics_view(
                checked, who, wait_sec=settings.load_sync_sec
            ),
        )

    @app.get("/v1/books/{job_id}/mapping")
    async def book_mapping(job_id: str, request: Request, service: ServiceDep):
        return await book_get(
            job_id,
            request,
            lambda checked, who: service.mapping_view(
                checked,
                who,
                wait_sec=settings.load_sync_sec,
                query=dict(request.query_params),
            ),
        )

    @app.get("/v1/books/{job_id}/cash-balance-profile")
    async def book_cash_balance_profile(
        job_id: str,
        request: Request,
        service: ServiceDep,
        row_key: str | None = None,
        before_row_key: str | None = None,
        after_row_key: str | None = None,
        axis_id: str | None = None,
        start_period: str | None = None,
        end_period: str | None = None,
    ):
        query = CashProfileQuery(
            row_key=row_key,
            before_row_key=before_row_key,
            after_row_key=after_row_key,
            axis_id=axis_id,
            start_period=start_period,
            end_period=end_period,
        )
        return await book_get(
            job_id,
            request,
            lambda checked, who: service.cash_balance_profile_view(
                checked,
                who,
                wait_sec=settings.load_sync_sec,
                query=query,
            ),
        )

    @app.get("/v1/books/{job_id}/questions")
    async def book_questions(job_id: str, request: Request, service: ServiceDep):
        return await book_get(
            job_id,
            request,
            lambda checked, who: service.questions_view(
                checked, who, wait_sec=settings.load_sync_sec
            ),
        )

    @app.get("/v1/books/{job_id}/coverage")
    async def book_coverage(job_id: str, request: Request, service: ServiceDep):
        return await book_get(
            job_id,
            request,
            lambda checked, who: service.coverage_view(
                checked, who, wait_sec=settings.load_sync_sec
            ),
        )

    @app.get("/v1/books/{job_id}/metrics/{metric_id}/trace")
    async def book_metric_trace(
        job_id: str,
        metric_id: str,
        request: Request,
        service: ServiceDep,
        variant: str | None = None,
    ):
        return await book_get(
            job_id,
            request,
            lambda checked, who: service.metric_trace_view(
                checked,
                metric_id,
                who,
                wait_sec=settings.load_sync_sec,
                variant=variant,
            ),
        )

    @app.get("/v1/books/{job_id}/decisions")
    async def book_decisions(
        job_id: str,
        request: Request,
        service: ServiceDep,
        page_size: int = 50,
        page_token: str | None = None,
    ):
        checked = check_job(job_id)
        return await read(
            request,
            lambda _who: service.list_decisions(
                checked, page_size=page_size, page_token=page_token
            ),
        )

    @app.post("/v1/books/{job_id}/mapping:infer")
    async def mapping_infer(job_id: str, request: Request, service: ServiceDep):
        checked = check_job(job_id)
        result = await read(
            request, lambda who: service.infer_mapping(checked, who, queue=INTERACTIVE)
        )
        return JSONResponse(
            result.operation, status_code=202, headers=op_headers(result)
        )
