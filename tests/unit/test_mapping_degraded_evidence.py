"""Изолируем отсутствие ранжирования от отказов при реальных кандидатах."""

import asyncio

import pytest

from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.mapping_pipeline import MappingPipeline, row_text
from finance_analysis.application.ports import Models
from finance_analysis.domain.kernel import Deadline, ModelDegraded
from finance_analysis.domain.mapping import Calibrator, assign_rows, decide
from finance_analysis.settings import Settings
from tests.models import FakeClm, FakeEmbed, FakeRerank

CATALOG = load_catalog()
EMBED = {"stage": "embed", "reason": "timeout"}
RERANK = {"stage": "rerank", "reason": "circuit_open"}
TIMEOUT = {"stage": "clm", "reason": "timeout"}
BUDGET = {"stage": "clm", "reason": "budget"}


def row(key, label=None, **extra):
    return dict(
        kind="fact",
        binding_key=key,
        row_key=key,
        label=label or f"Synthetic term {key}",
        sign=None,
        **extra,
    )


class EqualEmbed(FakeEmbed):
    async def embed(self, texts, *, deadline):
        self.calls += 1
        return [[1.0, 0.0] for _ in texts]


class Choices(FakeClm):
    def __init__(self):
        super().__init__()
        self.requests = {}

    async def choose(self, state, questions, *, deadline):
        self.requests[state] = list(questions["concept"]["criteria"])
        await asyncio.sleep(0)
        return await super().choose(state, questions, deadline=deadline)


async def score(rows, models, *, examples=None, settings=None, **kwargs):
    pipeline = MappingPipeline(
        models,
        examples,
        settings=Settings(FAS_REDIS_URL="redis://unused", **(settings or {})),
    )
    return await pipeline.score(
        "synthetic",
        "run",
        rows,
        CATALOG,
        glossary_version="v",
        deadline=Deadline.after_ms(60000),
        **kwargs,
    )


@pytest.mark.parametrize(
    "embed,rerank,errors",
    [(True, False, [EMBED]), (True, True, [EMBED, RERANK]), (False, True, [RERANK])],
)
async def test_no_ranking_means_no_candidates_or_quota(embed, rerank, errors):
    rows = [row("a"), row("b", "Расчётный поток сегмента"), row("c")]
    clm = Choices()
    models = Models(
        embed=FakeEmbed(fail=True) if embed else None,
        rerank=FakeRerank(fail=True) if rerank else None,
        clm=clm,
    )
    result = await score(rows, models)
    assert result.degraded == errors
    assert not clm.requests and result.clm_calls == 0
    for item in rows:
        found = result.evidence[item["binding_key"]]
        assert not found.candidates
        chosen = decide(item, found, CATALOG, None)
        assert chosen.status == "unknown" and chosen.concept is None
        assert chosen.evidence["nil"] == "no_candidates"
        assert chosen.evidence["degraded"] == errors


@pytest.mark.parametrize("count,limit", [(222, 50), (7, 2)])
async def test_budget_only_marks_rows_without_permission(count, limit):
    rows = [row(str(i)) for i in range(count)]
    clm = Choices()
    settings = {"CLM_MAX_CALLS_PER_BOOK": limit, "RECALL_TOP_K": 2}
    result = await score(rows, Models(embed=EqualEmbed(), clm=clm), settings=settings)
    assert clm.calls == len(clm.requests) == result.clm_calls == limit
    assert result.degraded == [BUDGET]
    successful = {
        item["binding_key"] for item in rows if row_text(item) in clm.requests
    }
    assert len(successful) == limit
    assert len(result.evidence) == count
    for key, found in result.evidence.items():
        assert [c.recall_cos for c in found.candidates] == [1.0, 1.0]
        assert (found.clm_choice is not None) == (key in successful)
    assert {
        k for k, e in result.evidence.items() if e.degraded
    } == result.evidence.keys() - successful
    assert all(
        e.degraded == (BUDGET,)
        for k, e in result.evidence.items()
        if k not in successful
    )


# Равные вероятности: даже при двух рангах действует ветка CLM.
TIED = Calibrator("test", "platt", (0.0,) * 8, 0.0)


@pytest.mark.parametrize("embed", [None, FakeEmbed(fail=True)])
async def test_rerank_can_use_entire_catalog_without_vectors(embed):
    class LastFirst(FakeRerank):
        async def rerank(self, query, documents, *, deadline, top_n):
            assert len(documents) == len(CATALOG.concepts)
            return [(len(documents) - 1, 0.0), (0, 0.0)]

    clm = Choices()
    result = await score(
        [row("x")], Models(embed=embed, rerank=LastFirst(), clm=clm), calibrator=TIED
    )
    found = result.evidence["x"]
    assert found.degraded == ((EMBED,) if embed else ())
    expected = [max(CATALOG.concepts), min(CATALOG.concepts)]
    assert [c.concept for c in found.candidates] == expected
    assert [c.rerank_rank for c in found.candidates] == [1, 2]
    assert clm.requests == {"Synthetic term x": [*expected, "none"]}
    assert result.clm_calls == 1


@pytest.mark.parametrize("enabled,limit", [(False, 3), (True, 0)])
async def test_zero_cosine_is_present_even_when_clm_is_disabled(enabled, limit):
    class Orthogonal(FakeEmbed):
        async def embed(self, texts, *, deadline):
            return [
                [1.0, 0.0] if text == "Synthetic term z" else [0.0, 1.0]
                for text in texts
            ]

    clm = Choices()
    result = await score(
        [row("z")],
        Models(embed=Orthogonal(), clm=clm),
        clm=enabled,
        settings={"CLM_MAX_CALLS_PER_BOOK": limit, "RECALL_TOP_K": 2},
    )
    assert [c.recall_cos for c in result.evidence["z"].candidates] == [0.0, 0.0]
    assert not clm.requests and not result.degraded


@pytest.mark.parametrize("reverse", [False, True])
async def test_mixed_failures_follow_actual_calls(reverse):
    class Rank(FakeRerank):
        async def rerank(self, query, documents, *, deadline, top_n):
            if query.endswith("fallback"):
                await asyncio.sleep(0.002)
                raise ModelDegraded("rerank", "circuit_open")
            return [(0, 1.0)] if query.endswith("skip") else [(0, 1.0), (1, 0.9)]

    class Clm(Choices):
        async def choose(self, state, questions, *, deadline):
            if "slow" in state:
                self.requests[state] = list(questions["concept"]["criteria"])
                await asyncio.sleep(0.001 if reverse else 0.003)
                raise ModelDegraded("clm", "timeout")
            return await super().choose(state, questions, deadline=deadline)

    rows = [row(k) for k in ("ok1", "slow1", "skip", "fallback", "ok2", "slow2")]
    if reverse:
        rows.reverse()
    clm = Clm()
    result = await score(
        rows,
        Models(embed=EqualEmbed(), rerank=Rank(), clm=clm),
        calibrator=TIED,
        settings={"CLM_MAX_CALLS_PER_BOOK": 4, "RECALL_TOP_K": 2},
    )
    assert len(clm.requests) == 4
    assert len(result.degraded) == 3 and all(
        e in result.degraded for e in (RERANK, TIMEOUT, BUDGET)
    )
    successes = 0
    for item in rows:
        key = item["binding_key"]
        found = result.evidence[key]
        errors = [RERANK] if key == "fallback" else []
        if key == "skip":
            assert row_text(item) not in clm.requests
        elif row_text(item) not in clm.requests:
            errors.append(BUDGET)
        elif key.startswith("slow"):
            errors.append(TIMEOUT)
        else:
            assert found.clm_choice is not None
            successes += 1
        assert list(found.degraded) == errors
    assert result.clm_calls == successes


async def test_rerank_failures_across_groups_keep_recall_and_knn():
    rows = [row(str(i)) for i in range(203)]
    failed = {row_text(rows[i]) for i in (63, 64, 199, 201)}

    class Rank(FakeRerank):
        async def rerank(self, query, documents, *, deadline, top_n):
            if query in failed:
                raise ModelDegraded("rerank", "circuit_open")
            return [(0, 1.0)]

    class Examples:
        async def search(self, vectors, k):
            return [
                [
                    (
                        0.92,
                        {"job_id": "other", "binding_key": "b", "concept": "principal"},
                    )
                ]
                for _ in vectors
            ]

    result = await score(
        rows,
        Models(embed=EqualEmbed(), rerank=Rank()),
        examples=Examples(),
        settings={"RERANK_TOP_K": 1, "RECALL_TOP_K": 4},
    )
    assert result.degraded == [RERANK]
    assert len(result.embeddings) == len(rows)
    for item in rows:
        found = result.evidence[item["binding_key"]]
        fallback = row_text(item) in failed
        assert found.degraded == ((RERANK,) if fallback else ())
        assert found.candidates[0].recall_cos == 1.0
        assert found.candidates[0].rerank_rank == (None if fallback else 1)
        assert any(
            c.concept == "principal"
            and c.knn_cos == 0.92
            and "cross_book_example" in c.reasons
            for c in found.candidates
        )


@pytest.mark.parametrize("label", ["Погашение основного долга", "Principal repayment"])
@pytest.mark.parametrize("offset", [0, 70])
async def test_lexical_structure_and_human_decisions_survive_relayout(label, offset):
    rows = [
        row("pay", label, unit="money", block_id="loan"),
        row("rate", label, unit="percent", block_id="rates"),
        row("manual", "Расчётный поток сегмента", unit="money"),
        row("ignored", excluded=True),
        row("other", "Дополнительный платёж"),
    ]
    if offset:
        rows.reverse()
    for index, item in enumerate(rows, offset + 2):
        item.update(row=index, row_key=f"Plan|{index}", sheet="Plan")
    events = [
        {
            "seq": 1,
            "type": "concept.set",
            "target": "manual",
            "binding_key": "manual",
            "value": "interest",
        }
    ]
    result = await score(
        rows, Models(embed=FakeEmbed(fail=True)), skip=frozenset({"manual"})
    )
    assert set(result.evidence) == {"rate", "other"}
    assigned = assign_rows(rows, events, CATALOG, evidence=result.evidence)
    assert assigned["pay"].concept == "principal" and assigned["pay"].status == "bound"
    assert assigned["pay"].matched_label == label
    assert (
        assigned["manual"].source == "confirmed"
        and assigned["manual"].concept == "interest"
    )
    assert assigned["rate"].status == assigned["other"].status == "unknown"
    duplicate = row(
        "second", label, unit="money", block_id="other", row=offset + 20, sheet="Plan"
    )
    pair = [duplicate, *rows] if offset else [*rows, duplicate]
    assigned = assign_rows(pair, events, CATALOG, evidence=result.evidence)
    assert all(
        assigned[key].concept == "principal" and not assigned[key].is_primary
        for key in ("pay", "second")
    )
