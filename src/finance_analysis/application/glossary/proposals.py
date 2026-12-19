"""Предложения глоссария и привязки книг."""

from __future__ import annotations

import json
from collections.abc import (
    Awaitable,
    Callable,
)

from ulid import ULID

from finance_analysis.application.glossary.persistence import (
    INDEX,
    PROPOSALS,
    now,
    shadow_summary,
    write_allowed,
)
from finance_analysis.domain.kernel import (
    InvalidArgument,
    NotFound,
    ProposalDecided,
)
from finance_analysis.domain.periods import (
    apply_ops,
    label_diff,
    normalize_label,
)

PROPOSAL_TYPES = frozenset(
    {"synonym_of", "new_concept_under", "not_a_concept", "book_local"}
)


def _proposal_op(found: dict, text: str) -> dict:
    kind_of = found.get("type") or "synonym_of"
    if kind_of == "synonym_of":
        op = "set_pref" if found["kind"] == "pref" else "add_label"
        return {
            "op": op,
            "concept": found["concept"],
            "kind": found["kind"],
            "lang": found["lang"],
            "text": text,
        }
    if kind_of == "not_a_concept" and isinstance(found.get("concept"), str):
        return {"op": "add_negative", "concept": found["concept"], "text": text}
    raise InvalidArgument(
        "новое понятие и метки профиля принимаются только релизом администратора",
        extra={"id": found["id"], "type": kind_of},
    )


async def add_proposal(self, body: dict) -> dict:
    """Предложение в очередь ревью (§5.10.4). Открытое с тем же ключом обновляется, а не дублируется."""

    if not isinstance(body, dict):
        raise InvalidArgument("предложение должно быть объектом")
    kind_of = body.get("type") or "synonym_of"
    if kind_of not in PROPOSAL_TYPES:
        raise InvalidArgument(
            "type: synonym_of, new_concept_under, not_a_concept или book_local"
        )
    concept = body.get("concept")
    kind = body.get("kind") or ("alt" if kind_of == "synonym_of" else None)
    lang = body.get("lang")
    text = body.get("text")
    if kind_of == "synonym_of" and (
        kind not in {"pref", "alt", "hidden"}
        or not isinstance(concept, str)
        or not isinstance(lang, str)
        or not isinstance(text, str)
    ):
        raise InvalidArgument("предложение: concept, kind, lang, text")
    if kind_of != "synonym_of" and not isinstance(text, str):
        raise InvalidArgument("предложение: нужен text")
    dedupe = body.get("cluster_id") or "|".join(
        [kind_of, str(concept), str(kind), str(lang), normalize_label(str(text))]
    )
    async with self._lock:
        items, etag = await self._proposals()
        current = next(
            (
                item
                for item in items.values()
                if item.get("status") == "open" and item.get("dedupe") == dedupe
            ),
            None,
        )
        proposal = {
            "id": current["id"] if current else str(ULID()),
            "status": "open",
            "type": kind_of,
            "concept": concept,
            "kind": kind,
            "lang": lang,
            "text": text,
            "origin": str(body.get("origin") or "api"),
            "dedupe": dedupe,
            "created_at_utc": current["created_at_utc"] if current else now(),
            "updated_at_utc": now(),
        }
        for extra in (
            "cluster_id",
            "labels",
            "draft",
            "clm",
            "impact",
            "evidence",
            "books",
            "broader",
            "examples",
        ):
            if extra in body:
                proposal[extra] = body[extra]
        items[proposal["id"]] = proposal
        await self._write_json(PROPOSALS, {"items": items}, etag)
    return proposal


async def proposals(
    self, *, status: str | None = None, order_by: str | None = None
) -> dict:
    items, _etag = await self._proposals()
    rows = [
        item
        for item in items.values()
        if status is None or item.get("status") == status
    ]
    if order_by == "impact":
        rows.sort(key=lambda item: (-float(item.get("impact") or 0.0), item["id"]))
    else:
        rows.sort(key=lambda item: item["id"])
    return {"proposals": rows}


async def proposal(self, proposal_id: str) -> dict:
    items, _etag = await self._proposals()
    found = items.get(proposal_id)
    if found is None:
        raise NotFound("предложение не найдено")
    return found


async def decide_proposals(
    self, decisions: list, *, may_commit: Callable[[], Awaitable[bool]] | None = None
) -> dict:
    if not isinstance(decisions, list):
        raise InvalidArgument("decisions должен быть списком")
    async with self._lock:
        items, etag = await self._proposals()
        accepted_ops = []
        results = []
        chosen = []
        for index, item in enumerate(decisions):
            if not isinstance(item, dict):
                raise InvalidArgument("элемент решения не объект")
            found = items.get(item.get("id"))
            if found is None:
                raise NotFound("предложение не найдено")
            if found["status"] != "open":
                raise ProposalDecided(
                    "предложение уже решено", extra={"id": found["id"]}
                )
            choice = item.get("decision")
            if choice not in {"accept", "reject"}:
                raise InvalidArgument("decision: accept или reject")
            text = (
                item["text"]
                if isinstance(item.get("text"), str) and item["text"]
                else found["text"]
            )
            concept = (
                item["concept"]
                if isinstance(item.get("concept"), str) and item["concept"]
                else found.get("concept")
            )
            chosen.append((index, found, choice, text))
            if choice == "accept":
                accepted_ops.append(_proposal_op({**found, "concept": concept}, text))
        release = None
        shadow = None
        if accepted_ops:
            if not await write_allowed(may_commit):
                return {"skipped": True}
            head, head_etag = await self._ensure_locked()
            document = await self._document(head["active"])
            updated = apply_ops(document, accepted_ops)
            diff = label_diff(document, updated)
            origin = (
                "auto"
                if all(
                    found.get("origin") == "auto"
                    for _i, found, c, _t in chosen
                    if c == "accept"
                )
                else "review"
            )
            ready = await self._commit(
                head,
                head_etag,
                updated,
                accepted_ops,
                parent=head["active"],
                source="proposal",
                diff=diff,
                activate=False,
                origin=origin,
                proposals=[found["id"] for _i, found, c, _t in chosen if c == "accept"],
            )
            report = await self._shadow(ready["version"])
            if report is not None:
                shadow = shadow_summary(report)
            if report is None or report.get("passed"):
                if not await write_allowed(may_commit):
                    # Кандидат уже записан. Операцию закрыла проверка зависших операций: голову не активируем.
                    return {"skipped": True}
                fresh, fresh_etag = await self._read()
                release = await self._activate(
                    fresh, fresh_etag, ready["version"], source="proposal"
                )
            else:
                release = {**ready, "activated": False}
        blocked = release is not None and release.get("activated") is False
        for index, found, choice, text in chosen:
            if choice == "accept" and blocked:
                # Гейт не пустил релиз: предложение остаётся открытым, решение можно повторить.
                found["blocked_release"] = (
                    None if release is None else release["version"]
                )
                results.append(
                    {
                        "index": index,
                        "id": found["id"],
                        "status": "open",
                        "blocked": "glossary_regression",
                    }
                )
                continue
            found["text"] = text
            found["status"] = "accepted" if choice == "accept" else "rejected"
            found["decided_at_utc"] = now()
            results.append(
                {"index": index, "id": found["id"], "status": found["status"]}
            )
        await self._write_json(PROPOSALS, {"items": items}, etag)
    return {
        "results": results,
        "release": release,
        "shadow": shadow,
        "rejected": [found for _i, found, choice, _t in chosen if choice == "reject"],
    }


async def note_bindings(self, job_id: str, bindings: list[dict]) -> None:
    async with self._lock:
        try:
            raw = await self.store.get(INDEX)
            index = json.loads(raw)
            etag = (await self.store.stat(INDEX)).etag
        except NotFound:
            index, etag = {"labels": {}}, None
        labels = index.setdefault("labels", {})
        for key, rows in list(labels.items()):
            labels[key] = [row for row in rows if row.get("job_id") != job_id]
            if not labels[key]:
                del labels[key]
        for row in bindings:
            label = row.get("matched_label_id")
            if not label or row.get("source") == "confirmed":
                continue
            labels.setdefault(str(label), []).append(
                {"job_id": job_id, "binding_key": row.get("binding_key")}
            )
        await self._write_json(INDEX, index, etag)


async def jobs(self) -> list[str]:
    found = set()
    try:
        index = json.loads(await self.store.get(INDEX))
    except NotFound:
        index = {}
    for rows in (index.get("labels") or {}).values():
        for row in rows:
            if row.get("job_id"):
                found.add(row["job_id"])
    async for item in self.store.list("books/"):
        parts = item.key.split("/")
        if len(parts) == 3 and parts[0] == "books" and parts[2] == "_head.json":
            found.add(parts[1])
    return sorted(found)
