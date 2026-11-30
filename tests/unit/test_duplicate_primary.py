"""Несколько основных строк одного понятия не роняют пересчёт книги.

Обычное понятие становится неоднозначным: порядок строк победителя не
назначает. Итог отчёта остаётся единственной основной строкой. Старшие
транши остаются основными: расчёт их складывает. Одна строка не меняется.
"""

from __future__ import annotations

from finance_analysis.application.catalog import load_catalog
from finance_analysis.domain.mapping import assign_rows
from finance_analysis.domain.validation.semantics import check_derived


def _row(key: str, label: str, **extra) -> dict:
    item = {
        "kind": "fact",
        "binding_key": key,
        "row_key": key,
        "label": label,
        "unit": "money",
        "sheet": "Statement",
    }
    item.update(extra)
    return item


def _verdict(rows: list[dict], events: list[dict] | None = None):
    catalog = load_catalog()
    got = assign_rows(rows, events or [], catalog)
    bindings = [
        {
            "row_key": key,
            "concept": item.concept,
            "effective_concept": item.concept,
            "is_primary": item.is_primary,
            "status": item.status,
        }
        for key, item in got.items()
    ]
    verdict = check_derived(
        {"bindings": bindings},
        catalog=catalog.ids,
        row_keys=frozenset(row["row_key"] for row in rows),
    )
    return got, verdict


def test_two_opening_balances_do_not_reject_the_book():
    got, verdict = _verdict(
        [
            _row("ru", "Остаток на начало периода"),
            _row("en", "Opening balance", sheet="Stocks"),
        ]
    )
    assert verdict.accepted, verdict.detail
    openings = [item for item in got.values() if item.concept == "opening_balance"]
    assert len(openings) == 2
    assert all(not item.is_primary for item in openings)
    assert all(item.status == "ambiguous" for item in openings)


def test_one_opening_balance_stays_the_primary():
    got, verdict = _verdict([_row("ru", "Остаток на начало периода")])
    assert verdict.accepted
    assert got["ru"].concept == "opening_balance"
    assert got["ru"].is_primary is True
    assert got["ru"].status == "bound"


def test_statement_total_is_the_only_financing_primary():
    got, verdict = _verdict(
        [
            _row("total", "Поступления - всего", line_code="4310"),
            _row("part", "Получение кредитов и займов", line_code="4311"),
        ]
    )
    assert verdict.accepted, verdict.detail
    assert got["total"].concept == "financing_inflows"
    assert got["total"].is_primary is True
    assert got["part"].concept == "financing_inflows"
    assert got["part"].is_primary is False
    assert got["part"].status == "bound"


def test_two_senior_tranches_stay_primary_and_the_book_is_accepted():
    got, verdict = _verdict(
        [
            _row("one", "Погашение основного долга по несубординированным кредитам", sheet="Debt"),
            _row("two", "Погашение основного долга по несубординированным кредитам", sheet="Debt 2"),
        ]
    )
    assert verdict.accepted, verdict.detail
    assert got["one"].concept == "senior_principal" and got["one"].is_primary is True
    assert got["two"].concept == "senior_principal" and got["two"].is_primary is True


def test_one_confirmed_opening_stays_primary_beside_another_label():
    events = [
        {"seq": 1, "type": "concept.confirmed", "target": "ru", "binding_key": "ru", "value": "opening_balance"},
    ]
    got, verdict = _verdict(
        [
            _row("ru", "Своя строка"),
            _row("en", "Opening balance", sheet="Stocks"),
        ],
        events,
    )
    assert verdict.accepted, verdict.detail
    assert got["ru"].source == "confirmed" and got["ru"].is_primary is True
    assert got["en"].concept == "opening_balance" and got["en"].is_primary is False


def test_two_confirmed_rows_of_one_concept_do_not_reject_the_book():
    events = [
        {"seq": 1, "type": "concept.confirmed", "target": "a", "binding_key": "a", "value": "principal"},
        {"seq": 2, "type": "concept.confirmed", "target": "b", "binding_key": "b", "value": "principal"},
    ]
    got, verdict = _verdict(
        [_row("a", "Строка A", sheet="One"), _row("b", "Строка B", sheet="Two")],
        events,
    )
    assert verdict.accepted, verdict.detail
    assert got["a"].source == "confirmed" and got["b"].source == "confirmed"
    assert got["a"].is_primary is False and got["b"].is_primary is False
    assert got["a"].status == "ambiguous" and got["b"].status == "ambiguous"


def test_two_lease_rows_stay_bound_for_the_debt_calculator():
    got, verdict = _verdict(
        [
            _row("full", "Обязательства по аренде (ФСБУ 25 / IFRS 16)"),
            _row("ifrs", "IFRS 16 lease liability", sheet="Notes"),
        ]
    )
    assert verdict.accepted, verdict.detail
    assert got["full"].concept == "lease_liability"
    assert got["ifrs"].concept == "lease_liability"
    assert got["full"].is_primary is False and got["ifrs"].is_primary is False
    assert got["full"].status == "bound" and got["ifrs"].status == "bound"


def test_new_principal_synonyms_on_two_sheets_stay_a_tie():
    got, verdict = _verdict(
        [
            _row("debt", "Debt principal", sheet="Debt"),
            _row("cfs", "Погашение кредитов и займов", sheet="CFS"),
        ]
    )
    assert verdict.accepted
    assert got["debt"].concept == "principal" and got["debt"].is_primary is False
    assert got["cfs"].concept == "principal" and got["cfs"].is_primary is False
    assert got["debt"].status == "ambiguous" and got["cfs"].status == "ambiguous"
