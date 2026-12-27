from __future__ import annotations

from finance_analysis.application.service.context import (
    DECISION_KINDS,
    model_type_value,
)
from finance_analysis.domain.audit import actuals_end_value_error
from finance_analysis.domain.book import (
    Actor,
    Head,
)
from finance_analysis.domain.kernel import (
    InvalidArgument,
    NotFound,
    PreconditionFailed,
    fold,
)
from finance_analysis.domain.mapping import (
    depreciation_evidence_error,
    question_id_problem,
)
from finance_analysis.domain.model_types import (
    assignment_error,
    contradicts_signals,
)
from finance_analysis.domain.periods import phase_targets

_BOOK_KINDS = frozenset(
    {"concept.absent", "profile.set", "model_type.set", "actuals_end.set"}
)

_CONCEPT_VALUE = frozenset(
    {"concept.set", "concept.confirmed", "concept.rejected", "concept.absent"}
)


def _acked(item: dict, code: str) -> bool:
    acks = item.get("warnings_ack")
    return item.get("confirm") is True and isinstance(acks, list) and code in acks


def _rejected(index: int, code: str, detail: str) -> dict:
    return {
        "index": index,
        "status": "rejected",
        "record_seq": None,
        "duplicate": False,
        "errors": [{"code": code, "message": detail}],
        "warnings": [],
    }


def _concept_taken(events: list[dict], target: str, concept: str) -> bool:
    for other, event in fold(events).items():
        binding = str(event.get("binding_key") or other)
        if binding == target:
            continue
        if (
            event.get("type") in {"concept.set", "concept.confirmed"}
            and event.get("value") == concept
        ):
            return True
    return False


def _phase_order(
    periods: list[dict], events: list[dict], targets: dict, target: str, value
) -> list[tuple[int, str]] | None:
    if target not in targets:
        return None  # The guard rejects unresolved references via known_targets.
    axis_id, base = targets[target]
    active = phase_targets(periods, events)
    current: dict[str, str] = {}
    for event in fold(events).values():
        if event.get("type") != "phase.set":
            continue
        found = active.get(str(event.get("target") or ""))
        if found and found[0] == axis_id and isinstance(event.get("value"), str):
            current[found[1]] = event["value"]
    current[base] = value
    assignments = []
    for period in periods:
        if period.get("axis_id") != axis_id:
            continue
        key = period.get("period_key_base") or period.get("period_id")
        if key in current:
            assignments.append((int(period["period_index"]), current[key]))
    return assignments


def _decision_evidence(kind, target, phases, evidence):
    if (
        kind == "phase.set"
        and target in phases
        and (target.count("+") > 1 or "phase_coordinate" in (evidence or {}))
    ):
        # The service owns this field. Never trust client-provided coordinates.
        return {**(evidence or {}), "phase_coordinate": list(phases[target])}
    return evidence


async def _write_decisions(
    self,
    job_id: str,
    body: dict,
    actor: Actor,
    if_match: str | None,
) -> tuple[Head, dict]:
    async with self.support.lock(f"book:{job_id}", self.settings.lock_ttl_ms):
        head, _token = await self.books.read_head(job_id)
        if head is None:
            raise NotFound("книга не загружена")
        if if_match:
            token_h = if_match.strip().strip('"')
            if token_h != f"s-{head.state_seq}":
                raise PreconditionFailed(
                    "If-Match не совпал",
                    extra={"state_seq": head.state_seq, "etag": f"s-{head.state_seq}"},
                )
        return head, await self._apply_decisions(job_id, head, body, actor)


def _decision_items(body: dict) -> list:
    items = body.get("decisions")
    if items is None and body.get("kind"):
        items = [body]
    if not isinstance(items, list):
        raise InvalidArgument("decisions должен быть списком")
    return items


def _decision_fields(index, item, seen_concepts, events):
    if not isinstance(item, dict):
        return (
            _rejected(index, "schema_invalid", "элемент не объект"),
            None,
            None,
            None,
            False,
        )
    kind = item.get("kind")
    event_type = DECISION_KINDS.get(kind) if isinstance(kind, str) else None
    if event_type is None:
        return (
            _rejected(index, "schema_invalid", "неизвестный вид решения"),
            None,
            None,
            None,
            False,
        )
    target = item.get("target")
    if event_type in _BOOK_KINDS and (not isinstance(target, str) or not target):
        target = "book"
    if not isinstance(target, str) or not target:
        return _rejected(index, "schema_invalid", "нет цели"), None, None, None, False
    concept = item.get("value") if event_type in _CONCEPT_VALUE else None
    if event_type in _CONCEPT_VALUE and not isinstance(concept, str):
        return (
            _rejected(index, "schema_invalid", "понятие должно быть строкой"),
            None,
            None,
            None,
            False,
        )
    if event_type == "sign.set" and item.get("value") not in {"inflow", "outflow"}:
        return (
            _rejected(index, "schema_invalid", "знак должен быть inflow или outflow"),
            None,
            None,
            None,
            False,
        )
    if (
        isinstance(concept, str)
        and concept in seen_concepts
        and event_type in {"concept.set", "concept.confirmed"}
    ):
        return (
            _rejected(index, "duplicate_in_batch", "понятие повторяется в пакете"),
            None,
            None,
            None,
            False,
        )
    taken = False
    if isinstance(concept, str) and event_type in {"concept.set", "concept.confirmed"}:
        taken = _concept_taken(events, target, concept)
        seen_concepts.add(concept)
    return None, event_type, target, concept, taken


def _decision_supersedes(item):
    supersedes = (
        item.get("supersedes") if isinstance(item.get("supersedes"), dict) else None
    )
    seq = supersedes.get("seq") if supersedes else None
    if (
        supersedes is not None
        and "seq" in supersedes
        and (isinstance(seq, bool) or not isinstance(seq, int))
    ):
        return None
    return supersedes


async def _model_type_decision(self, job_id, head, index, item, events, supersedes):
    problem = assignment_error(
        item.get("value"),
        known=self.model_types.ids,
        max_labels=self.settings.model_type_max_labels,
    )
    if problem:
        return _rejected(index, problem[0], problem[1]), item, supersedes
    previous = model_type_value(events)
    if previous and (not supersedes or supersedes.get("seq") != previous.get("seq")):
        return (
            _rejected(index, "supersede_required", "тип модели уже задан"),
            item,
            supersedes,
        )
    guessed = await self._type_guess(job_id, head)
    if contradicts_signals(
        guessed.scores, str(item["value"]["primary"])
    ) and not _acked(item, "model_type_contradicts_signals"):
        return (
            {
                "index": index,
                "status": "needs_confirm",
                "record_seq": None,
                "duplicate": False,
                "errors": [],
                "warnings": [
                    {
                        "code": "model_type_contradicts_signals",
                        "requires_confirm": True,
                        "params": {
                            "scores": guessed.scores,
                            "primary": item["value"]["primary"],
                        },
                    }
                ],
            },
            item,
            supersedes,
        )
    if supersedes and item.get("expected_seq") is None:
        item = {**item, "expected_seq": supersedes.get("seq")}
    return None, item, supersedes


async def _apply_one_decision(
    self,
    job_id: str,
    head: Head,
    actor: Actor,
    index: int,
    item,
    *,
    periods,
    phases,
    known,
    events,
    seen_concepts: set[str],
    followed: dict[tuple[str, str], int],
) -> tuple[dict, dict | None, list]:
    rejected, event_type, target, concept, taken = _decision_fields(
        index, item, seen_concepts, events
    )
    if rejected is not None:
        return rejected, None, events
    order = None
    if event_type == "actuals_end.set":
        problem = actuals_end_value_error(item.get("value"), periods)
        if problem:
            return _rejected(index, "schema_invalid", problem), None, events
    if event_type == "phase.set":
        known = frozenset(phases)
        order = _phase_order(periods, events, phases, target, item.get("value"))
    supersedes = _decision_supersedes(item)
    if event_type == "model_type.set":
        blocked, item, supersedes = await _model_type_decision(
            self, job_id, head, index, item, events, supersedes
        )
        if blocked is not None:
            return blocked, None, events
    slot = (target, event_type)
    expected = followed[slot] if slot in followed else item.get("expected_seq")
    given_id = item.get("question_id")
    id_problem = question_id_problem(event_type, item.get("value"), job_id, given_id)
    if id_problem:
        return _rejected(index, "schema_invalid", id_problem), None, events
    evidence = item.get("evidence")
    if evidence is not None and not isinstance(evidence, dict):
        return (
            _rejected(index, "schema_invalid", "evidence должен быть объектом"),
            None,
            events,
        )
    if isinstance(concept, str):
        problem = depreciation_evidence_error(
            concept, evidence if isinstance(evidence, dict) else None
        )
        if problem:
            return _rejected(index, "schema_invalid", problem), None, events
    claimed = item.get("actor_type")
    claimed_type = (
        claimed.strip() if isinstance(claimed, str) and claimed.strip() else None
    )
    written = await self.guard.write_decision(
        job_id,
        event_type=event_type,
        target=target,
        value=item.get("value"),
        actor=actor,
        expected_seq=expected,
        request_id=f"{actor.user_id}:{index}:{target}:{event_type}:{item.get('value')}",
        concept=concept if isinstance(concept, str) else None,
        known_targets=known | {"book"} if event_type in _BOOK_KINDS else known,
        phase_order=order,
        concept_taken=taken,
        binding_key=None if target == "book" else target,
        supersedes=supersedes,
        question_id=given_id if isinstance(given_id, str) else None,
        evidence=_decision_evidence(event_type, target, phases, evidence),
        claimed_type=claimed_type,
    )
    if not written.accepted:
        return (
            _rejected(index, written.code or "schema_invalid", written.detail),
            None,
            events,
        )
    if isinstance(concept, str) or event_type in {"phase.set", "model_type.set"}:
        events = await self.guard.read_all(job_id)
    record = written.event or {}
    if isinstance(record.get("seq"), int):
        followed[slot] = record["seq"]
    accepted = {
        "index": index,
        "status": "accepted",
        "record_seq": record.get("seq"),
        "duplicate": written.duplicate,
        "errors": [],
        "warnings": [],
    }
    if record.get("question_id"):
        accepted["question_id"] = record["question_id"]
    return accepted, record, events


async def _apply_decisions(
    self, job_id: str, head: Head, body: dict, actor: Actor
) -> dict:
    items = _decision_items(body)
    periods = [
        period
        for period in await self.books.dataset_rows(job_id, head, "dim_period")
        if period["axis_kind"] == "time"
    ]
    rows = await self.books.dataset_rows(job_id, head, "dim_row")
    known = frozenset(row["binding_key"] for row in rows if row.get("binding_key"))
    phases = phase_targets(periods)
    events = await self.guard.read_all(job_id)
    results = []
    records = []
    seen_concepts: set[str] = set()
    followed: dict[tuple[str, str], int] = {}
    await self._use_active_catalog()
    for index, item in enumerate(items):
        result, record, events = await _apply_one_decision(
            self,
            job_id,
            head,
            actor,
            index,
            item,
            periods=periods,
            phases=phases,
            known=known,
            events=events,
            seen_concepts=seen_concepts,
            followed=followed,
        )
        results.append(result)
        if record is not None:
            records.append(record)
    return {"results": results, "records": records}


apply_decisions = _apply_decisions
write_decisions = _write_decisions
