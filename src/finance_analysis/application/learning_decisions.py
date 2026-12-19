"""Learning: decisions."""

from __future__ import annotations

import json

from finance_analysis.application.learning_support import (
    HUMAN_KINDS,
    add_signal,
    label_is_known,
    lang_of,
    signal,
)
from finance_analysis.domain.mapping import declared_concept
from finance_analysis.domain.periods import normalize_label


async def record_decisions(
    self,
    job_id: str,
    records: list[dict],
    *,
    rows: dict[str, dict],
    bindings: dict[str, dict],
    events: list[dict],
    profile: str | None,
    glossary_version: str,
    package,
) -> dict:
    """Принятые guard решения → сигналы S и примеры (§4.5, §5.11.1). Решения по книге целиком пропускаются."""

    signals: list[dict] = []
    examples: list[dict] = []
    active_examples: dict[str, dict] | None = None
    by_seq = {
        int(event["seq"]): event
        for event in events
        if isinstance(event.get("seq"), int)
    }
    texts: list[str] = []
    for record in records:
        kind = record.get("type")
        key = record.get("binding_key")
        if kind not in HUMAN_KINDS or not key or key == "book" or key not in rows:
            continue
        row = rows[key]
        label = str(row.get("label") or "")
        concept = record.get("value") if isinstance(record.get("value"), str) else None
        actor = (record.get("actor") or {}).get("user_id")
        ref = f"{job_id}:{record.get('seq')}"
        current = bindings.get(key) or {}
        before = declared_concept(current) or None
        common = {
            "actor": actor,
            "evidence_ref": ref,
            "glossary_version": glossary_version,
        }
        if kind == "concept.confirmed" and concept:
            add_signal(
                signals,
                signal(
                    job_id,
                    profile,
                    key,
                    label,
                    concept,
                    "+",
                    "human.confirmed",
                    **common,
                ),
            )
        elif kind == "concept.set" and concept:
            corrected = before and before != concept
            add_signal(
                signals,
                signal(
                    job_id,
                    profile,
                    key,
                    label,
                    concept,
                    "+",
                    "human.corrected" if corrected else "human.confirmed",
                    **common,
                ),
            )
            if corrected:
                add_signal(
                    signals,
                    signal(
                        job_id,
                        profile,
                        key,
                        label,
                        before,
                        "-",
                        "human.rejected",
                        **common,
                    ),
                )
        elif kind == "concept.rejected" and concept:
            add_signal(
                signals,
                signal(
                    job_id,
                    profile,
                    key,
                    label,
                    concept,
                    "-",
                    "human.rejected",
                    **common,
                ),
            )
        elif kind == "concept.ignored":
            add_signal(
                signals,
                signal(
                    job_id,
                    profile,
                    key,
                    label,
                    before,
                    "-",
                    "concept.ignored",
                    **common,
                ),
            )
        evidence = json.loads(current.get("evidence_json") or "{}")
        label_norm = normalize_label(label).strip()
        if label_norm:
            examples.append(
                {
                    "job_id": job_id,
                    "binding_key": key,
                    "seq": int(record.get("seq") or 0),
                    "kind": HUMAN_KINDS[kind],
                    "concept": concept or before,
                    "path_text": str(row.get("label_path_text") or label),
                    "label_norm": label_norm,
                    "candidates_json": json.dumps(
                        evidence, ensure_ascii=False, sort_keys=True
                    ),
                    "profile_id": profile,
                    "glossary_version": glossary_version,
                }
            )
            texts.append(str(row.get("label_path_text") or label))
        superseded = (
            (record.get("supersedes") or {}).get("seq")
            if isinstance(record.get("supersedes"), dict)
            else record.get("supersedes_seq")
        )
        old = by_seq.get(int(superseded)) if isinstance(superseded, int) else None
        if old and old.get("binding_key") and old.get("binding_key") != key:
            old_key = old["binding_key"]
            old_row = rows.get(old_key) or {}
            old_label = str(old_row.get("label") or "")
            old_norm = normalize_label(old_label).strip()
            old_path = str(old_row.get("label_path_text") or old_label)
            if not old_norm:
                if active_examples is None:
                    active_examples = {
                        example["binding_key"]: example
                        for example in await self.examples.active()
                        if example["job_id"] == job_id
                    }
                stored = active_examples.get(old_key)
                if stored is not None:
                    old_norm = stored["label_norm"]
                    old_path = stored["path_text"]
            if old_norm:
                examples.append(
                    {
                        "job_id": job_id,
                        "binding_key": old_key,
                        "seq": int(record.get("seq") or 0),
                        "kind": "superseded",
                        "concept": old.get("value")
                        if isinstance(old.get("value"), str)
                        else None,
                        "path_text": old_path,
                        "label_norm": old_norm,
                        "candidates_json": "{}",
                        "profile_id": profile,
                        "glossary_version": glossary_version,
                    }
                )
                texts.append("")
        if (
            kind in {"concept.confirmed", "concept.set"}
            and concept
            and not label_is_known(package, label)
        ):
            # Метки нет в глоссарии → предложение synonym_of с готовой меткой, без LLM (§5.10.4 п. 7).
            known = (
                [package.concepts[concept].pref.get(lang, "") for lang in ("ru", "en")]
                if concept in package.concepts
                else []
            )
            from finance_analysis.domain.mapping import lexical_relation

            await self.glossary.add_proposal(
                {
                    "type": "synonym_of",
                    "concept": concept,
                    "kind": lexical_relation(label, known),
                    "lang": lang_of(label),
                    "text": label,
                    "origin": "decision",
                    "books": 1,
                    "evidence": {
                        "job_id": job_id,
                        "binding_key": key,
                        "seq": record.get("seq"),
                    },
                }
            )
    vectors = await self._embed_or_none(texts)
    for example, vector in zip(examples, vectors, strict=True):
        example["embedding"] = vector
    if examples:
        await self.examples.append(examples)
    await self._signals(signals)
    return {"signals": len(signals), "examples": len(examples)}


async def proposals_rejected(self, rejected: list[dict]) -> None:
    """reject → сигнал proposal.rejected: метка уходит в обучающий набор NIL (§5.10.4 п. 6)."""

    rows = []
    for item in rejected:
        text = str(item.get("text") or "")
        if not text:
            continue
        add_signal(
            rows,
            signal(
                "glossary",
                None,
                None,
                text,
                item.get("concept"),
                "-",
                "proposal.rejected",
                actor=None,
                evidence_ref=f"proposal:{item.get('id')}",
                glossary_version=None,
            ),
        )
    await self._signals(rows)
