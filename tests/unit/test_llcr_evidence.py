"""Внутренняя улика LLCR. Публичный статус остаётся заглушкой."""

from datetime import date
from decimal import Decimal

from finance_analysis.domain.calculation_evidence import CalculationEvidence
from finance_analysis.domain.cover_metrics import loan_life_ratio
from finance_analysis.domain.model_type import MetricExpression
from finance_analysis.domain.semantic_input import resolve_metric_plan

_LOAN = {
    "llcr": MetricExpression(
        numerator_plus=("cfads",),
        denominator_plus=("debt_outstanding",),
        rate="discount_rate",
    ),
}


def test_llcr_outcome_carries_calculation_evidence():
    """Книга лежит на исходе диспетчера и называет границу debt_service.

    Повтор тех же входов даёт то же число и тот же evidence_id.
    Идентичность прогона — та, что уже считает исполнитель.
    """

    periods, facts, bindings = _book()
    plan = resolve_metric_plan("llcr", bindings, _LOAN)
    assert plan is not None and plan.status == "resolved"
    common = _common(periods, facts, bindings)
    direct = loan_life_ratio("llcr", plan=plan, **common)
    first = _execute(common, plan)
    second = _execute(common, plan)

    assert first.result["rows"] == direct["rows"] == second.result["rows"]
    assert isinstance(first.evidence, CalculationEvidence)
    assert first.evidence.metric == "llcr"
    assert first.evidence.evidence_status == "evidence_available"
    assert first.evidence.plan_content_sha256 == plan.content_sha256
    assert first.execution_identity
    assert first.execution_identity == second.execution_identity
    assert first.evidence.evidence_id == second.evidence.evidence_id
    assert "debt_service" in first.evidence.actual_inputs
    assert first.trace is not None
    assert "debt_service" in first.trace.actual_inputs
    _horizon_is_on(first.evidence)
    _horizon_is_on(first.trace)


def test_llcr_evidence_is_kept_when_the_analysis_is_unpacked():
    """Разбор анализа не выбрасывает улику и не подменяет заглушку публикации."""

    import asyncio

    from finance_analysis.application.analyses import Analyses, Target, evidence_matrix
    from finance_analysis.application.catalog import load_catalog
    from finance_analysis.application.model_types import load_model_types
    from finance_analysis.domain.book import Head
    from finance_analysis.domain.errors import NotFound
    from finance_analysis.domain.model_type import Effective

    periods, facts, bindings = _book()

    class _Guard:
        async def read_all(self, _job_id):
            return []

    class _Glossary:
        async def profile_body(self, _profile_id):
            return {}

    class _Service:
        async def dataset_rows(self, _job_id, _head, dataset):
            if dataset == "bindings":
                return bindings
            if dataset == "fact_observation":
                return facts
            if dataset == "dim_period":
                return periods
            if dataset in {"dim_row", "period_semantics", "graph_links"}:
                return []
            raise NotFound(dataset)

        async def resolve_model_type(self, _job_id, _head):
            return Effective(
                ("project_finance",),
                "project_finance",
                "confirmed",
                None,
                1,
                None,
                1.0,
                {"project_finance": 1.0},
                (),
            )

    service = _Service()
    service.model_types = load_model_types()
    service.catalog = load_catalog()
    service.financial_catalog = None
    service.guard = _Guard()
    service.glossary = _Glossary()
    head = Head(build_key="build", state_seq=1, derive_key="derive", versions={})
    got = asyncio.run(
        Analyses(service, service).compute_metrics(
            "job",
            Target(head=head, build="build", manifest={}, fresh=True),
            ["llcr"],
        )
    )

    plan = got["plans"]["llcr"]
    direct = _execute(_common(periods, facts, bindings), plan)
    entry = next(item for item in got["branch_traces"] if item["metric"] == "llcr")
    carried = entry.get("evidence")
    assert isinstance(carried, CalculationEvidence)
    assert carried.evidence_id == direct.evidence.evidence_id
    assert carried.plan_content_sha256 == plan.content_sha256
    assert "debt_service" in carried.actual_inputs
    _horizon_is_on(carried)
    published = [item for item in got["evidences"] if getattr(item, "metric", None) == "llcr"]
    assert published
    assert {item.evidence_status for item in published} == {"evidence_not_supported"}
    assert ("llcr", "llcr@1", "evidence_not_supported") in evidence_matrix()
    assert ("llcr", "llcr@1", "evidence_available") not in evidence_matrix()


def test_scaled_sources_change_the_evidence_when_the_ratio_stays():
    """Те же частное и ячейки при других CFADS и остатке — другая улика.

    Числитель, знаменатель и шаги NPV входят в книгу. Иначе evidence_id
    не видит исходные числа.
    """

    periods, facts, bindings = _book()
    plan = resolve_metric_plan("llcr", bindings, _LOAN)
    assert plan is not None and plan.status == "resolved"
    base = _execute(_common(periods, facts, bindings), plan)
    scaled = _execute(_common(periods, _scaled(facts, ("cfads", "balance"), Decimal(2)), bindings), plan)
    base_row = next(row for row in base.result["rows"] if row["status"] == "computed")
    scaled_row = next(row for row in scaled.result["rows"] if row["status"] == "computed")

    assert base.evidence.evidence_status == "evidence_available"
    assert scaled_row["value"] == base_row["value"]
    assert base.evidence.evidence_id != scaled.evidence.evidence_id
    counted = next(item for item in base.evidence.period_results if item.status == "computed")
    assert counted.numerator is not None and counted.denominator is not None and counted.steps
    step = counted.steps[0]
    assert step.parameters["window_periods"]
    assert step.parameters["rates"]
    assert step.parameters["time_fractions"]
    assert step.parameters["discount_result"] == counted.numerator
    assert _values(base.evidence, "cfads")
    assert _values(scaled.evidence, "cfads") == {item * 2 for item in _values(base.evidence, "cfads")}
    assert _values(scaled.evidence, "debt_outstanding") == {
        item * 2 for item in _values(base.evidence, "debt_outstanding")
    }


def test_horizon_debt_service_stays_in_the_evidence():
    """Ноль 2027 задаёт горизонт и остаётся зависимостью, хотя окно кончается в 2026."""

    periods, facts, bindings = _book()
    for fact in facts:
        if fact["row_key"] == "debt" and fact["period_id"] == "2027":
            fact["cell_id"] = "debt-2027"
    plan = resolve_metric_plan("llcr", bindings, _LOAN)
    evidence = _execute(_common(periods, facts, bindings), plan).evidence
    window = next(item for item in evidence.period_results if item.period_id == "2025")

    assert window.window_periods == ("2026",)
    assert "2027" not in window.window_periods
    assert any(
        item.cell_id == "debt-2027" and item.concept == "debt_service" and item.operand == "horizon_boundary"
        for item in evidence.fact_uses
    )
    assert "debt-2027" in evidence.actual_fact_uses


def test_llcr_stamp_changes_when_the_discount_changes():
    """Штамп читает путь NPV. Версия исполнителя его не заменяет."""

    import hashlib

    from finance_analysis.domain.calculation_evidence import (
        llcr_calculation_sources,
        llcr_calculation_stamp,
    )

    periods, facts, bindings = _book()
    plan = resolve_metric_plan("llcr", bindings, _LOAN)
    evidence = _execute(_common(periods, facts, bindings), plan).evidence
    sources = dict(llcr_calculation_sources())
    base = llcr_calculation_stamp()

    assert evidence.implementation == "llcr@1"
    assert evidence.calculation_stamp == base
    assert evidence.calculation_stamp != evidence.implementation
    for name in ("_npv", "_fractions", "DAYS_IN_YEAR"):
        changed = [
            (key, source + "\n" if key == name else source) for key, source in llcr_calculation_sources()
        ]
        text = "\n".join(f"{key}\n{source}" for key, source in changed)
        assert hashlib.sha256(text.encode("utf-8")).hexdigest()[:16] != base
        assert name in sources


def test_unresolved_debt_service_does_not_carry_full_evidence():
    periods, facts, bindings = _book()
    missing = resolve_metric_plan(
        "llcr",
        [item for item in bindings if item["effective_concept"] != "debt_service"],
        _LOAN,
    )
    assert missing is not None and missing.status == "missing_input"
    omitted = _execute(_common(periods, facts, bindings), missing)
    assert omitted.evidence is None

    both = [*bindings, _bind("debt_service", "debt-other", "bk-b")]
    ambiguous = resolve_metric_plan("llcr", both, _LOAN)
    assert ambiguous is not None and ambiguous.status == "needs_input"
    unclear = _execute(_common(periods, facts, both), ambiguous)
    assert unclear.evidence is None


def _horizon_is_on(trace) -> None:
    """Последний период обслуживания и окно дисконта, не только CFADS."""

    assert "2026" in trace.actual_periods
    assert ("Debt!r3", "2026") in trace.actual_period_slots
    if not hasattr(trace, "period_results"):
        return
    final = next(item for item in trace.period_results if item.period_id == "2026")
    assert final.reason == "final_debt_service_period"
    window = next(item for item in trace.period_results if item.period_id == "2025")
    assert window.window_periods == ("2026",)


def _execute(common: dict, plan, basis: str = "period_end"):
    from finance_analysis.domain.execution_contract import MetricExecutionContext
    from finance_analysis.domain.metric_dispatch import (
        CalculationRequest,
        LoanLifeExecutor,
    )

    request = CalculationRequest(metric="llcr", basis=basis, common=common)
    return LoanLifeExecutor(request).execute(MetricExecutionContext(plan=plan))


def _common(periods, facts, bindings) -> dict:
    return {
        "facts": facts,
        "bindings": bindings,
        "periods": periods,
        "period_phase": {},
        "explicit_phases": False,
    }


def _bind(concept: str, row_key: str, binding_key: str | None = None) -> dict:
    return {
        "status": "bound",
        "is_primary": True,
        "effective_concept": concept,
        "row_key": row_key,
        "binding_key": binding_key or row_key,
        "source": "inferred",
    }


def _book():
    """Синтетический ряд. Обслуживание кончается в 2026, 2027 уже ноль."""

    periods = [
        {
            "axis_id": "Debt!r3",
            "timeline_id": "Debt!r3",
            "period_id": str(year),
            "period_index": index,
            "period_key_base": str(year),
            "grain": "year",
            "period_start": date(year, 1, 1),
            "period_end": date(year, 12, 31),
        }
        for index, year in enumerate((2025, 2026, 2027))
    ]
    facts = (
        _series("cfads", periods, ["80", "90", "70"])
        + _series("debt", periods, ["-30", "-30", "0"])
        + _series("balance", periods, ["200", "170", "140"])
        + _series("rate", periods, ["0.05", "0.05", "0.05"])
    )
    bindings = [
        _bind("cfads", "cfads"),
        _bind("debt_outstanding", "balance"),
        _bind("discount_rate", "rate"),
        _bind("debt_service", "debt", "bk-debt"),
    ]
    return periods, facts, bindings


def _scaled(facts: list[dict], row_keys: tuple[str, ...], factor: Decimal) -> list[dict]:
    return [
        {**fact, "normalized_value": fact["normalized_value"] * factor} if fact["row_key"] in row_keys else fact
        for fact in facts
    ]


def _values(evidence, concept: str) -> set[Decimal]:
    return {item.effective_value for item in evidence.fact_uses if item.concept == concept}


def _series(row_key: str, periods: list[dict], values: list[str]) -> list[dict]:
    return [
        {
            "row_key": row_key,
            "axis_id": period["axis_id"],
            "period_id": period["period_id"],
            "normalized_value": Decimal(value),
        }
        for period, value in zip(periods, values, strict=True)
    ]
