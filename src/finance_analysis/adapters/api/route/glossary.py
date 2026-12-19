"""Маршруты /v1/glossary."""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from finance_analysis.adapters.api.deps import ServiceDep
from finance_analysis.adapters.api.http import actor
from finance_analysis.adapters.queue.names import GLOSSARY
from finance_analysis.application.glossary import (
    check_transition_request,
    state_of,
)
from finance_analysis.domain.kernel import InvalidArgument


def agreed_dry_run(query: str | None, body: dict) -> bool:
    """Берёт флаг пробного прогона из строки запроса и из тела.

    `?dry_run=true` или `false` и поле `dry_run` в теле задают один и тот же
    прогон. В строке запроса это слова true и false без учёта регистра. В теле
    годится только логическое значение: строка `"false"` не считается пробным
    прогоном и не записывает релиз. Если задан только один источник, берётся он.
    Если заданы оба и значения разные, запрос отклоняется. Если не задан ни
    один, релиз записывается по-настоящему.
    """

    from_query = _query_flag(query) if query is not None else None
    if "dry_run" in body:
        from_body = _body_flag(body.get("dry_run"))
        if from_query is not None and from_query is not from_body:
            raise InvalidArgument(
                "Параметр dry_run в строке запроса и в теле запроса имеет разные значения. "
                "Укажите его в одном месте или задайте одинаковые значения."
            )
        return from_body
    return bool(from_query)


def _query_flag(value: object) -> bool:
    if isinstance(value, str):
        token = value.casefold()
        if token == "true":
            return True
        if token == "false":
            return False
    raise InvalidArgument(
        "Параметр dry_run в строке запроса должен иметь значение true или false."
    )


def _body_flag(value: object) -> bool:
    if isinstance(value, bool):
        return value
    raise InvalidArgument(
        "Поле dry_run в теле запроса должно быть логическим значением true или false."
    )


def register(app, _settings, *, write, read) -> None:
    _register_glossary_reads(app, read=read)
    _register_glossary_writes(app, write=write)
    _register_glossary_proposals(app, write=write, read=read)


def _register_glossary_reads(app, *, read) -> None:
    @app.get("/v1/glossary")
    async def glossary_state(request: Request, service: ServiceDep):
        async def load(_who):
            state = await service.glossary.ensure()
            body = state_of(state)
            return JSONResponse(body, headers={"ETag": body["etag"]})

        return await read(request, load)

    @app.get("/v1/glossary/releases")
    async def glossary_releases(request: Request, service: ServiceDep):
        return await read(request, lambda _who: service.glossary.releases())

    @app.get("/v1/glossary/content")
    async def glossary_content(
        request: Request,
        service: ServiceDep,
        version: str | None = None,
        format: str = "json",
    ):
        async def load(_who):
            body, media = await service.glossary.content(version, format)
            return Response(body, media_type=media)

        return await read(request, load)

    @app.get("/v1/glossary/labels")
    async def glossary_labels(request: Request, service: ServiceDep, q: str = ""):
        return await read(request, lambda _who: service.glossary.labels(q))

    @app.get("/v1/glossary/impact")
    async def glossary_impact(request: Request, service: ServiceDep):
        """Deprecated: silent stub removed. Intended contract is `/releases/{version}/impact`."""

        return await read(request, lambda _who: service.glossary.impact())

    @app.get("/v1/glossary/releases/{version}")
    async def glossary_release_one(version: str, request: Request, service: ServiceDep):
        return await read(request, lambda _who: service.glossary.release_view(version))

    @app.get("/v1/glossary/events")
    async def glossary_events(request: Request, service: ServiceDep):
        return await read(request, lambda _who: service.glossary.events())

    @app.get("/v1/glossary/diff")
    async def glossary_diff(
        request: Request, service: ServiceDep, to: str | None = None
    ):
        source = request.query_params.get("from")
        return await read(request, lambda _who: service.glossary.diff(source, to))

    @app.get("/v1/glossary/concepts")
    async def glossary_concepts(request: Request, service: ServiceDep):
        return await read(request, lambda _who: service.glossary.concepts())

    @app.get("/v1/glossary/stats")
    async def glossary_stats(
        request: Request,
        service: ServiceDep,
        to: str | None = None,
        profile_id: str | None = None,
    ):
        start = request.query_params.get("from")
        return await read(
            request,
            lambda _who: service.glossary_stats(
                start=start, end=to, profile_id=profile_id
            ),
        )


def _register_glossary_writes(app, *, write) -> None:
    @app.post("/v1/glossary/bootstrap")
    async def glossary_bootstrap(request: Request, service: ServiceDep):
        async def run(gloss, _body, _match):
            head = await gloss.bootstrap()
            body = state_of(head)
            return {**body, "etag": body["etag"]}

        return await write(request, run, admin=True, service=service)

    @app.post("/v1/glossary:resolve")
    async def glossary_resolve(request: Request, service: ServiceDep):
        return await write(
            request,
            lambda gloss, body, _match: service.resolve_concept(body),
            service=service,
        )

    @app.post("/v1/glossary/releases")
    async def glossary_release(
        request: Request, service: ServiceDep, dry_run: str | None = None
    ):
        def fingerprint(raw: bytes, body: dict) -> bytes:
            # Флаг участвует в ключе идемпотентности. Иначе повтор с тем же телом
            # и другим ?dry_run= вернёт сохранённый ответ и не проверит расхождение.
            flag = agreed_dry_run(dry_run, body)
            mark = b"true" if flag else b"false"
            return raw + b"\ndry_run=" + mark

        async def run(gloss, body, match):
            preview = agreed_dry_run(dry_run, body)
            source = str(body.get("source") or "api")
            if body.get("mode") == "replace":
                return await gloss.release(
                    [],
                    match,
                    dry_run=preview,
                    source=source,
                    document=body.get("document"),
                )
            return await gloss.release(
                body.get("ops") or [], match, dry_run=preview, source=source
            )

        return await write(
            request, run, fingerprint=fingerprint, admin=True, service=service
        )

    @app.post("/v1/glossary/transitions")
    async def glossary_transition(request: Request, service: ServiceDep):
        async def run(gloss, body, match):
            status = str(body.get("status") or "")
            version = body.get("version")
            force = bool(body.get("force"))
            reason = body.get("reason")
            check_transition_request(status, version, force=force, reason=reason)
            await service.reject_glossary_busy()
            await gloss.require_match(match)
            return await service.begin_glossary_transition(
                version,
                status,
                match,
                force=force,
                reason=reason,
                actor=actor(request),
                queue=GLOSSARY,
            )

        return await write(request, run, admin=True, service=service)

    @app.post("/v1/glossary:rollback")
    async def glossary_rollback(request: Request, service: ServiceDep):
        async def run(gloss, _body, match):
            result = await gloss.rollback(match)
            await service.begin_remap()
            return result

        return await write(request, run, admin=True, service=service)


def _register_glossary_proposals(app, *, write, read) -> None:
    @app.post("/v1/glossary/proposals")
    async def glossary_propose(request: Request, service: ServiceDep):
        return await write(
            request,
            lambda gloss, body, _match: gloss.add_proposal(body),
            service=service,
        )

    @app.get("/v1/glossary/proposals")
    async def glossary_proposals(
        request: Request,
        service: ServiceDep,
        status: str | None = None,
        order_by: str | None = None,
    ):
        return await read(
            request,
            lambda _who: service.glossary.proposals(status=status, order_by=order_by),
        )

    @app.get("/v1/glossary/proposals/{proposal_id}")
    async def glossary_proposal(
        proposal_id: str, request: Request, service: ServiceDep
    ):
        return await read(request, lambda _who: service.glossary.proposal(proposal_id))

    @app.post("/v1/glossary/proposals:decide")
    async def glossary_decide(request: Request, service: ServiceDep):
        async def run(gloss, body, _match):
            decisions = body.get("decisions") or []
            accepts = isinstance(decisions, list) and any(
                isinstance(item, dict) and item.get("decision") == "accept"
                for item in decisions
            )
            if accepts:
                return await service.begin_proposal_decision(
                    decisions, actor(request), queue=GLOSSARY
                )
            result = await gloss.decide_proposals(decisions)
            await service.learning.proposals_rejected(result.pop("rejected", []))
            return result

        return await write(request, run, admin=True, service=service)
