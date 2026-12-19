"""Хвост «в т.ч.», «в том числе» и «из них» — итог понятия перед ним.

Маркер в конце подписи не требует отдельной метки глоссария. Текст после
маркера и строка под этим итогом итогом не становятся.
"""

from __future__ import annotations

from decimal import Decimal

from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.sheet_roles import load_sheet_roles
from finance_analysis.domain.mapping import assign_rows
from finance_analysis.domain.periods import build_package

_DICTS = {
    "flows": {"inflow": ["приток"]},
    "markers": {"actual": ["факт"], "plan": ["план"], "estimate": ["e"]},
}


def _published_without_the_inclusion_alias():
    """Пакет как у выпущенного глоссария: хвоста «в т.ч.» в словаре нет."""

    concepts = {
        "inventory": {"kind": "measure", "unit": "money"},
        "revenue": {"kind": "measure", "unit": "money"},
        "cash": {"kind": "measure", "unit": "money"},
    }
    glossaries = {
        "inventory": {
            "concept": "inventory",
            "pref": {"ru": "Запасы", "en": "Inventory stock"},
            "hidden": {"ru": ["1210"]},
        },
        "revenue": {"concept": "revenue", "pref": {"ru": "Выручка", "en": "Revenue"}},
        "cash": {"concept": "cash", "pref": {"ru": "Денежные средства", "en": "Cash"}},
    }
    return build_package(
        {"taxonomy": "core-1", "concepts": concepts}, glossaries, _DICTS
    )


def _row(key: str, label: str, **extra) -> dict:
    item = {
        "kind": "fact",
        "binding_key": key,
        "row_key": key,
        "label": label,
        "unit": "money",
        "sheet": "Фин отчетность РСБУ",
    }
    item.update(extra)
    return item


def test_trailing_inclusion_marker_binds_the_head_without_a_glossary_alias():
    package = _published_without_the_inclusion_alias()
    for label in (
        "Запасы, в т.ч.,",
        "Запасы, в т.ч.",
        "Запасы, в том числе",
        "Запасы, из них",
    ):
        hit = package.resolve(label)
        assert hit is not None and hit.concept == "inventory", label
        assert package.resolve("Выручка, в т.ч.").concept == "revenue"
    assert package.resolve("Денежные средства, из них:").concept == "cash"
    assert package.resolve("Запасы, в т.ч., тыс. руб.").concept == "inventory"
    assert package.resolve("Запасы, в т.ч. за кв.").concept == "inventory"


def test_a_part_named_after_the_marker_is_not_the_total():
    package = _published_without_the_inclusion_alias()
    for label in (
        "Запасы, в т.ч. сырье и материалы",
        "Запасы, в том числе сырье и материалы",
        "в том числе сырье и материалы",
        "из них готовая продукция",
        "в т.ч. запасы",
        "Запасы и затраты, в т.ч.",
    ):
        assert package.resolve(label) is None, label


def test_inclusion_total_binds_and_the_rows_under_it_do_not():
    package = load_catalog()
    rows = [
        _row("balance", "Запасы", sheet="Баланс"),
        _row("total", "Запасы, в т.ч.,", unit=None),
        _row("repeat", "Запасы", parent_label="Запасы, в т.ч.,", indent=1),
        _row(
            "part",
            "в том числе сырье и материалы",
            parent_label="Запасы, в т.ч.,",
            indent=1,
        ),
        _row(
            "named",
            "Запасы, в т.ч. сырье и материалы",
            parent_label="Запасы, в т.ч.,",
            indent=1,
        ),
        _row(
            "finished",
            "Готовая продукция и товары для перепродажи",
            parent_label="Запасы, в т.ч.,",
            indent=1,
        ),
        _row(
            "days", "Запасы", unit=None, label_path=["Оборачиваемость"], sheet="Баланс"
        ),
    ]
    got = assign_rows(
        rows,
        [],
        package,
        roles=load_sheet_roles(),
        periods={
            "balance": {("ax", "2017"): Decimal(20)},
            "total": {("ax", "2015"): Decimal(62)},
            "repeat": {("ax", "2015"): Decimal(1)},
            "finished": {("ax", "2015"): Decimal(3)},
        },
    )
    assert got["total"].concept == "inventory"
    assert got["total"].status == "bound" and got["total"].is_primary is False
    assert got["balance"].concept == "inventory" and got["balance"].is_primary
    assert got["repeat"].concept is None
    assert got["part"].concept is None
    assert got["named"].concept is None
    assert got["finished"].concept == "inventory_finished_goods"
    assert got["finished"].concept != "inventory"
    assert got["days"].concept is None
