"""Learning: clusters."""

from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter, defaultdict
from datetime import UTC, datetime
from decimal import Decimal

import anyio
from ulid import ULID

from finance_analysis.application.examples import pack_vector, unpack_vector
from finance_analysis.application.learning_support import (
    FACT_SLICE,
    IMPORTANCE_WEIGHT,
    absorb_facts,
    add_signal,
    labeling_from,
    lang_of,
    signal,
    still_unmapped,
)
from finance_analysis.application.mapping_pipeline import EMBED_BATCH, breathe
from finance_analysis.application.prompts import load as prompt_load
from finance_analysis.domain.kernel import Deadline, ModelDegraded
from finance_analysis.domain.periods import normalize_label
from finance_analysis.plugins.labeling import run_all

LOG = logging.getLogger("fas.service")


async def signals(self, rows: list[dict]) -> None:
    if rows:
        await self.signals.append(rows, sub=datetime.now(UTC).strftime("%Y-%m-%d/"))


async def embed_or_none(self, texts: list[str]) -> list[list[float] | None]:
    if self.models.embed is None or not any(texts):
        return [None for _ in texts]
    filled = [text or "-" for text in texts]
    deadline = Deadline.after_ms(self.settings.embed_timeout_sec * 1000 * 2)
    vectors: list[list[float]] = []
    try:
        for start in range(0, len(filled), EMBED_BATCH):
            vectors.extend(
                await self.models.embed.embed(
                    filled[start : start + EMBED_BATCH], deadline=deadline
                )
            )
    except ModelDegraded as exc:
        LOG.warning(
            "model_degraded",
            extra={"stage": exc.stage, "reason": exc.reason, "affected": len(texts)},
        )
        return [None for _ in texts]
    return [
        vector if text else None for vector, text in zip(vectors, texts, strict=True)
    ]


async def labeling(self, prepared, bindings, facts, links, package, identities):
    order: dict = {}
    cell_row: dict = {}
    values: dict = defaultdict(dict)
    batch = list(facts or [])
    for start in range(0, len(batch), FACT_SLICE):
        chunk = batch[start : start + FACT_SLICE]
        await breathe()

        def _absorb(chunk=chunk):
            return absorb_facts(chunk, order, cell_row, values)

        await anyio.to_thread.run_sync(_absorb, limiter=self._cpu)
    return labeling_from(
        prepared, bindings, links, package, identities, values, cell_row, order
    )


async def after_derive(
    self,
    job_id: str,
    *,
    prepared: list[dict],
    bindings: list[dict],
    facts: list[dict],
    links: list[dict],
    embeddings: dict[str, list[float]],
    nearest: dict[str, str | None],
    package,
    glossary_version: str,
    profile: str | None,
    identities: dict[str, list[str]],
) -> dict:
    labeling = await self._labeling(
        prepared, bindings, facts, links, package, identities
    )

    def _votes():
        return run_all(labeling)

    votes = await anyio.to_thread.run_sync(_votes, limiter=self._cpu)
    rows = {row["binding_key"]: row for row in prepared}
    signals: list[dict] = []
    for vote in votes:
        source = rows.get(vote.binding_key)
        if source is None:
            continue
        add_signal(
            signals,
            signal(
                job_id,
                profile,
                vote.binding_key,
                str(source.get("label") or ""),
                vote.concept,
                vote.polarity,
                vote.kind,
                actor="system:lf",
                evidence_ref=f"{job_id}:lf",
                glossary_version=glossary_version,
            ),
        )
    await self._signals(signals)
    totals = await self._totals(facts)
    grand = sum(totals.values()) or Decimal(0)
    unknown = []
    now = datetime.now(UTC)
    for binding in bindings:
        if binding.get("status") != "unknown" or binding.get("source") != "inferred":
            continue
        row = rows.get(binding["binding_key"]) or {}
        label = str(row.get("label") or "")
        label_norm = normalize_label(label).strip()
        if not label_norm:
            continue
        share = (
            float(totals.get(row.get("row_key"), Decimal(0)) / grand) if grand else None
        )
        unknown.append(
            {
                "unmapped_id": str(ULID()),
                "job_id": job_id,
                "binding_key": binding["binding_key"],
                "path_text": str(row.get("label_path_text") or label),
                "label_norm": label_norm,
                "unit": row.get("unit"),
                "importance": binding.get("importance") or "peripheral",
                "value_share": share,
                "nearest_concept": nearest.get(binding["binding_key"]),
                "embed_model": self.embed_model,
                "embedding_f32": pack_vector(embeddings.get(binding["binding_key"])),
                "glossary_version": glossary_version,
                "at_utc": now,
            }
        )
    await self.unmapped.append(unknown)
    return {"signals": len(signals), "unmapped": len(unknown)}


async def cluster_unmapped(self, package) -> dict:
    latest: dict[tuple[str, str], dict] = {}
    for row in await self.unmapped.rows():
        key = (row["job_id"], row["binding_key"])
        if key not in latest or row["unmapped_id"] > latest[key]["unmapped_id"]:
            latest[key] = row
    rows = [row for row in latest.values() if still_unmapped(row, package)]
    with_vectors = [row for row in rows if row.get("embedding_f32")]
    groups: dict[str, list[dict]] = defaultdict(list)
    if with_vectors and self.cluster is not None:
        labels = await self.cluster.cluster(
            [unpack_vector(row["embedding_f32"]) for row in with_vectors],
            min_cluster_size=self.settings.unmapped_min_cluster,
        )
        noise = []
        for row, label in zip(with_vectors, labels, strict=True):
            if label >= 0:
                groups[f"c{label}"].append(row)
            else:
                noise.append(row)
        # Шум HDBSCAN не навязывается в кластер; одинаковая метка из разных книг — уже группа.
        rest = [row for row in rows if not row.get("embedding_f32")] + noise
    else:
        rest = rows
    for row in rest:
        # Без эмбеддингов кластер — одинаковая нормализованная метка.
        groups[f"l:{row['label_norm']}"].append(row)
    created = []
    for _name, members in sorted(groups.items()):
        books = {row["job_id"] for row in members}
        critical = any(row.get("importance") == "critical" for row in members)
        if len(books) < self.settings.propose_min_books and not critical:
            continue
        created.append(await self._propose_cluster(members, package))
    return {"rows": len(rows), "clusters": len(groups), "proposals": len(created)}


async def propose_cluster(self, members: list[dict], package) -> dict:
    texts = Counter(row["path_text"].split(" › ")[-1] for row in members)
    top_label = texts.most_common(1)[0][0]
    nearest = Counter(
        row["nearest_concept"] for row in members if row.get("nearest_concept")
    ).most_common(1)
    concept = nearest[0][0] if nearest else None
    units = Counter(row.get("unit") for row in members if row.get("unit")).most_common(
        1
    )
    cluster_id = (
        "u-"
        + hashlib.sha1(
            "|".join(
                sorted(f"{r['job_id']}:{r['binding_key']}" for r in members)
            ).encode()
        ).hexdigest()[:10]
    )
    impact = sum(
        IMPORTANCE_WEIGHT.get(row.get("importance") or "peripheral", 1.0)
        * float(row.get("value_share") or 0.0)
        for row in members
    )
    impact *= len({row["job_id"] for row in members})
    draft = await self._draft(texts, concept, package)
    choice = await self._choose_type(top_label, texts, concept, package)
    kind_of, target = choice["type"], choice.get("concept") or concept
    body = {
        "type": kind_of,
        "concept": target,
        "kind": "alt" if kind_of == "synonym_of" else None,
        "lang": lang_of(top_label),
        "text": top_label,
        "origin": "cluster",
        "cluster_id": cluster_id,
        "labels": [
            {"text": text, "count": count} for text, count in texts.most_common(20)
        ],
        "books": len({row["job_id"] for row in members}),
        "impact": round(impact, 6),
        "draft": draft,
        "clm": choice.get("clm"),
        "broader": choice.get("broader"),
        "evidence": {
            "unit": units[0][0] if units else None,
            "importance": sorted(
                item
                for item in {row.get("importance") for row in members}
                if item is not None
            ),
        },
    }
    if kind_of == "synonym_of" and not target:
        body["type"] = "new_concept_under"
    return await self.glossary.add_proposal(body)


async def draft(self, texts: Counter, concept: str | None, package) -> dict | None:
    """Черновик LLM: prefLabel ru/en, definition, broader, unit, expected_sign. Только текст."""

    if self.models.llm is None:
        return None
    spec = prompt_load("draft")
    labels = "; ".join(text for text, _count in texts.most_common(10))
    nearest = spec["nearest"].format(concept=concept) if concept else spec["no_nearest"]
    prompt = f"{spec['labels']}{labels}{nearest}{spec['suffix']}"
    try:
        text = await self.models.llm.complete(
            [
                {"role": "system", "content": spec["system"]},
                {"role": "user", "content": prompt},
            ],
            deadline=Deadline.after_ms(self.settings.llm_timeout_sec * 1000),
        )
    except ModelDegraded as exc:
        LOG.warning(
            "model_degraded",
            extra={"stage": exc.stage, "reason": exc.reason, "affected": 1},
        )
        return {"degraded": exc.as_dict()}
    start, end = text.find("{"), text.rfind("}")
    try:
        draft = json.loads(text[start : end + 1]) if start >= 0 else None
    except ValueError:
        draft = None
    return draft if isinstance(draft, dict) else {"text": text[:2000]}


async def choose_type(
    self, label: str, texts: Counter, concept: str | None, package
) -> dict:
    """Тип предложения — выбор CLM (§5.10.4 п. 4): сначала синоним, новое понятие — при существенном отличии."""

    broader = None
    if concept and concept in package.concepts:
        broader = package.concepts[concept].broader or concept
    default = {
        "type": "synonym_of" if concept else "new_concept_under",
        "concept": concept,
        "broader": broader,
    }
    if self.models.clm is None:
        return default
    spec = prompt_load("choose_type")
    criteria = {
        "not_a_concept": spec["not_a_concept"],
        "book_local": spec["book_local"],
    }
    if concept:
        criteria[f"synonym_of:{concept}"] = spec["synonym_of"].format(concept=concept)
    if broader:
        criteria[f"new_concept_under:{broader}"] = spec["new_concept_under"].format(
            broader=broader
        )
    question = {
        "type": {
            "type": "choice",
            "instructions": spec["instructions"],
            "criteria": criteria,
        }
    }
    state = (
        f"{spec['state_prefix']}{'; '.join(text for text, _c in texts.most_common(8))}"
    )
    state = await self._with_shots(label, state)
    try:
        answer = (
            await self.models.clm.choose(
                state,
                question,
                deadline=Deadline.after_ms(self.settings.clm_timeout_sec * 1000),
            )
        )["type"]
    except ModelDegraded as exc:
        LOG.warning(
            "model_degraded",
            extra={"stage": exc.stage, "reason": exc.reason, "affected": 1},
        )
        return default
    kind_of, _sep, target = answer["choice"].partition(":")
    out = {"type": kind_of, "concept": concept, "broader": broader, "clm": answer}
    if kind_of == "new_concept_under":
        out["broader"] = target or broader
    return out
