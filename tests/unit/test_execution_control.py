"""Вспомогательный вход LLCR и PLCR. Он не слагаемое формулы."""

from datetime import date
from decimal import Decimal

from finance_analysis.domain.calculation import (
    resolve_metric_plan,
    trace_metric,
)
from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    loan_life_ratio,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import quantize_ratio
from finance_analysis.domain.model_types import MetricExpression

_LOAN = {
    "llcr": MetricExpression(
        numerator_plus=("cfads",),
        denominator_plus=("debt_outstanding",),
        rate="discount_rate",
    ),
    "plcr": MetricExpression(
        numerator_plus=("cfads",),
        denominator_plus=("debt_outstanding",),
        rate="discount_rate",
    ),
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


def _loan_bindings(debt_row: str = "debt") -> list[dict]:
    return [
        _bind("cfads", "cfads"),
        _bind("debt_outstanding", "balance"),
        _bind("discount_rate", "rate"),
        _bind("debt_service", debt_row),
    ]


def _roles(plan) -> set[tuple[str, str]]:
    return {
        (item.concept, item.role) for item in getattr(plan, "execution_control", ())
    }


def test_llcr_and_plcr_record_debt_service_as_execution_control():
    bindings = _loan_bindings()
    llcr = resolve_metric_plan("llcr", bindings, _LOAN)
    plcr = resolve_metric_plan("plcr", bindings, _LOAN)
    assert llcr is not None and plcr is not None

    assert _roles(llcr) == {
        ("debt_service", "coverage_test_eligibility"),
        ("debt_service", "horizon_boundary"),
    }
    assert _roles(plcr) == {("debt_service", "coverage_test_eligibility")}
    assert {item.row_key for item in llcr.execution_control} == {"debt"}
    assert {item.row_key for item in plcr.execution_control} == {"debt"}
    assert "debt_service" not in {item.concept for item in (*llcr.inputs, *plcr.inputs)}

    traced = trace_metric(
        "llcr",
        inputs=None,
        bindings=bindings,
        expressions=_LOAN,
        plan=llcr,
    )
    published = traced.as_dict()
    assert "execution_control" not in published
    assert "debt_service" not in {step["concept"] for step in published["steps"]}


def test_debt_service_row_change_is_visible_on_the_plan():
    first = resolve_metric_plan("llcr", _loan_bindings("debt-a"), _LOAN)
    second = resolve_metric_plan("llcr", _loan_bindings("debt-b"), _LOAN)
    assert first is not None and second is not None
    assert {item.row_key for item in first.execution_control} == {"debt-a"}
    assert {item.row_key for item in second.execution_control} == {"debt-b"}
    assert first.content_sha256 != second.content_sha256


def test_basis_changes_run_identity_not_the_plan_hash():
    """Идентичность — план и параметры этого прогона, не отдельный черновик и не номер попытки."""

    periods, facts, bindings = _horizon_book()
    plan = resolve_metric_plan("llcr", bindings, _LOAN)
    again = resolve_metric_plan("llcr", bindings, _LOAN)
    assert plan is not None and again is not None
    assert plan.content_sha256 == again.content_sha256
    common = {
        "facts": facts,
        "bindings": bindings,
        "periods": periods,
        "period_phase": {},
        "explicit_phases": False,
    }
    end = _execute("llcr", "period_end", common, plan)
    start = _execute("llcr", "period_start", common, plan)
    repeat = _execute("llcr", "period_end", common, plan)
    assert end.result["rows"][0]["basis"] == "period_end"
    assert start.result["rows"][0]["basis"] == "period_start"
    assert end.execution_identity
    assert start.execution_identity
    assert end.execution_identity != start.execution_identity
    assert end.execution_identity == repeat.execution_identity
    signed = _execute(
        "llcr", "period_end", {**common, "sign_convention": "outflow_positive"}, plan
    )
    phased = _execute("llcr", "period_end", {**common, "explicit_phases": True}, plan)
    marked = _execute("llcr", "period_end", {**common, "marker_class": "actual"}, plan)
    defined = _execute(
        "llcr", "period_end", common, plan, profile={"llcr_definition": "discounted"}
    )
    unread = _execute(
        "llcr", "period_end", common, plan, profile={"lease_mode": "direct"}
    )
    assert signed.execution_identity != end.execution_identity
    assert phased.execution_identity != end.execution_identity
    assert marked.execution_identity != end.execution_identity
    assert defined.execution_identity != end.execution_identity
    assert unread.execution_identity == end.execution_identity


def test_the_same_plan_repeats_the_same_window():
    """План подтвердил короткую строку. Вторая основная появляется только в расчёте.

    PLCR берёт её для тестовых периодов и держит горизонт CFADS до конца шкалы.
    LLCR обрезает расчёт последним периодом этой строки.
    """

    periods, facts, bindings = _horizon_book()
    llcr_plan = resolve_metric_plan("llcr", bindings, _LOAN)
    plcr_plan = resolve_metric_plan("plcr", bindings, _LOAN)
    assert llcr_plan is not None and plcr_plan is not None
    assert {item.row_key for item in llcr_plan.execution_control} == {"debt-short"}
    assert {item.row_key for item in plcr_plan.execution_control} == {"debt-short"}
    assert _roles(plcr_plan) == {("debt_service", "coverage_test_eligibility")}
    extra = [*bindings, _bind("debt_service", "debt-long", "bk-b")]
    shared = {
        "facts": facts,
        "bindings": extra,
        "periods": periods,
        "period_phase": {},
        "explicit_phases": False,
    }
    first = loan_life_ratio("llcr", plan=llcr_plan, **shared)
    second = loan_life_ratio("llcr", plan=llcr_plan, **shared)
    assert first["status"] == "succeeded"
    assert second["status"] == "succeeded"
    assert _window(first, "2025") == _window(second, "2025") == ["2026"]
    row = next(item for item in first["rows"] if item["period_id"] == "2025")
    assert "debt_service" not in row["inputs"]
    assert row["value"] == quantize_ratio(
        Decimal(row["inputs"]["npv_cfads"]) / Decimal(row["inputs"]["debt_outstanding"])
    )
    plcr = loan_life_ratio("plcr", plan=plcr_plan, **shared)
    assert plcr["status"] == "succeeded"
    assert _window(plcr, "2025") == ["2026", "2027"]
    assert "2027" not in {item["period_id"] for item in plcr["rows"]}
    assert "2027" not in {item["period_id"] for item in first["rows"]}


def test_ambiguous_debt_service_does_not_become_a_ratio():
    periods, facts, bindings = _horizon_book()
    both = [*bindings, _bind("debt_service", "debt-long", "bk-b")]
    plan = resolve_metric_plan("llcr", both, _LOAN)
    assert plan is not None
    assert _roles(plan) == {
        ("debt_service", "coverage_test_eligibility"),
        ("debt_service", "horizon_boundary"),
    }
    assert {item.row_key for item in plan.execution_control} == {None}
    assert plan.status == "needs_input"
    assert plan.status != "resolved"
    assert _debt_candidates(plan) == {("bk-a", "debt-short"), ("bk-b", "debt-long")}
    other = resolve_metric_plan(
        "llcr",
        [*bindings, _bind("debt_service", "debt-other", "bk-c")],
        _LOAN,
    )
    assert other is not None
    assert other.status == "needs_input"
    assert _debt_candidates(other) == {("bk-a", "debt-short"), ("bk-c", "debt-other")}
    assert plan.content_sha256 != other.content_sha256
    result = loan_life_ratio(
        "llcr",
        facts=facts,
        bindings=both,
        periods=periods,
        period_phase={},
        explicit_phases=False,
        plan=plan,
    )
    assert result["rows"] == []
    assert result["status"] == "needs_input"


def test_ambiguous_control_wins_over_a_missing_formula_input():
    """Неясный debt_service важнее отсутствующего cfads: статус needs_input."""

    bindings = [
        _bind("debt_outstanding", "balance"),
        _bind("discount_rate", "rate"),
        _bind("debt_service", "debt-short", "bk-a"),
        _bind("debt_service", "debt-long", "bk-b"),
    ]
    plan = resolve_metric_plan("llcr", bindings, _LOAN)
    assert plan is not None
    assert plan.status == "needs_input"


def test_explicit_variant_leaves_llcr_definition_unread():
    """Явный variant читается раньше профиля, поэтому llcr_definition идентичность не меняет."""

    from finance_analysis.domain.calculation import branch_for

    periods, facts, bindings = _horizon_book()
    plan = resolve_metric_plan("llcr", bindings, _LOAN)
    common = {
        "facts": facts,
        "bindings": bindings,
        "periods": periods,
        "period_phase": {},
        "explicit_phases": False,
    }
    domrf = {"llcr_definition": {"variant": "domrf"}}
    nominal = {"llcr_definition": {"variant": "cbr590"}}
    first = _execute(
        "llcr", "period_end", common, plan, profile=domrf, variant="cbr590"
    )
    second = _execute(
        "llcr", "period_end", common, plan, profile=nominal, variant="cbr590"
    )
    assert first.execution_identity == second.execution_identity
    for profile in (domrf, nominal):
        branch = branch_for("llcr", variant="cbr590", profile=profile)
        assert branch is not None
        assert branch.branch_id == "llcr.cbr590"


def test_stale_debt_service_keeps_stale_binding():
    stale = {**_bind("debt_service", "debt"), "stale": True}
    bindings = [
        _bind("cfads", "cfads"),
        _bind("debt_outstanding", "balance"),
        _bind("discount_rate", "rate"),
        stale,
    ]
    plan = resolve_metric_plan("llcr", bindings, _LOAN)
    assert plan is not None
    assert plan.status == "missing_input"
    assert {
        item.reason for item in plan.needs_input if item.subject == "debt_service"
    } == {"stale_binding"}
    absent = resolve_metric_plan(
        "llcr",
        [
            _bind("cfads", "cfads"),
            _bind("debt_outstanding", "balance"),
            _bind("discount_rate", "rate"),
        ],
        _LOAN,
        absent=frozenset({"debt_service"}),
    )
    assert absent is not None
    assert {
        item.reason for item in absent.needs_input if item.subject == "debt_service"
    } == {"absent_in_book"}


def test_extra_semantic_formula_does_not_require_debt_service():
    from dataclasses import replace

    stock = _LOAN["llcr"]
    for expr in (replace(stock, aggregate="sum"), replace(stock, base="ebitda")):
        plan = resolve_metric_plan("llcr", _loan_bindings(), {"llcr": expr})
        assert plan is not None
        assert plan.execution_control == ()
        assert not any(item.subject == "debt_service" for item in plan.needs_input)


def test_missing_debt_service_is_not_a_resolved_plan():
    bindings = [
        _bind("cfads", "cfads"),
        _bind("debt_outstanding", "balance"),
        _bind("discount_rate", "rate"),
    ]
    for metric in ("llcr", "plcr"):
        plan = resolve_metric_plan(metric, bindings, _LOAN)
        assert plan is not None
        assert plan.status == "missing_input"
        assert plan.status != "resolved"
        assert any(
            item.subject == "debt_service" and item.reason == "concept_unknown"
            for item in plan.needs_input
        )


def _execute(
    metric: str,
    basis: str,
    common: dict,
    plan,
    profile: dict | None = None,
    variant: str | None = None,
):
    from finance_analysis.domain.calculation import (
        CalculationRequest,
        MetricExecutionContext,
    )
    from finance_analysis.domain.calculation.plan.metric_dispatch import (
        LoanLifeExecutor,
    )

    request = CalculationRequest(
        metric=metric, basis=basis, common=common, profile=profile, variant=variant
    )
    return LoanLifeExecutor(request).execute(MetricExecutionContext(plan=plan))


def _debt_candidates(plan) -> set[tuple[str | None, str | None]]:
    return {
        (item.binding_key, item.row_key)
        for item in plan.diagnostic
        if item.concept == "debt_service"
    }


def _horizon_book():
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
        _series("cfads", periods, ["100", "100", "100"])
        + _series("debt-short", periods, ["-50", "-50", "0"])
        + _series("debt-long", periods, ["-50", "-50", "-50"])
        + _series("balance", periods, ["140", "140", "140"])
        + _series("rate", periods, ["0", "0", "0"])
    )
    bindings = [
        _bind("cfads", "cfads"),
        _bind("debt_outstanding", "balance"),
        _bind("discount_rate", "rate"),
        _bind("debt_service", "debt-short", "bk-a"),
    ]
    return periods, facts, bindings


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


def _window(result: dict, period_id: str) -> list[str]:
    row = next(item for item in result["rows"] if item["period_id"] == period_id)
    return list(row["window"])
