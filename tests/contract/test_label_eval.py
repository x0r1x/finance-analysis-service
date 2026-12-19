"""Оценка меток на золотой книге и обрезка понятия не дают ложных привязок."""

from __future__ import annotations

import json

import pytest

from finance_analysis.domain.book import Actor
from finance_analysis.domain.periods import package_of
from tests.books import job_id

pytestmark = pytest.mark.asyncio
RVI = job_id("rvi")
PATH = "Senior Debt › Debt Service Coverage Ratio (DSCR) › CFADS during debt term"


async def test_eval_and_pruned_concept_on_golden_book(
    settings, local_service, tmp_path
):
    await local_service.perform_load(RVI, actor=Actor(), fence=1)
    folder = tmp_path / "eval" / "labels"
    folder.mkdir(parents=True)
    (folder / "rvi.json").write_text(
        json.dumps(
            {
                "job_id": RVI,
                "by_path": {
                    f"{PATH} › CFADS": "cfads",
                    f"{PATH} › Total debt service": "debt_service",
                },
                "critical_paths": [f"{PATH} › Total debt service"],
            }
        ),
        encoding="utf-8",
    )
    local_service.settings.fas_eval_dir = str(tmp_path / "eval")
    state = await local_service.glossary.bootstrap()
    document = await local_service.glossary.document(state["active"])
    report = await local_service.evaluator.run(package_of(document))
    summary = report["summary"]
    assert summary["books"] == 1 and summary["false_binding_rate"] == 0.0
    # «CFADS» — сильное совпадение (вся подпись). «Total debt service» — точная alt.
    assert summary["top1"]["cfads"] == 1.0
    assert summary["top1"]["debt_service"] == 1.0
    pruned = await local_service.evaluator.pruned(document, ["cfads"])
    assert pruned["cfads"] == {"rows": 1, "leaked": 0, "nil_recall": 1.0}
