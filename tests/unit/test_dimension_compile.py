"""Обход формулы на существующем DimensionCatalog.combine.

Фикстура обхода — выражения. YAML каталога и книги в него не входят.
Загрузка каталога проверяется отдельно: компилятор оттуда не вызывается.
"""

from __future__ import annotations

import inspect

from finance_analysis.application.financial_catalog import load_financial_catalog
from finance_analysis.domain.dimensions import (
    DimensionCatalog,
    DimensionRefusal,
    compile_dimension,
)
from finance_analysis.domain.financial_catalog import (
    build_financial_catalog,
    result_unit,
)
from finance_analysis.domain.model_type import MetricExpression


def test_money_over_money_uses_dimension_catalog_combine():
    calls: list[tuple[str, str, str]] = []

    class Recording(DimensionCatalog):
        def combine(self, op: str, left: str, right: str):
            calls.append((op, left, right))
            return super().combine(op, left, right)

    catalog = Recording(
        exponents={"money": {"money": 1}, "ratio": {}},
        units={},
    )
    expression = MetricExpression(
        numerator_plus=("cfads",),
        denominator_plus=("debt_service",),
    )
    result = compile_dimension(
        expression,
        {"cfads": "money", "debt_service": "money"},
        catalog,
    )
    assert calls == [("ratio", "money", "money")]
    assert result == DimensionCatalog.combine(catalog, "ratio", "money", "money")
    assert catalog.matches("ratio", result)


def test_unknown_dimension_is_refusal_not_ratio():
    catalog = DimensionCatalog(
        exponents={"money": {"money": 1}, "ratio": {}},
        units={},
    )
    expression = MetricExpression(
        numerator_plus=("cfads",),
        denominator_plus=("debt_service",),
    )
    missing = compile_dimension(expression, {"cfads": "money"}, catalog)
    unknown = compile_dimension(
        expression,
        {"cfads": "money", "debt_service": "widgets"},
        catalog,
    )
    assert isinstance(missing, DimensionRefusal)
    assert isinstance(unknown, DimensionRefusal)


def test_money_over_time_matches_a_name_or_refuses():
    expression = MetricExpression(numerator_plus=("rent",), denominator_plus=("term",))
    concepts = {"rent": "money", "term": "duration"}
    named = DimensionCatalog(
        exponents={
            "money": {"money": 1},
            "duration": {"duration": 1},
            "currency_per_duration": {"money": 1, "duration": -1},
            "ratio": {},
        },
        units={},
    )
    result = compile_dimension(expression, concepts, named)
    assert result == {"money": 1, "duration": -1}
    assert named.matches("currency_per_duration", result)
    assert not named.matches("ratio", result)

    bare = DimensionCatalog(
        exponents={"money": {"money": 1}, "duration": {"duration": 1}, "ratio": {}},
        units={},
    )
    assert isinstance(compile_dimension(expression, concepts, bare), DimensionRefusal)


def test_money_sum_is_not_rewritten_as_ratio():
    catalog, calls = _recording({"money": {"money": 1}, "ratio": {}})
    expression = MetricExpression(numerator_plus=("operating", "investing", "financing"))
    concepts = {name: "money" for name in ("operating", "investing", "financing")}
    result = compile_dimension(expression, concepts, catalog)
    assert calls == [("add", "money", "money"), ("add", "money", "money")]
    assert result == {"money": 1}
    assert not catalog.matches("ratio", result)


def test_several_money_terms_add_then_divide():
    catalog, calls = _recording({"money": {"money": 1}, "ratio": {}})
    expression = MetricExpression(
        numerator_plus=("ebitda",),
        numerator_minus=("cash_taxes", "capex"),
        denominator_plus=("interest", "principal"),
    )
    concepts = {name: "money" for name in ("ebitda", "cash_taxes", "capex", "interest", "principal")}
    result = compile_dimension(expression, concepts, catalog)
    assert calls == [
        ("add", "money", "money"),
        ("add", "money", "money"),
        ("add", "money", "money"),
        ("ratio", "money", "money"),
    ]
    assert result == {}
    assert catalog.matches("ratio", result)


def test_one_of_money_over_money_uses_combine_ratio():
    catalog, calls = _recording({"money": {"money": 1}, "ratio": {}})
    expression = MetricExpression(
        one_of=frozenset({"ebitda", "ebit"}),
        one_of_order=("ebitda", "ebit"),
        denominator_plus=("interest",),
    )
    concepts = {"ebitda": "money", "ebit": "money", "interest": "money"}
    result = compile_dimension(expression, concepts, catalog)
    assert calls == [("ratio", "money", "money"), ("ratio", "money", "money")]
    assert result == {}


def test_one_of_dimensions_must_agree():
    catalog = DimensionCatalog(
        exponents={"money": {"money": 1}, "energy": {"energy": 1}, "ratio": {}},
        units={},
    )
    expression = MetricExpression(
        one_of=frozenset({"ebitda", "generation"}),
        one_of_order=("ebitda", "generation"),
        denominator_plus=("interest",),
    )
    concepts = {"ebitda": "money", "generation": "energy", "interest": "money"}
    assert isinstance(compile_dimension(expression, concepts, catalog), DimensionRefusal)


def test_adding_different_dimensions_is_refusal():
    catalog = DimensionCatalog(
        exponents={"money": {"money": 1}, "energy": {"energy": 1}, "ratio": {}},
        units={},
    )
    expression = MetricExpression(numerator_plus=("revenue", "generation"))
    concepts = {"revenue": "money", "generation": "energy"}
    assert isinstance(compile_dimension(expression, concepts, catalog), DimensionRefusal)


def test_rate_terminal_and_add_back_are_not_folded_into_ratio():
    catalog = DimensionCatalog(exponents={"money": {"money": 1}, "ratio": {}}, units={})
    concepts = {
        "cfads": "money",
        "debt_service": "money",
        "cash_flow": "money",
        "discount_rate": "ratio",
        "wacc": "ratio",
        "terminal_value": "money",
        "net_interest": "money",
        "tax_rate": "ratio",
    }
    bare = (
        MetricExpression(rate="discount_rate"),
        MetricExpression(rates=("wacc", "discount_rate")),
        MetricExpression(terminal="terminal_value"),
        MetricExpression(add_back=("net_interest", "tax_rate")),
    )
    for expression in bare:
        assert isinstance(compile_dimension(expression, concepts, catalog), DimensionRefusal)
    npv = MetricExpression(numerator_plus=("cash_flow",), rate="discount_rate")
    assert compile_dimension(npv, concepts, catalog) == {"money": 1}
    quotient = MetricExpression(
        numerator_plus=("cfads",),
        denominator_plus=("debt_service",),
        rate="discount_rate",
    )
    assert compile_dimension(quotient, concepts, catalog) == {}


def test_base_without_terms_is_refusal_not_ratio():
    catalog = DimensionCatalog(exponents={"money": {"money": 1}, "ratio": {}}, units={})
    assert isinstance(compile_dimension(MetricExpression(base="dscr"), {}, catalog), DimensionRefusal)


def test_denominator_alone_is_refusal():
    catalog = DimensionCatalog(exponents={"money": {"money": 1}, "ratio": {}}, units={})
    expression = MetricExpression(denominator_plus=("debt_service",))
    assert isinstance(compile_dimension(expression, {"debt_service": "money"}, catalog), DimensionRefusal)


def test_catalog_load_does_not_call_the_dimension_compiler(monkeypatch):
    def fail(*_args, **_kwargs):
        raise AssertionError("compile_dimension")

    monkeypatch.setattr("finance_analysis.domain.dimensions.compile_dimension", fail)
    assert "compile_dimension" not in inspect.getsource(load_financial_catalog)
    assert "compile_dimension" not in inspect.getsource(build_financial_catalog)
    assert "compile_dimension" not in inspect.getsource(result_unit)
    catalog = load_financial_catalog()
    assert catalog.version == "e5e47aa50edf3a3e"


def test_compare_with_does_not_rewrite_a_money_sum():
    catalog = DimensionCatalog(exponents={"money": {"money": 1}, "ratio": {}}, units={})
    expression = MetricExpression(
        numerator_plus=("operating_cash_flow",),
        numerator_minus=("capex",),
        compare_with="project_fcf",
    )
    concepts = {"operating_cash_flow": "money", "capex": "money", "project_fcf": "money"}
    assert compile_dimension(expression, concepts, catalog) == {"money": 1}


def _recording(exponents: dict[str, dict[str, int]]) -> tuple[DimensionCatalog, list[tuple[str, str, str]]]:
    calls: list[tuple[str, str, str]] = []

    class Recording(DimensionCatalog):
        def combine(self, op: str, left: str, right: str):
            calls.append((op, left, right))
            return super().combine(op, left, right)

    return Recording(exponents=exponents, units={}), calls
