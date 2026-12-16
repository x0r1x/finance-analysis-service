"""Few-shot добавляет текст пути и остаётся на том вызове, который его нашёл."""

from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.mapping_pipeline import (
    MappingPipeline,
    PipelineResult,
    few_shot_state,
)
from finance_analysis.application.ports import BudgetDecision, Models
from finance_analysis.domain.kernel import Deadline
from finance_analysis.domain.mapping import Candidate, RowEvidence
from finance_analysis.settings import Settings

CATALOG = load_catalog()


def test_few_shot_appends_path_text_only():
    assert few_shot_state("row", [(0.9, {"concept": "cfads"})]) == "row"
    state = few_shot_state("row", [(0.9, {"path_text": "CF › CFADS", "concept": "cfads"})])
    assert state.startswith("row\nПримеры:\n")
    assert "CF › CFADS → cfads" in state


async def test_clm_shots_stay_with_the_call_that_found_them():
    class Clm:
        model = "fake"

        def __init__(self):
            self.states: list[str] = []

        async def choose_for_mapping(self, state, questions, *, deadline, reserve):
            await reserve()
            self.states.append(state)
            return {"concept": {"choice": "cfads", "probabilities": {"cfads": 0.6, "debt_service": 0.3, "none": 0.1}}}

    class Budget:
        def __init__(self, pipeline):
            self.pipeline = pipeline

        async def take(self, key, limit, ttl):
            self.pipeline._shot_hits = {"k": [(0.9, {"path_text": "PATH-B", "concept": "debt_service"})]}
            return BudgetDecision(True)

    clm = Clm()
    pipeline = MappingPipeline(Models(embed=object(), clm=clm), settings=Settings(FAS_REDIS_URL="redis://unused"))
    pipeline.budget = Budget(pipeline)
    evidence = {
        "k": RowEvidence(candidates=(Candidate("cfads", recall_cos=0.9), Candidate("debt_service", recall_cos=0.9)))
    }
    hits = {"k": [(0.9, {"path_text": "PATH-A", "concept": "cfads"})]}
    await pipeline._adjudicate(
        "job",
        "run",
        [{"binding_key": "k"}],
        ["row text"],
        evidence,
        CATALOG,
        Deadline.after_ms(1000),
        PipelineResult(),
        None,
        hits,
    )
    assert clm.states and "PATH-A → cfads" in clm.states[0]
    assert "PATH-B" not in clm.states[0]
