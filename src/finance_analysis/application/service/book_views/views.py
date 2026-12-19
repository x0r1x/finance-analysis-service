from __future__ import annotations

import logging
from contextlib import suppress

from finance_analysis.application.acceptance import (
    Accepted,
    Freshness,
)
from finance_analysis.application.service.context import (
    BookView,
    model_type_value,
)
from finance_analysis.application.service.context import (
    profile_id as _profile_id,
)
from finance_analysis.domain.book import (
    Actor,
    Head,
    question_digest,
)
from finance_analysis.domain.identities import CashProfileQuery
from finance_analysis.domain.identities.cash_balance_profile import cash_balance_profile
from finance_analysis.domain.kernel import (
    InvalidArgument,
    NotFound,
    PreconditionFailed,
)
from finance_analysis.domain.mapping import (
    concept_questions,
)
from finance_analysis.domain.model_types import (
    decision_labels,
)
from finance_analysis.domain.model_types import effective as model_type_effective

LOG = logging.getLogger("fas.service")


def _builder_warnings(manifest: dict) -> list[dict]:
    warnings = []
    for message in manifest.get("builder_warnings") or []:
        warnings.append(
            {"code": "builder_warning", "params": {"message": str(message)}}
        )
    for item in manifest.get("warnings") or []:
        if isinstance(item, dict) and item.get("code"):
            warnings.append(item)
    return warnings


async def book_view(
    self,
    job_id: str,
    actor: Actor,
    *,
    wait_sec: float,
    min_state_seq: int | None = None,
) -> BookView | Accepted:
    ensured = await self.ensure(job_id, actor, wait_sec=wait_sec)
    if isinstance(ensured, Accepted):
        return ensured
    fresh = isinstance(ensured, Freshness)
    head = ensured.head if fresh else ensured
    if min_state_seq is not None and (head is None or head.state_seq < min_state_seq):
        op = await self.ops.create_op(
            "book.read", job_id, actor, {"min_state_seq": min_state_seq}
        )
        return Accepted(op)
    return await self.describe(job_id, head, fresh=fresh)


async def describe(self, job_id: str, head: Head | None, *, fresh: bool) -> BookView:
    if head is None:
        return BookView(
            {
                "job_id": job_id,
                "loaded": False,
                "builder_ref": None,
                "build_key": None,
                "state_seq": None,
                "derive_key": None,
                "semantic_model_version": None,
                "semantic_model_source": None,
                "profile": None,
                "coverage_summary": {"status": "unknown"},
                "build_count": 0,
                "active_operations": [],
                "versions": {},
                "is_latest": None,
                "warnings": [{"code": "freshness_unknown", "params": {}}],
                "mdl_version": None,
                "fence": None,
            }
        )
    warnings = [{"code": "freshness_unknown", "params": {}}] if fresh else []
    builds = [item.key async for item in self.store.list(f"books/{job_id}/_builds")]
    manifest = await self.books.manifest(job_id, head.build_key)
    warnings.extend(_builder_warnings(manifest))
    versions = dict(head.versions)
    stored_smv = versions.get("semantic_model")
    if stored_smv:
        smv_source = "stored"
    else:
        # Старые книги без pin: оценка по текущим каталогам, не pin материализации.
        estimated = await self.ensure_semantic_model(versions.get("glossary"))
        versions["semantic_model"] = estimated
        versions["semantic_model_estimated"] = True
        smv_source = "estimated"
        warnings.append(
            {
                "code": "semantic_model_estimated",
                "params": {
                    "glossary": versions.get("glossary"),
                    "semantic_model": estimated,
                },
            }
        )
    body = {
        "job_id": job_id,
        "loaded": True,
        "builder_ref": manifest.get("builder_ref"),
        "build_key": head.build_key,
        "state_seq": head.state_seq,
        "derive_key": head.derive_key,
        "semantic_model_version": versions.get("semantic_model"),
        "semantic_model_source": smv_source,
        "profile": {
            "id": head.versions.get("profile", "p-0"),
            "version": head.versions.get("profile", "p-0"),
        },
        "coverage_summary": {"status": "unknown"},
        "build_count": len([item for item in builds if item.endswith(".json")]),
        "active_operations": [],
        "versions": versions,
        "is_latest": None if fresh else True,
        "warnings": warnings,
        "mdl_version": head.mdl_version,
        "fence": head.fence,
    }
    body.update(await self._coverage_public(job_id, head))
    return BookView(body, warnings)


async def _coverage_public(self, job_id: str, head: Head) -> dict:
    try:
        bindings = await self.books.dataset_rows(job_id, head, "bindings")
    except (NotFound, StopIteration):
        bindings = []
    counts: dict[str, int] = {}
    critical_unknown = 0
    for row in bindings:
        status = str(row.get("status") or "unknown")
        counts[status] = counts.get(status, 0) + 1
        if status == "unknown" and row.get("importance") == "critical":
            critical_unknown += 1
    # shortcut: глубина critical/component не обходится, covered = 1 пока нет critical
    covered = 1.0 if critical_unknown == 0 else 0.0
    return {
        "row_coverage": counts,
        "critical_path": {"covered": covered},
        "critical_unknown": critical_unknown,
    }


async def _rows_or_accepted(
    self, job_id: str, head: Head, dataset: str, actor: Actor, kind: str
):
    try:
        return await self.books.dataset_rows(job_id, head, dataset)
    except (NotFound, StopIteration):
        op = await self.ops.create_op(kind, job_id, actor, {"dataset": dataset})
        return Accepted(op)


async def semantics_view(
    self, job_id: str, actor: Actor, *, wait_sec: float
) -> dict | Accepted:
    head = await self.books.head_ready(job_id, actor, wait_sec)
    if isinstance(head, Accepted):
        return head
    rows = await self._rows_or_accepted(
        job_id, head, "row_semantics", actor, "semantics"
    )
    if isinstance(rows, Accepted):
        return rows
    periods = await self.books.dataset_rows(job_id, head, "dim_period")
    try:
        semantics = await self.books.dataset_rows(job_id, head, "period_semantics")
    except (NotFound, StopIteration):
        semantics = []
    phase_of = {
        (row["axis_id"], row["period_id"]): row.get("phase") for row in semantics
    }
    return {
        "build_key": head.build_key,
        "rows": rows,
        "periods": [
            {
                "axis_id": row["axis_id"],
                "period_id": row["period_id"],
                "marker_class": row.get("marker_class"),
                "phase": phase_of.get((row["axis_id"], row["period_id"])),
            }
            for row in periods
        ],
    }


async def cash_balance_profile_view(
    self,
    job_id: str,
    actor: Actor,
    *,
    wait_sec: float,
    query: CashProfileQuery,
) -> dict | Accepted:
    head = await self.books.head_ready(job_id, actor, wait_sec)
    if isinstance(head, Accepted):
        return head
    try:
        rows = await self.books.dataset_rows(job_id, head, "dim_row")
        periods = await self.books.dataset_rows(job_id, head, "dim_period")
        facts = await self.books.dataset_rows(job_id, head, "fact_observation")
    except (NotFound, StopIteration) as exc:
        raise PreconditionFailed(
            "Нет опубликованной проекции для профиля остатков"
        ) from exc
    links = []
    if query.before_row_key and query.after_row_key:
        with suppress(NotFound, StopIteration):
            # Межблочная пара без подтверждения не сопоставляется.
            links = await self.books.dataset_rows(job_id, head, "graph_links")
    return {
        "build_key": head.build_key,
        **cash_balance_profile(rows, facts, periods, links, query),
    }


async def mapping_view(
    self, job_id: str, actor: Actor, *, wait_sec: float, query: dict | None = None
) -> dict | Accepted:
    head = await self.books.head_ready(job_id, actor, wait_sec)
    if isinstance(head, Accepted):
        return head
    rows = await self._rows_or_accepted(job_id, head, "bindings", actor, "mapping")
    if isinstance(rows, Accepted):
        return rows
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return {
        "build_key": head.build_key,
        "rows": filter_bindings(rows, query),
        "counts": counts,
    }


async def resolve_model_type(self, job_id: str, head: Head):
    """Действующий тип: факт книги, вывод по правилам, профиль. Score пишется в лог."""

    guessed = await self._type_guess(job_id, head)
    events = await self.guard.read_all(job_id)
    profile_id = _profile_id(events)
    body = await self.glossary.profile_body(profile_id) if profile_id else None
    default = body.get("model_type_default") if isinstance(body, dict) else None
    if not isinstance(default, dict):
        default = None
    verdict = model_type_effective(
        guessed,
        confirmed=model_type_value(events),
        profile_default=default,
        profile_version=head.versions.get("profile"),
    )
    LOG.info(
        "model_type job=%s scores=%s source=%s primary=%s",
        job_id,
        guessed.scores,
        verdict.source,
        verdict.primary,
    )
    return verdict


async def _profile_dscr_variant(self, job_id: str) -> str | None:
    """Поле `dscr_variant`, иначе составной вариант определения.

    Явный состав числителя и знаменателя след не подменяет. Поле `dscr_variant`
    задаёт `cash_covenant`. То же имя в `dscr_definition.variant` след не берёт.
    """

    events = await self.guard.read_all(job_id)
    profile_id = _profile_id(events)
    if not profile_id:
        return None
    body = await self.glossary.profile_body(profile_id)
    if not isinstance(body, dict):
        return None
    named = body.get("dscr_variant")
    if isinstance(named, str) and named:
        return named
    raw = body.get("dscr_definition")
    if not isinstance(raw, dict) or "numerator" in raw or "denominator" in raw:
        return None
    name = raw.get("variant")
    if not isinstance(name, str) or not name or name == "cash_covenant":
        return None
    return name


async def questions_view(
    self, job_id: str, actor: Actor, *, wait_sec: float
) -> dict | Accepted:
    head = await self.books.head_ready(job_id, actor, wait_sec)
    if isinstance(head, Accepted):
        return head
    mapped = await self.mapping_view(job_id, actor, wait_sec=wait_sec)
    if isinstance(mapped, Accepted):
        return mapped
    verdict = await self.resolve_model_type(job_id, head)
    labels = decision_labels(verdict)
    events = await self.guard.read_all(job_id)
    try:
        dim_rows = await self.books.dataset_rows(job_id, head, "dim_row")
    except (NotFound, StopIteration):
        dim_rows = []
    package = await self._book_package(
        str(head.versions.get("glossary") or "none"), events
    )
    questions = concept_questions(
        job_id=job_id,
        bindings=mapped["rows"],
        rows=dim_rows,
        events=events,
        catalog=self.model_types,
        labels=labels,
        concepts=package.concepts,
        limit=self.settings.question_max_candidates,
    )
    if verdict.source == "unresolved":
        digest = question_digest("model_type", "book", job_id)
        questions.insert(
            0,
            {
                "question_id": digest,
                "kind": "model_type",
                "subject": "book",
                "scope": job_id,
                "reason": verdict.reason or "unknown",
                "candidates": [
                    {
                        "label": item.type_id,
                        "score": item.score,
                        "reasons": list(item.reasons),
                    }
                    for item in verdict.candidates
                ],
            },
        )
    return {
        "questions": questions,
        "build_key": mapped["build_key"],
        "model_type": verdict.as_dict(),
    }


async def coverage_view(
    self, job_id: str, actor: Actor, *, wait_sec: float
) -> dict | Accepted:
    head = await self.books.head_ready(job_id, actor, wait_sec)
    if isinstance(head, Accepted):
        return head
    rows = await self._rows_or_accepted(job_id, head, "coverage", actor, "coverage")
    if isinstance(rows, Accepted):
        return rows
    public = await self._coverage_public(job_id, head)
    return {"build_key": head.build_key, "rows": rows, **public}


_MAPPING_QUERY = frozenset({"status", "concept", "importance", "q"})


def filter_bindings(rows: list[dict], query: dict | None) -> list[dict]:
    """Строки mapping по status, concept, importance и подстроке q. counts считаются до фильтра."""

    if not query:
        return rows
    unknown = sorted(set(query) - _MAPPING_QUERY)
    if unknown:
        raise InvalidArgument(
            "неизвестный фильтр mapping",
            extra={"fields": unknown, "supported": sorted(_MAPPING_QUERY)},
        )
    status = query.get("status") or None
    concept = query.get("concept") or None
    importance = query.get("importance") or None
    needle = str(query.get("q") or "").casefold()
    found = []
    for row in rows:
        if status and row.get("status") != status:
            continue
        if concept and concept not in {
            row.get("concept"),
            row.get("effective_concept"),
        }:
            continue
        if importance and row.get("importance") != importance:
            continue
        if needle and needle not in str(row.get("label_path_text") or "").casefold():
            continue
        found.append(row)
    return found


coverage_public = _coverage_public
profile_dscr_variant = _profile_dscr_variant
rows_or_accepted = _rows_or_accepted
