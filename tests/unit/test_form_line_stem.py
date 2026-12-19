"""Голое слово официальной строки и код формы в той же подписи.

Подпись одной клиентской книги сюда не входит. Код привязывает строку,
только когда остаток подписи — то же понятие или пустой. Соседний лист
не забирает запас с листа «Баланс».
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.model_types import load_model_types
from finance_analysis.application.sheet_roles import load_sheet_roles
from finance_analysis.domain.calculation.composed_ratio import composed_ratio
from finance_analysis.domain.mapping import assign_rows
from finance_analysis.domain.periods import build_package

_DICTS = {
    "flows": {"inflow": ["приток"]},
    "markers": {"actual": ["факт"], "plan": ["план"], "estimate": ["e"]},
}


def _published_without_the_short_word():
    """Пакет как у уже выпущенного глоссария: короткого слова в словаре нет."""

    concepts = {
        "cogs": {"kind": "measure", "unit": "money"},
        "inventory": {"kind": "measure", "unit": "money"},
        "revenue": {"kind": "measure", "unit": "money"},
        "gross_profit": {"kind": "measure", "unit": "money"},
        "net_income": {"kind": "measure", "unit": "money"},
    }
    glossaries = {
        "cogs": {
            "concept": "cogs",
            "pref": {"ru": "Себестоимость продаж", "en": "Cost of goods sold"},
            "alt": {
                "ru": ["Себестоимость реализации товаров, продукции, работ, услуг"]
            },
            "hidden": {"ru": ["2120", "стр. 2120"]},
        },
        "inventory": {
            "concept": "inventory",
            "pref": {"ru": "Запасы", "en": "Inventory stock"},
            "hidden": {"ru": ["1210", "стр. 1210"]},
        },
        "revenue": {
            "concept": "revenue",
            "pref": {"ru": "Выручка", "en": "Revenue"},
            "hidden": {"ru": ["2110"]},
        },
        "gross_profit": {
            "concept": "gross_profit",
            "pref": {"ru": "Валовая прибыль", "en": "Gross profit"},
        },
        "net_income": {
            "concept": "net_income",
            "pref": {"ru": "Чистая прибыль", "en": "Net income"},
        },
    }
    return build_package(
        {"taxonomy": "core-1", "concepts": concepts}, glossaries, _DICTS
    )


def test_bare_cogs_word_binds_when_the_glossary_has_only_the_long_line():
    package = _published_without_the_short_word()
    assert package.resolve("Себестоимость").concept == "cogs"
    assert package.resolve("Себестоимость за кв.").concept == "cogs"
    assert package.resolve("себестоимость").concept == "cogs"


def test_a_longer_cogs_phrase_stays_unknown():
    package = _published_without_the_short_word()
    assert package.resolve("Себестоимость капитала") is None
    assert package.resolve("себестоимость вместе с амортизацией") is None
    assert package.resolve("Себестоимость (включая амортизацию)") is None
    assert package.resolve("Cost") is None
    assert package.resolve("Прибыль") is None


def test_catalog_keeps_the_official_lines_and_the_bare_word():
    package = load_catalog()
    assert package.resolve("Себестоимость").concept == "cogs"
    assert package.resolve("Себестоимость продаж").concept == "cogs"
    assert package.resolve("себестоимость вместе с амортизацией") is None
    assert package.resolve("Запасы").concept == "inventory"
    assert package.resolve("Выручка").concept == "revenue"
    assert package.resolve("Оборотные активы").concept == "current_assets_total"
    assert (
        package.resolve("Обязательства краткосрочные").concept
        == "current_liabilities_total"
    )


def test_a_parenthetical_qualifier_does_not_bind_the_short_cogs_word():
    package = load_catalog()
    assert package.resolve("Себестоимость").concept == "cogs"
    assert package.resolve("Себестоимость (включая амортизацию)") is None
    assert package.resolve("Себестоимость (без амортизации)") is None


def test_a_unit_or_period_tail_does_not_hide_the_form_code():
    package = load_catalog()
    for label in (
        "Себестоимость продаж 2120, тыс. руб.",
        "Себестоимость продаж 2120 за квартал",
        "Себестоимость продаж 2120 (тыс. руб.)",
    ):
        assert package.resolve(label).concept == "cogs"
    assert package.resolve("2120 Выручка") is None
    assert package.resolve("Выручка 2018") is None


def test_a_form_code_binds_only_when_the_rest_is_the_same_line():
    package = load_catalog()
    assert package.resolve("1210 Запасы").concept == "inventory"
    assert package.resolve("Запасы 1210").concept == "inventory"
    assert package.resolve("стр. 1210 Запасы").concept == "inventory"
    assert package.resolve("2120 Себестоимость продаж").concept == "cogs"
    assert package.resolve("2120 Выручка") is None
    assert package.resolve("1210 Прочие") is None
    assert package.resolve("Выручка 2018") is None


def test_balance_sheet_inventory_stays_primary_beside_the_coded_line():
    package = load_catalog()
    rows = [
        {
            "kind": "fact",
            "binding_key": "balance",
            "row_key": "balance",
            "label": "Запасы",
            "unit": "money",
            "sheet": "Баланс",
        },
        {
            "kind": "fact",
            "binding_key": "statutory",
            "row_key": "statutory",
            "label": "1210 Запасы",
            "unit": "money",
            "sheet": "Фин отчетность РСБУ",
        },
    ]
    assigned = assign_rows(
        rows,
        [],
        package,
        roles=load_sheet_roles(),
        periods={
            "balance": {("ax", "2017"): Decimal(20)},
            "statutory": {("ax", "2015"): Decimal(62)},
        },
    )
    assert assigned["balance"].concept == "inventory"
    assert assigned["balance"].status == "bound" and assigned["balance"].is_primary
    assert assigned["statutory"].concept == "inventory"
    assert (
        assigned["statutory"].status == "bound"
        and assigned["statutory"].is_primary is False
    )


def test_the_only_inventory_row_stays_primary_off_the_balance_sheet():
    package = load_catalog()
    rows = [
        {
            "kind": "fact",
            "binding_key": "stock",
            "row_key": "stock",
            "label": "Запасы",
            "unit": "money",
            "sheet": "BS_PL_DCF",
        }
    ]
    assigned = assign_rows(
        rows,
        [],
        package,
        roles=load_sheet_roles(),
        periods={"stock": {("ax", "2025"): Decimal(9)}},
    )
    assert assigned["stock"].concept == "inventory"
    assert assigned["stock"].status == "bound" and assigned["stock"].is_primary


def test_a_zero_balance_row_does_not_become_primary():
    package = load_catalog()
    roles = load_sheet_roles()
    period = ("a", "Y1")
    rows = [
        {
            "kind": "fact",
            "binding_key": "home-stock",
            "row_key": "home-stock",
            "label": "Запасы",
            "unit": "money",
            "sheet": "Баланс",
        },
        {
            "kind": "fact",
            "binding_key": "live-stock",
            "row_key": "live-stock",
            "label": "Запасы",
            "unit": "money",
            "sheet": "Отчёт",
        },
        {
            "kind": "fact",
            "binding_key": "assets",
            "row_key": "assets",
            "label": "Оборотные активы",
            "unit": "money",
            "sheet": "Баланс",
        },
        {
            "kind": "fact",
            "binding_key": "debt",
            "row_key": "debt",
            "label": "Обязательства краткосрочные",
            "unit": "money",
            "sheet": "Баланс",
        },
    ]
    assigned = assign_rows(
        rows,
        [],
        package,
        roles=roles,
        periods={
            "home-stock": {period: Decimal(0)},
            "live-stock": {period: Decimal(40)},
            "assets": {period: Decimal(100)},
            "debt": {period: Decimal(50)},
        },
    )
    assert assigned["home-stock"].is_primary is False
    assert assigned["live-stock"].is_primary is True
    bindings = [
        {
            "effective_concept": item.concept,
            "concept": item.concept,
            "row_key": key,
            "binding_key": key,
            "is_primary": item.is_primary,
            "status": item.status,
            "source": item.source,
            "unit": "money",
            "evidence": item.evidence,
        }
        for key, item in assigned.items()
        if item.concept and item.status in {"bound", "bound_with_warning"}
    ]
    facts = [
        {
            "row_key": "home-stock",
            "axis_id": "a",
            "period_id": "Y1",
            "normalized_value": "0",
            "cell_id": "home-stock!Y1",
        },
        {
            "row_key": "live-stock",
            "axis_id": "a",
            "period_id": "Y1",
            "normalized_value": "40",
            "cell_id": "live-stock!Y1",
        },
        {
            "row_key": "assets",
            "axis_id": "a",
            "period_id": "Y1",
            "normalized_value": "100",
            "cell_id": "assets!Y1",
        },
        {
            "row_key": "debt",
            "axis_id": "a",
            "period_id": "Y1",
            "normalized_value": "50",
            "cell_id": "debt!Y1",
        },
    ]
    got = composed_ratio(
        "quick_ratio",
        load_model_types().composed["quick_ratio"],
        facts=facts,
        bindings=bindings,
        periods=[
            {
                "axis_id": "a",
                "period_id": "Y1",
                "period_index": 1,
                "grain": "year",
                "timeline_id": "t",
                "period_start": date(2024, 1, 1),
                "period_end": date(2024, 12, 31),
            }
        ],
    )
    assert got["rows"][0]["value"] == Decimal("1.2000000000")


@pytest.mark.parametrize(
    "label",
    ["Запасы", "Оборотные активы", "Обязательства краткосрочные"],
)
def test_a_zero_balance_total_does_not_become_primary(label):
    assigned = assign_rows(
        [
            {
                "kind": "fact",
                "binding_key": "home",
                "row_key": "home",
                "label": label,
                "unit": "money",
                "sheet": "Баланс",
            },
            {
                "kind": "fact",
                "binding_key": "live",
                "row_key": "live",
                "label": label,
                "unit": "money",
                "sheet": "Отчёт",
            },
        ],
        [],
        load_catalog(),
        roles=load_sheet_roles(),
        periods={"home": {("a", "Y1"): Decimal(0)}, "live": {("a", "Y1"): Decimal(40)}},
    )
    assert assigned["home"].is_primary is False
    assert assigned["live"].is_primary is True
