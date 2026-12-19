"""Пороги fas eval mapping живут в отчёте команды, без записи базы."""

from __future__ import annotations

from types import SimpleNamespace

from finance_analysis.application.evaluation import (
    AMBIGUITY_SHARE_MAX,
    FALSE_BINDING_MAX,
    Evaluator,
    quality_of,
)


def _report() -> dict:
    return {
        "summary": {
            "accepted": 7,
            "books": 2,
            "ece": None,
            "false_binding_rate": 0.0,
            "false_binding_rate_metric": 0.0,
            "nil_precision": 0.785714,
            "nil_recall": 1.0,
            "nil_recall_critical": 1.0,
            "top1": {"interest": 0.5},
            "top1_by_book": {
                "one": {"interest": {"correct": 3, "rate": 1.0, "total": 3}},
                "two": {"interest": {"correct": 0, "rate": 0.0, "total": 3}},
            },
        },
        "targets": {
            "passed": False,
            "checks": {
                "top1_ge_0_9": False,
                "ece_lt_0_05": False,
                "false_le_0_02": True,
                "nil_recall_critical_ge_0_9": True,
            },
        },
    }


def test_quality_names_the_failed_gates_and_does_not_claim_a_gain():
    books = [
        {"id": "one", "counts": {"ambiguous": 1, "bound": 90, "unknown": 9}},
        {"id": "two", "counts": {"ambiguous": 20, "bound": 10, "unknown": 70}},
    ]
    quality = quality_of(_report(), books)
    assert FALSE_BINDING_MAX == 0.02
    assert AMBIGUITY_SHARE_MAX == 0.05
    assert quality["targets_passed"] is False
    assert quality["quality_improved"] is False
    assert quality["accepted"] == 7
    assert quality["nil_precision"] == 0.785714
    names = {item["check"] for item in quality["failed"]}
    assert "top1_ge_0_9" in names
    assert "ece_lt_0_05" in names
    assert "ambiguity_share" in names
    top1 = next(item for item in quality["failed"] if item["check"] == "top1_ge_0_9")
    assert "two interest 0/3" in top1["reason"]
    assert quality["thresholds"]["false_binding_rate_metric_max"] == 0.02
    two = next(item for item in quality["ambiguity"] if item["id"] == "two")
    assert two["within_threshold"] is False


async def test_fas_eval_mapping_report_names_ambiguity_share(monkeypatch):
    from finance_analysis import cli

    bindings = [{"binding_key": f"a{i}", "status": "ambiguous"} for i in range(6)]
    bindings += [{"binding_key": f"b{i}", "status": "bound"} for i in range(4)]
    evaluator = Evaluator(service=None)
    evaluator.eval_set = lambda: [{"id": "two", "job_id": "job-two"}]

    async def book(_job_id, _package, *, calibrator=None, document=None):
        return bindings, []

    evaluator.book = book

    class Glossary:
        async def ensure(self):
            return {"active": "g"}

        async def document(self, _version):
            return {}

    captured: dict = {}

    async def fake_with_service(run):
        service = SimpleNamespace(
            glossary=Glossary(),
            calibrators=SimpleNamespace(version="none", active=_active),
            evaluator=evaluator,
        )
        captured["report"] = await run(service)
        return captured["report"]

    async def _active():
        return None

    monkeypatch.setattr(cli, "_with_service", fake_with_service)
    monkeypatch.setattr(cli, "_print", lambda _payload: None)
    seen: list[object] = []

    def package_of(document):
        seen.append(document)

    monkeypatch.setattr(
        "finance_analysis.domain.periods.glossary_release.package_of", package_of
    )
    await cli._eval(None)
    assert seen
    report = captured["report"]
    assert "scores" not in report
    assert "book_counts" not in report
    names = {item["check"] for item in report["quality"]["failed"]}
    assert "ambiguity_share" in names
    share = report["quality"]["ambiguity"][0]
    assert share["id"] == "two"
    assert share["ambiguous_share"] == 0.6
    assert share["within_threshold"] is False
