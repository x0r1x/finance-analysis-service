"""Конвейер привязки со стадиями моделей (§5.5): GlossaryExpand → Recall → kNN → Rerank → Adjudicate.

Модели меняют только ранжирование и признаки; статус решают domain.mapping.decide и калибратор.
Любой отказ модели — деградация стадии с `degraded: {stage, reason}` в evidence, а не ошибка.
"""

from __future__ import annotations

import asyncio
import logging
import re
import weakref
from dataclasses import dataclass, field, replace

import numpy as np

from finance_analysis.application.ports import Models
from finance_analysis.application.prompts import load as prompt_load
from finance_analysis.domain.kernel import Deadline, ModelDegraded
from finance_analysis.domain.mapping import (
    Calibrator,
    Candidate,
    RowEvidence,
    apply_temperature,
    heuristic_probability,
    lexical_hit,
)
from finance_analysis.domain.periods import GlossaryPackage

EMBED_BATCH = 64
LOG = logging.getLogger("fas.service")


async def _score_targets(rows, package, skip):
    targets = []
    for index, row in enumerate(rows):
        if index % 100 == 0:
            await _breathe()
        if (
            row.get("kind") == "fact"
            and not row.get("excluded")
            and row["binding_key"] not in skip
            and lexical_hit(row, package) is None
            and len(package.ambiguous_hits(str(row.get("label") or ""))) < 2
        ):
            targets.append(row)
    return targets


async def _score_texts(targets, package):
    texts = []
    for index, row in enumerate(targets):
        if index % 1000 == 0:
            await _breathe()
        texts.append(expand(row_text(row), package))
    return texts


async def _breathe() -> None:
    """Отдать цикл таймеру. sleep(0) ставит задачу впереди него, и заходы слипаются."""

    loop = asyncio.get_running_loop()
    future = loop.create_future()
    loop.call_later(0, future.set_result, None)
    await future


CLM_GAP = 0.1
CLM_MAX_CRITERIA = 8
CLM_RESERVE_SEC = (
    1.0  # Не начинать вызов, если до дедлайна книги осталось меньше этой паузы.
)


@dataclass
class _BookBudget:
    """Потолок вызовов CLM на один прогон привязки. Следующий прогон начинает с нуля."""

    limit: int
    used: int = 0
    exhausted: bool = False

    async def reserve(self) -> None:
        if self.used >= self.limit:
            self.exhausted = True
            raise ModelDegraded("clm", "budget")
        self.used += 1


@dataclass
class PipelineResult:
    evidence: dict[str, RowEvidence] = field(default_factory=dict)
    degraded: list[dict] = field(default_factory=list)
    clm_calls: int = 0
    embeddings: dict[str, list[float]] = field(default_factory=dict)


def concept_document(package: GlossaryPackage, concept_id: str) -> str:
    concept = package.concepts[concept_id]
    parts = [concept.pref.get("ru", ""), concept.pref.get("en", "")]
    parts.extend(concept.definition.values())
    return " · ".join(part for part in parts if part)


# id пакета → (слабая ссылка, шаблоны). Пакет глоссария нехешируемый, поэтому не WeakKeyDictionary.
_EXPANSIONS: dict[
    int, tuple[weakref.ReferenceType, tuple[tuple[re.Pattern[str], str], ...]]
] = {}


def _expansion_pairs(
    package: GlossaryPackage,
) -> tuple[tuple[re.Pattern[str], str], ...]:
    """Отдельный шаблон на каждую аббревиатуру. Общий `|` теряет перекрывающиеся совпадения."""

    ident = id(package)
    cached = _EXPANSIONS.get(ident)
    if cached is not None and cached[0]() is package:
        return cached[1]
    pairs = tuple(
        (re.compile(rf"(?<!\w){re.escape(short)}(?!\w)", re.IGNORECASE), full)
        for concept in package.concepts.values()
        for short, full in concept.expand.items()
    )

    def _drop(ref, ident=ident):
        current = _EXPANSIONS.get(ident)
        if current is not None and current[0] is ref:
            _EXPANSIONS.pop(ident, None)

    try:
        _EXPANSIONS[ident] = (weakref.ref(package, _drop), pairs)
    except TypeError:
        return pairs
    return pairs


def expand(text: str, package: GlossaryPackage) -> str:
    """Стадия 1: аббревиатуры понятий раскрываются рядом с исходным текстом."""

    extra = [
        full for pattern, full in _expansion_pairs(package) if pattern.search(text)
    ]
    if not extra:
        return text
    return f"{text} ({'; '.join(sorted(set(extra)))})"


def row_text(row: dict) -> str:
    sheet = str(row.get("sheet") or "")
    path = str(row.get("label_path_text") or row.get("label") or "")
    unit = str(row.get("unit") or "")
    text = f"{sheet} › {path}" if sheet else path
    return f"{text} ({unit})" if unit else text


def _cosines(rows: np.ndarray, concepts: np.ndarray) -> np.ndarray:
    def norm(matrix: np.ndarray) -> np.ndarray:
        lengths = np.linalg.norm(matrix, axis=1, keepdims=True)
        return matrix / np.where(lengths == 0, 1.0, lengths)

    return norm(rows) @ norm(concepts).T


class MappingPipeline:
    def __init__(self, models: Models, examples=None, *, settings) -> None:
        self.models = models
        self.examples = examples
        self.settings = settings
        self._concept_vectors: dict[tuple[str, str], tuple[list[str], np.ndarray]] = {}

    @property
    def enabled(self) -> bool:
        return self.models.embed is not None or self.models.rerank is not None

    async def score(
        self,
        job_id: str,
        run_id: str,
        rows: list[dict],
        package: GlossaryPackage,
        *,
        glossary_version: str,
        deadline: Deadline,
        skip: frozenset[str] = frozenset(),
        calibrator: Calibrator | None = None,
        clm: bool = True,
    ) -> PipelineResult:
        result = PipelineResult()
        shot_hits: dict[str, list] = {}
        if not self.enabled:
            return result

        # shortcut: 100 строк за заход, уменьшить если один заход на CI снова длиннее 0,1 с
        targets = await _score_targets(rows, package, skip)
        if not targets:
            return result
        texts = await _score_texts(targets, package)
        concept_ids = sorted(package.concepts)
        recall: list[list[Candidate]] = [[] for _ in targets]
        nearest_concept: list[float | None] = [None for _ in targets]
        nearest_example: list[float | None] = [None for _ in targets]
        if self.models.embed is not None:
            recall, nearest_concept, nearest_example = await self._score_embed(
                result,
                targets,
                texts,
                package,
                glossary_version,
                concept_ids,
                deadline,
                job_id,
                shot_hits,
                recall,
                nearest_concept,
                nearest_example,
            )
        # Только потеря общей матрицы затрагивает все строки. Дальше ошибки адресные.
        degraded = [tuple(result.degraded)] * len(targets)
        reranked = await self._rerank(texts, recall, package, deadline, degraded)
        evidence = {}
        for index, row in enumerate(targets):
            if index % 1000 == 0:
                await _breathe()
            evidence[row["binding_key"]] = RowEvidence(
                candidates=tuple(reranked[index]),
                nearest_concept_cos=nearest_concept[index],
                nearest_example_cos=nearest_example[index],
                degraded=degraded[index],
            )
        if clm:
            await self._adjudicate(
                job_id,
                run_id,
                targets,
                texts,
                evidence,
                package,
                deadline,
                result,
                calibrator,
                shot_hits,
            )
        # Собираем сводку в порядке строк, независимо от времени ответа клиентов.
        for found in evidence.values():
            for error in found.degraded:
                if error not in result.degraded:
                    result.degraded.append(error)
        result.evidence = evidence
        return result

    async def _score_embed(
        self,
        result,
        targets,
        texts,
        package,
        glossary_version,
        concept_ids,
        deadline,
        job_id,
        shot_hits,
        recall,
        nearest_concept,
        nearest_example,
    ):
        try:
            vectors = await self._embed(texts, deadline)
            names, matrix = await self._concepts(
                package, glossary_version, concept_ids, deadline
            )
            cos = _cosines(np.asarray(vectors, dtype=float), matrix)
            top_k = min(self.settings.recall_top_k, len(names))
            for index, row in enumerate(targets):
                result.embeddings[row["binding_key"]] = vectors[index]
                order = np.argsort(-cos[index])[:top_k]
                nearest_concept[index] = (
                    float(cos[index][order[0]]) if len(order) else None
                )
                recall[index] = [
                    Candidate(names[j], recall_cos=float(cos[index][j])) for j in order
                ]
            await self._knn(
                targets, vectors, recall, nearest_example, job_id, shot_hits
            )
        except ModelDegraded as exc:
            LOG.warning(
                "model_degraded",
                extra={
                    "stage": exc.stage,
                    "reason": exc.reason,
                    "affected": len(targets),
                    "job_id": job_id,
                },
            )
            result.degraded.append(exc.as_dict())
        except ValueError:
            # Векторы разной длины или не той размерности, что у понятий: ответ не по схеме.
            result.degraded.append({"stage": "embed", "reason": "schema"})
            result.embeddings.clear()
            recall = [[] for _ in targets]
            nearest_concept = [None for _ in targets]
            nearest_example = [None for _ in targets]
        return recall, nearest_concept, nearest_example

    async def _embed(self, texts: list[str], deadline: Deadline) -> list[list[float]]:
        embed = self.models.embed
        if embed is None:
            raise ModelDegraded("embed", "unavailable")
        out: list[list[float]] = []
        for start in range(0, len(texts), EMBED_BATCH):
            out.extend(
                await embed.embed(texts[start : start + EMBED_BATCH], deadline=deadline)
            )
        return out

    async def _concepts(
        self, package, version: str, names: list[str], deadline: Deadline
    ):
        embed = self.models.embed
        if embed is None:
            raise ModelDegraded("embed", "unavailable")
        key = (version, embed.model)
        cached = self._concept_vectors.get(key)
        if cached and cached[0] == names:
            return cached
        docs = [concept_document(package, name) for name in names]
        matrix = np.asarray(await self._embed(docs, deadline), dtype=float)
        self._concept_vectors = {key: (names, matrix)}
        return names, matrix

    async def _knn(
        self, targets, vectors, recall, nearest_example, job_id: str, shot_hits: dict
    ) -> None:
        if self.examples is None:
            return
        hits = await self.examples.search(vectors, self.settings.knn_k)
        shot_hits.clear()
        for index, row in enumerate(targets):
            found = [
                (cos, item)
                for cos, item in hits[index]
                if not (
                    item["job_id"] == job_id
                    and item["binding_key"] == row["binding_key"]
                )
            ]
            shot_hits[row["binding_key"]] = found
            if not found:
                continue
            nearest_example[index] = max(cos for cos, _item in found)
            best: dict[str, float] = {}
            for cos, item in found:
                best[item["concept"]] = max(best.get(item["concept"], -1.0), cos)
            known = {candidate.concept for candidate in recall[index]}
            updated = []
            for candidate in recall[index]:
                if candidate.concept in best:
                    candidate = replace(
                        candidate, knn_cos=best[candidate.concept]
                    ).with_reason("cross_book_example")
                updated.append(candidate)
            for concept, cos in sorted(best.items(), key=lambda pair: -pair[1]):
                if concept not in known:
                    updated.append(
                        Candidate(concept, knn_cos=cos, reasons=("cross_book_example",))
                    )
            recall[index] = updated

    async def _rerank(
        self,
        texts,
        recall,
        package,
        deadline: Deadline,
        degraded: list[tuple[dict, ...]],
    ) -> list[list[Candidate]]:
        top_n = self.settings.rerank_top_k
        if self.models.rerank is None:
            return [
                sorted(items, key=lambda c: -(c.recall_cos or 0.0))[: max(top_n, 1) * 2]
                for items in recall
            ]
        # Полный каталог — только вход rerank. Без его ответа он не даёт кандидатов.
        catalog = (
            [Candidate(name) for name in sorted(package.concepts)]
            if not all(recall)
            else []
        )
        # Один и тот же список кандидатов — те же документы. Без кэша книга считает их на каждую строку.
        ready: dict[int, tuple[list[Candidate], list[str]]] = {}

        async def one(index: int) -> list[Candidate]:
            pool = recall[index] or catalog
            found = ready.get(id(pool))
            if found is None:
                items = [item for item in pool if item.concept in package.concepts]
                docs = [concept_document(package, item.concept) for item in items]
                ready[id(pool)] = (items, docs)
            else:
                items, docs = found
            if not items:
                return []
            try:
                rerank = self.models.rerank
                if rerank is None:
                    return []
                ranked = await rerank.rerank(
                    texts[index], docs, deadline=deadline, top_n=top_n
                )
            except ModelDegraded as exc:
                LOG.warning(
                    "model_degraded",
                    extra={
                        "stage": exc.stage,
                        "reason": exc.reason,
                        "affected": 1,
                    },
                )
                degraded[index] += (exc.as_dict(),)
                if not recall[index]:
                    return []
                out = sorted(items, key=lambda c: -(c.recall_cos or 0.0))[: top_n * 2]
            else:
                out = []
                scores = [score for _idx, score in ranked]
                for rank, (doc_index, score) in enumerate(ranked, start=1):
                    gap = (
                        score - scores[1]
                        if rank == 1 and len(scores) > 1
                        else score - scores[0]
                    )
                    out.append(
                        replace(items[doc_index], rerank_rank=rank, rerank_gap=gap)
                    )
            # Кандидат из примеров других книг остаётся признаком, даже если не попал в top-n rerank.
            kept = {item.concept for item in out}
            out.extend(
                item
                for item in items
                if item.knn_cos is not None and item.concept not in kept
            )
            return out

        ranked: list[list[Candidate]] = []
        # shortcut: 200 строк за gather, уменьшить если один заход на CI длиннее 0,1 с
        for start in range(0, len(texts), 200):
            await _breathe()
            ranked.extend(
                await asyncio.gather(
                    *(
                        one(index)
                        for index in range(start, min(start + 200, len(texts)))
                    )
                )
            )
        return ranked

    async def _adjudicate(
        self,
        job_id,
        run_id,
        targets,
        texts,
        evidence,
        package,
        deadline,
        result,
        calibrator,
        shot_hits,
    ) -> None:
        """Стадия 8: только неоднозначные строки, потолок CLM_MAX_CALLS_PER_BOOK на этот прогон."""

        if self.models.clm is None or self.settings.clm_max_calls_per_book <= 0:
            return
        temperature = calibrator.temperature if calibrator else 1.0

        def prob(candidate: Candidate) -> float:
            return (
                calibrator.probability(candidate)
                if calibrator
                else heuristic_probability(candidate)
            )

        quota = _BookBudget(self.settings.clm_max_calls_per_book)
        rows = enumerate(targets)

        async def drain() -> None:
            for index, row in rows:
                key = row["binding_key"]
                found = evidence[key]
                ranked = sorted(found.candidates, key=lambda c: -prob(c))
                if len(ranked) < 2 or prob(ranked[0]) - prob(ranked[1]) >= CLM_GAP:
                    continue
                try:
                    if deadline.budget(CLM_RESERVE_SEC) is None:
                        raise ModelDegraded("clm", "deadline")
                    report = getattr(self.models.clm, "breaker_state", None)
                    if report is not None and await report() == "open":
                        raise ModelDegraded("clm", "circuit_open")
                    if quota.exhausted:
                        raise ModelDegraded("clm", "budget")
                    await one(index, key, found, ranked[:CLM_MAX_CRITERIA])
                except ModelDegraded as exc:
                    LOG.warning(
                        "model_degraded",
                        extra={
                            "stage": exc.stage,
                            "reason": exc.reason,
                            "affected": 1,
                        },
                    )
                    evidence[key] = replace(
                        found, degraded=(*found.degraded, exc.as_dict())
                    )
                    if index % 100 == 99:
                        await _breathe()

        async def one(index, key, found, ranked) -> None:
            prompt = prompt_load("mapping_pipeline")
            criteria = {
                item.concept: concept_document(package, item.concept) for item in ranked
            }
            criteria["none"] = prompt["none"]
            question = {
                "concept": {
                    "type": "choice",
                    "instructions": prompt["instructions"],
                    "criteria": criteria,
                }
            }
            state = few_shot_state(
                texts[index], shot_hits.get(key) or [], self.settings.knn_k
            )
            clm = self.models.clm
            if clm is None:
                return
            answers = await clm.choose_for_mapping(
                state, question, deadline=deadline, reserve=quota.reserve
            )
            answer = answers["concept"]
            result.clm_calls += 1
            probabilities = apply_temperature(answer["probabilities"], temperature)
            candidates = tuple(
                replace(
                    item, clm_prob=probabilities.get(item.concept, 0.0)
                ).with_reason("clm")
                if item.concept in criteria
                else item
                for item in found.candidates
            )
            evidence[key] = replace(
                found,
                candidates=candidates,
                clm_choice=answer["choice"],
                clm_none_prob=probabilities.get("none"),
            )

        # Общий итератор, без ожидания последней строки в пачке и без задачи на каждую строку.
        async with asyncio.TaskGroup() as group:
            for _ in range(min(len(targets), self.settings.clm_max_concurrency)):
                group.create_task(drain())


def few_shot_state(text: str, hits: list, k: int = 5) -> str:
    """До 5 ближайших подтверждённых примеров в state CLM. Без path_text state не меняется."""

    lines = []
    for item in hits or []:
        payload = item[1] if isinstance(item, tuple) else item
        if not isinstance(payload, dict):
            continue
        path, concept = payload.get("path_text"), payload.get("concept")
        if not path or not concept:
            continue
        lines.append(f"{path} → {concept}")
        if len(lines) >= k:
            break
    if not lines:
        return text
    heading = prompt_load("mapping_pipeline")["examples_heading"]
    return f"{text}\n{heading}\n" + "\n".join(lines)


breathe = _breathe
