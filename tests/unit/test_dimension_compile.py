"""Обход формулы на существующем DimensionCatalog.combine.

Ручные фикстуры — выражения. Отдельный тест читает формулы coverage.yaml
через load_metric_catalog и не подменяет каталог.
"""

from __future__ import annotations

import ast
from pathlib import Path

from finance_analysis.application.catalog import load_catalog, load_dimensions
from finance_analysis.application.model_types import load_metric_catalog
from finance_analysis.domain.model_types import (
    ADD_BACK,
    BASE,
    COMPARE_WITH,
    EMPTY,
    INCOMPATIBLE,
    ONE_OF,
    RATE,
    RESULT,
    TERMINAL,
    UNKNOWN,
    UNNAMED,
    UNREAD_ONE_OF,
    DimensionCatalog,
    DimensionRefusal,
    MetricExpression,
    compile_dimension,
)

_SRC = Path(__file__).resolve().parents[2] / "src" / "finance_analysis"
# Отказ, не тихий пропуск. total_debt сюда не входит: обход даёт деньги.
_GAPS = {
    "irr": RESULT,
    "adscr": BASE,
    "dscr_avg": BASE,
    "dscr_min": BASE,
}


def test_money_over_money_uses_dimension_catalog_combine():
    catalog, calls = _recording({"money": {"money": 1}, "ratio": {}})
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
    catalog = _money()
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
    assert missing.reason == UNKNOWN
    assert isinstance(unknown, DimensionRefusal)
    assert unknown.reason == UNKNOWN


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
    refused = compile_dimension(expression, concepts, bare)
    assert isinstance(refused, DimensionRefusal)
    assert refused.reason == UNNAMED


def test_combine_none_is_not_unnamed():
    class NoneRatio(DimensionCatalog):
        def combine(self, op: str, left: str, right: str):
            if op == "ratio":
                return None
            return super().combine(op, left, right)

    catalog = NoneRatio(exponents={"money": {"money": 1}, "ratio": {}}, units={})
    expression = MetricExpression(
        numerator_plus=("cfads",),
        denominator_plus=("debt_service",),
    )
    result = compile_dimension(
        expression,
        {"cfads": "money", "debt_service": "money"},
        catalog,
    )
    assert isinstance(result, DimensionRefusal)
    assert result.reason == INCOMPATIBLE


def test_money_sum_is_not_rewritten_as_ratio():
    catalog, calls = _recording({"money": {"money": 1}, "ratio": {}})
    expression = MetricExpression(
        numerator_plus=("operating", "investing", "financing")
    )
    concepts = {name: "money" for name in ("operating", "investing", "financing")}
    result = compile_dimension(expression, concepts, catalog)
    assert calls == [("add", "money", "money"), ("add", "money", "money")]
    assert result == {"money": 1}
    assert not catalog.matches("ratio", result)


def test_single_stream_without_a_result_operation_refuses():
    result = compile_dimension(
        MetricExpression(numerator_plus=("project_fcf",)),
        {"project_fcf": "money"},
        _money(),
    )
    assert isinstance(result, DimensionRefusal)
    assert result.reason == RESULT
    pinned = compile_dimension(
        MetricExpression(numerator_plus=("project_fcf",), compare_with="project_fcf"),
        {"project_fcf": "money"},
        _money(),
    )
    assert isinstance(pinned, DimensionRefusal)
    assert pinned.reason == RESULT
    missing = compile_dimension(
        MetricExpression(numerator_plus=("project_fcf",), compare_with="missing"),
        {"project_fcf": "money"},
        _money(),
    )
    assert isinstance(missing, DimensionRefusal)
    assert missing.reason == UNKNOWN


def test_several_money_terms_add_then_divide():
    catalog, calls = _recording({"money": {"money": 1}, "ratio": {}})
    expression = MetricExpression(
        numerator_plus=("ebitda",),
        numerator_minus=("cash_taxes", "capex"),
        denominator_plus=("interest", "principal"),
    )
    names = ("ebitda", "cash_taxes", "capex", "interest", "principal")
    concepts = {name: "money" for name in names}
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
        exponents={
            "money": {"money": 1},
            "energy": {"energy": 1},
            "count": {"count": 1},
            "currency_per_count": {"money": 1, "count": -1},
            "energy_per_count": {"energy": 1, "count": -1},
            "ratio": {},
        },
        units={},
    )
    expression = MetricExpression(
        one_of=frozenset({"revenue", "generation"}),
        one_of_order=("revenue", "generation"),
        denominator_plus=("items",),
    )
    concepts = {"revenue": "money", "generation": "energy", "items": "count"}
    result = compile_dimension(expression, concepts, catalog)
    assert isinstance(result, DimensionRefusal)
    assert result.reason == ONE_OF


def test_one_of_beside_plus_is_not_silent():
    expression = MetricExpression(
        numerator_plus=("ebitda",),
        one_of=frozenset({"ebit"}),
        denominator_plus=("interest",),
    )
    concepts = {"ebitda": "money", "ebit": "money", "interest": "money"}
    result = compile_dimension(expression, concepts, _money())
    assert isinstance(result, DimensionRefusal)
    assert result.reason == UNREAD_ONE_OF


def test_adding_different_dimensions_is_refusal():
    catalog = DimensionCatalog(
        exponents={"money": {"money": 1}, "energy": {"energy": 1}, "ratio": {}},
        units={},
    )
    expression = MetricExpression(numerator_plus=("revenue", "generation"))
    concepts = {"revenue": "money", "generation": "energy"}
    result = compile_dimension(expression, concepts, catalog)
    assert isinstance(result, DimensionRefusal)
    assert result.reason == INCOMPATIBLE


def test_money_rate_does_not_leave_the_result_money():
    expression = MetricExpression(numerator_plus=("cash_flow",), rate="discount_rate")
    result = compile_dimension(
        expression,
        {"cash_flow": "money", "discount_rate": "money"},
        _money(),
    )
    assert isinstance(result, DimensionRefusal)
    assert result.reason == RATE


def test_dimensionless_rate_keeps_money_and_a_quotient():
    catalog = _money()
    concepts = {
        "cash_flow": "money",
        "cfads": "money",
        "debt_service": "money",
        "discount_rate": "ratio",
        "wacc": "ratio",
    }
    npv = MetricExpression(numerator_plus=("cash_flow",), rate="discount_rate")
    assert compile_dimension(npv, concepts, catalog) == {"money": 1}
    quotient = MetricExpression(
        numerator_plus=("cfads",),
        denominator_plus=("debt_service",),
        rates=("wacc", "discount_rate"),
    )
    assert compile_dimension(quotient, concepts, catalog) == {}
    bare = compile_dimension(MetricExpression(rate="discount_rate"), concepts, catalog)
    assert isinstance(bare, DimensionRefusal)
    assert bare.reason == RESULT


def test_add_back_checks_numerator_tax_and_compare():
    catalog = _money()
    expression = MetricExpression(
        numerator_plus=("operating_cash_flow",),
        numerator_minus=("capex",),
        add_back=("net_interest", "tax_rate"),
        compare_with="project_fcf",
    )
    concepts = {
        "operating_cash_flow": "money",
        "capex": "money",
        "net_interest": "money",
        "tax_rate": "ratio",
        "project_fcf": "money",
    }
    assert compile_dimension(expression, concepts, catalog) == {"money": 1}
    money_tax = dict(concepts, tax_rate="money")
    refused_tax = compile_dimension(expression, money_tax, catalog)
    assert isinstance(refused_tax, DimensionRefusal)
    assert refused_tax.reason == ADD_BACK
    ratio_interest = dict(concepts, net_interest="ratio")
    refused_interest = compile_dimension(expression, ratio_interest, catalog)
    assert isinstance(refused_interest, DimensionRefusal)
    assert refused_interest.reason == ADD_BACK
    ratio_compare = dict(concepts, project_fcf="ratio")
    refused_compare = compile_dimension(expression, ratio_compare, catalog)
    assert isinstance(refused_compare, DimensionRefusal)
    assert refused_compare.reason == COMPARE_WITH


def test_terminal_must_match_the_result():
    catalog = _money()
    expression = MetricExpression(
        numerator_plus=("operating", "investing"),
        terminal="terminal_value",
    )
    matched = compile_dimension(
        expression,
        {"operating": "money", "investing": "money", "terminal_value": "money"},
        catalog,
    )
    assert matched == {"money": 1}
    refused = compile_dimension(
        expression,
        {"operating": "money", "investing": "money", "terminal_value": "ratio"},
        catalog,
    )
    assert isinstance(refused, DimensionRefusal)
    assert refused.reason == TERMINAL
    bare = compile_dimension(
        MetricExpression(terminal="terminal_value"),
        {"terminal_value": "money"},
        catalog,
    )
    assert isinstance(bare, DimensionRefusal)
    assert bare.reason == RESULT


def test_base_is_not_an_empty_formula():
    catalog = _money()
    bare = compile_dimension(MetricExpression(base="dscr"), {}, catalog)
    assert isinstance(bare, DimensionRefusal)
    assert bare.reason == BASE
    with_terms = MetricExpression(
        base="dscr",
        numerator_plus=("cfads",),
        denominator_plus=("debt_service",),
    )
    overlapped = compile_dimension(
        with_terms,
        {"cfads": "money", "debt_service": "money"},
        catalog,
    )
    assert isinstance(overlapped, DimensionRefusal)
    assert overlapped.reason == BASE
    empty = compile_dimension(MetricExpression(), {}, catalog)
    assert isinstance(empty, DimensionRefusal)
    assert empty.reason == EMPTY


def test_denominator_alone_is_refusal():
    expression = MetricExpression(denominator_plus=("debt_service",))
    result = compile_dimension(expression, {"debt_service": "money"}, _money())
    assert isinstance(result, DimensionRefusal)
    assert result.reason == RESULT


def test_compare_with_matches_a_money_sum():
    catalog = _money()
    expression = MetricExpression(
        numerator_plus=("operating_cash_flow",),
        numerator_minus=("capex",),
        compare_with="project_fcf",
    )
    concepts = {
        "operating_cash_flow": "money",
        "capex": "money",
        "project_fcf": "money",
    }
    assert compile_dimension(expression, concepts, catalog) == {"money": 1}
    refused = compile_dimension(
        expression, dict(concepts, project_fcf="ratio"), catalog
    )
    assert isinstance(refused, DimensionRefusal)
    assert refused.reason == COMPARE_WITH


def test_coverage_formulas_compile_with_named_gaps():
    expressions, concepts, catalog = _coverage()
    assert _powers(expressions, concepts, catalog, "dscr") == {}
    assert _powers(expressions, concepts, catalog, "llcr") == {}
    assert _powers(expressions, concepts, catalog, "npv") == {"money": 1}
    assert _powers(expressions, concepts, catalog, "total_debt") == {"money": 1}
    assert _powers(
        expressions, concepts, catalog, "fcf_identity.fcff_after_interest"
    ) == {"money": 1}
    icr = expressions["icr"]
    assert tuple(icr.one_of_order) == ("ebitda", "ebit")
    for alternative in icr.one_of_order:
        one = MetricExpression(
            numerator_plus=(alternative,),
            denominator_plus=icr.denominator_plus,
        )
        assert compile_dimension(one, concepts, catalog) == {}
    assert _powers(expressions, concepts, catalog, "icr") == {}
    for name, reason in _GAPS.items():
        refused = compile_dimension(expressions[name], concepts, catalog)
        assert isinstance(refused, DimensionRefusal)
        assert refused.reason == reason, name


def test_compiler_mention_is_only_in_dimensions_until_wiring_pr_deletes_this():
    """Временно. PR, который встроит компилятор в загрузку каталога, удаляет этот тест.

    Строка в бочке не считается: ищется имя в AST, не подстрока файла.
    """

    found = []
    for path in sorted(_SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            defined = (
                isinstance(node, ast.FunctionDef) and node.name == "compile_dimension"
            )
            referenced = isinstance(node, ast.Name) and node.id == "compile_dimension"
            called = (
                isinstance(node, ast.Attribute) and node.attr == "compile_dimension"
            )
            if defined or referenced or called:
                found.append(path.relative_to(_SRC).as_posix())
                break
    assert found == ["domain/model_types/dimensions.py"]


def _money() -> DimensionCatalog:
    return DimensionCatalog(exponents={"money": {"money": 1}, "ratio": {}}, units={})


def _recording(
    exponents: dict[str, dict[str, int]],
) -> tuple[DimensionCatalog, list[tuple[str, str, str]]]:
    calls: list[tuple[str, str, str]] = []

    class Recording(DimensionCatalog):
        def combine(self, op: str, left: str, right: str):
            calls.append((op, left, right))
            return super().combine(op, left, right)

    return Recording(exponents=exponents, units={}), calls


def _coverage():
    package = load_catalog()
    concepts = {name: item.dimension for name, item in package.concepts.items()}
    _inputs, _variants, _composed, _bases, _rates, expressions = load_metric_catalog()
    return expressions, concepts, load_dimensions()


def _powers(expressions, concepts, catalog, name: str) -> dict[str, int]:
    result = compile_dimension(expressions[name], concepts, catalog)
    assert not isinstance(result, DimensionRefusal), name
    return dict(result)
