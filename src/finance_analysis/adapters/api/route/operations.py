"""Операции и поток событий."""

from __future__ import annotations

import asyncio
import contextlib
import json

from fastapi import Request
from fastapi.responses import StreamingResponse

from finance_analysis.adapters.api.deps import ServiceDep
from finance_analysis.application.operations import is_terminal, read_events
from finance_analysis.domain.kernel import NotFound
from finance_analysis.domain.kernel import job_id as check_job


def _resume_after(header: str | None) -> int:
    text = (header or "").strip()
    return int(text) if text.isdigit() else 0


def _sse(event: dict) -> str:
    status = event.get("status")
    if isinstance(status, str) and is_terminal(status):
        name = "done"
    elif event.get("type") == "progress" or event.get("stage"):
        name = "progress"
    else:
        name = "status"
    data = json.dumps(event, ensure_ascii=False, sort_keys=True, default=str)
    return f"id: {event['seq']}\nevent: {name}\ndata: {data}\n\n"


def register(app, settings, *, actor, limited, support) -> None:
    _register_operation_reads(app, actor=actor, limited=limited)
    _register_operation_events(
        app, settings, actor=actor, limited=limited, support=support
    )
    _register_operation_cancel(app, actor=actor, limited=limited)


def _register_operation_reads(app, *, actor, limited) -> None:
    @app.get("/v1/operations/{op_id}")
    async def get_operation(
        op_id: str, request: Request, service: ServiceDep, wait_ms: int = 0
    ):
        who = actor(request)
        await limited(request, who)
        try:
            body = await service.ops.wait_op(op_id, wait_ms)
        finally:
            app.state.inflight -= 1
        return body


def _register_operation_events(app, settings, *, actor, limited, support) -> None:
    @app.get("/v1/operations/{op_id}/events")
    async def operation_events(op_id: str, request: Request, service: ServiceDep):
        if not settings.sse_enabled:
            raise NotFound("SSE выключен")
        who = actor(request)
        await limited(request, who)
        try:
            op = await service.ops.get_op(op_id)
        except Exception:
            app.state.inflight -= 1
            raise

        try:
            return StreamingResponse(
                _operation_stream(op_id, request, service, op, settings, support),
                media_type="text/event-stream",
            )
        finally:
            app.state.inflight -= 1


async def _operation_stream(op_id, request, service, op, settings, support):
    last = _resume_after(request.headers.get("last-event-id"))
    for event in await read_events(service.store, op_id, last):
        yield _sse(event)
        last = int(event["seq"])
        if is_terminal(event.get("status") or ""):
            return
    if is_terminal(op["status"]):
        return
    agen = support().messages(f"fas:op:{op_id}").__aiter__()
    pending: asyncio.Task | None = asyncio.create_task(agen.__anext__())
    probe = True
    try:
        while True:
            if await request.is_disconnected():
                return
            if service.draining:
                yield "retry: 1000\n\n"
                return
            woke = True
            assert pending is not None
            try:
                await asyncio.wait_for(
                    asyncio.shield(pending),
                    timeout=0.05 if probe else settings.sse_heartbeat_sec,
                )
            except TimeoutError:
                woke = False
            except StopAsyncIteration:
                woke = False
                pending = None
            else:
                pending = asyncio.create_task(agen.__anext__())
            for event in await read_events(service.store, op_id, last):
                yield _sse(event)
                last = int(event["seq"])
                if is_terminal(event.get("status") or ""):
                    return
            if pending is None:
                return
            if not woke and not probe:
                yield ": ping\n\n"
            probe = False
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            with contextlib.suppress(
                asyncio.CancelledError, StopAsyncIteration, Exception
            ):
                await pending
        with contextlib.suppress(RuntimeError):
            await agen.aclose()


def _register_operation_cancel(app, *, actor, limited) -> None:
    @app.get("/v1/operations")
    async def list_operations(
        request: Request,
        service: ServiceDep,
        kind: str | None = None,
        job_id: str | None = None,
        status: str | None = None,
    ):
        who = actor(request)
        await limited(request, who)
        try:
            if job_id:
                check_job(job_id)
            rows = await service.ops.list_ops(kind=kind, job_id=job_id, status=status)
        finally:
            app.state.inflight -= 1
        return {"operations": rows}

    @app.post("/v1/operations/{op_id}:cancel")
    async def cancel(op_id: str, request: Request, service: ServiceDep):
        who = actor(request)
        runtime = await limited(request, who)
        try:
            await request.body()
            async with runtime.user_inflight(who):
                return await service.ops.cancel_op(op_id, who)
        finally:
            app.state.inflight -= 1
