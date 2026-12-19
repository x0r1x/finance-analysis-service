"""Полный прогон не принимает пустой список метрик и не делит один запрос между книгами."""

import pytest

from finance_analysis.application.analyses import Analyses, Target
from finance_analysis.application.analyses.evidence import full_metrics
from finance_analysis.application.analyses.target import prepare_analysis_body
from finance_analysis.application.compare import Comparisons
from finance_analysis.domain.book import Actor, Head
from finance_analysis.domain.kernel import InvalidArgument


def test_full_rejects_an_empty_metrics_list():
    assert full_metrics({}) == ["dscr"]
    with pytest.raises(InvalidArgument):
        full_metrics({"metrics": []})
    with pytest.raises(InvalidArgument):
        full_metrics({"metrics": None})


def test_prepare_drops_null_fields_and_a_blank_target():
    body = prepare_analysis_body(
        {
            "type": "full",
            "metrics": None,
            "rules": None,
            "render": None,
            "build_key": None,
            "scope": None,
            "target": {"cell_id": None, "row_key": "", "concept": None},
        }
    )
    assert body == {"type": "full"}
    assert full_metrics(body) == ["dscr"]


class _Stop(Exception):
    pass


class _Ensures:
    settings = type("Settings", (), {"load_sync_sec": 1})()

    async def ensure_for_read(
        self,
        job_id,
        actor,
        *,
        wait_sec,
        min_state_seq=None,
        latest_if_builder_unavailable=False,
    ):
        raise _Stop


@pytest.mark.asyncio
async def test_include_and_blank_target_follow_the_handler():
    ensured = _Ensures()
    analyses = Analyses(ensured, ensured)
    blank = {"cell_id": None, "row_key": None, "concept": None}
    with pytest.raises(InvalidArgument):
        await analyses.run("job", {"type": "audit", "include": []}, Actor(), wait_sec=1)
    with pytest.raises(_Stop):
        await analyses.run(
            "job", {"type": "audit", "include": None}, Actor(), wait_sec=1
        )
    with pytest.raises(InvalidArgument):
        await analyses.run(
            "job", {"type": "impact", "target": blank}, Actor(), wait_sec=1
        )
    with pytest.raises(_Stop):
        await analyses.run(
            "job", {"type": "audit", "target": dict(blank)}, Actor(), wait_sec=1
        )
    with pytest.raises(_Stop):
        await analyses.run(
            "job",
            {"type": "full", "metrics": None, "target": dict(blank)},
            Actor(),
            wait_sec=1,
        )


@pytest.mark.asyncio
async def test_two_books_do_not_share_one_query():
    seen: list[tuple] = []

    class Analyses:
        async def compute_metrics(self, job, target, metrics):
            seen.append(("metrics", job))
            return {
                "rows": [],
                "periods": [],
                "facts": [],
                "bindings": [],
                "needs_input": [],
                "warnings": [],
            }

    class Query:
        def __init__(self) -> None:
            self.calls: list = []

        async def sql(self, *args, **kwargs):
            self.calls.append(args)
            raise AssertionError(args)

    class Service:
        def __init__(self) -> None:
            self.query = Query()

        async def dataset_rows(self, job, head, name):
            seen.append(("rows", job, name))
            return []

    analyses = Analyses()
    analyses.books = Service()
    left = Target(Head("b1", 1, "d", {}), "b1", {}, False, "d")
    right = Target(Head("b2", 1, "d", {}), "b2", {}, False, "d")
    result = await Comparisons(analyses)._compare(
        "job-a", left, "job-b", right, ["dscr"], None
    )
    assert seen == [
        ("metrics", "job-a"),
        ("metrics", "job-b"),
        ("rows", "job-a", "dim_row"),
        ("rows", "job-b", "dim_row"),
    ]
    assert result["other_job_id"] == "job-b"
    assert result["metrics"] == []
    assert analyses.books.query.calls == []
