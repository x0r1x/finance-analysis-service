"""Универсальная привязка unknown: код строки, затем алиас, затем подтверждение.

Подписи одной книги сюда не входят. Ничья двух строк одного понятия
не выбирает победителя, пока нет concept.confirmed.
"""

from __future__ import annotations

import json
from pathlib import Path

from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.financial_catalog import load_financial_catalog
from finance_analysis.domain.glossary import label_keys
from finance_analysis.domain.mapping import assign_rows

CATALOG_VERSION = "e5e47aa50edf3a3e"
_CLIENT = ("ашан", "auchan", "предпосылки", "inputs25012017")
# Стандартные имена и коды форм. Не подписи Packt, RVI или одной клиентской книги.
_PHRASES = {
    "cash_taxes": (
        "Income tax paid",
        "Income taxes paid",
        "Уплаченный налог на прибыль",
        "4124",
        "стр. 4124",
    ),
    "income_tax": (
        "Income tax expense",
        "Current income tax",
        "Текущий налог на прибыль",
        "2410",
        "стр. 2410",
        "2411",
        "стр. 2411",
    ),
    "revenue": ("2110", "стр. 2110", "Выручка от продаж"),
    "cogs": ("2120", "стр. 2120", "Cost of sales"),
    "gross_profit": ("2100", "стр. 2100"),
    "ebt": ("2300", "стр. 2300", "Earnings before tax", "Прибыль до налогообложения"),
    "net_income": ("2400", "стр. 2400"),
    "fixed_assets": ("1150", "стр. 1150", "Property, plant and equipment"),
    "intangibles": ("1110", "стр. 1110"),
    "inventory": ("1210", "стр. 1210", "Inventories"),
    "receivables": ("1230", "стр. 1230", "Accounts receivable"),
    "cash": ("1250", "стр. 1250"),
    "share_capital": ("1310", "стр. 1310"),
    "retained_earnings": ("1370", "стр. 1370"),
    "deferred_tax_asset": ("1180", "стр. 1180"),
    "deferred_tax_liability": ("1420", "стр. 1420"),
    "selling_expenses": ("2210", "стр. 2210", "Distribution costs"),
    "total_assets": ("1600", "стр. 1600"),
    "cash_net": ("4400", "стр. 4400"),
    "cash_opening": ("4450", "стр. 4450"),
    "cash_balance": ("4500", "стр. 4500"),
    # Строка 4311 приложения 4 к приказу 66н: получение кредитов и займов.
    # Итог 4310 уже алиас. «Получено займов и кредитов» не добавлено: на листе
    # предпосылок это заголовок блока, а понятие допускает несколько primary.
    "financing_inflows": (
        "Получение кредитов и займов",
        "Proceeds from borrowings",
        "4311",
        "стр. 4311",
    ),
    # Остаток финансового лизинга. IFRS 16 / ФСБУ 25, не платёж периода.
    "lease_liability": ("Остаток долга по финансовому лизингу",),
}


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


def _fixture_labels() -> list[str]:
    root = Path(__file__).resolve().parents[1] / "fixtures" / "builder"
    found: list[str] = []
    for path in sorted(root.glob("*/context.json")):
        _collect_labels(json.loads(path.read_text()), found)
    return found


def _collect_labels(node, found: list[str]) -> None:
    if isinstance(node, dict):
        label = node.get("label")
        if isinstance(label, str):
            found.append(label)
        for value in node.values():
            _collect_labels(value, found)
    elif isinstance(node, list):
        for value in node:
            _collect_labels(value, found)


def test_catalog_version_stays_when_glossary_aliases_change():
    assert load_financial_catalog().version == CATALOG_VERSION


def test_standard_phrases_bind_one_concept_and_are_not_book_labels():
    package = load_catalog()
    occupied = {key for label in _fixture_labels() for key in label_keys(label)}
    for concept, phrases in _PHRASES.items():
        for phrase in phrases:
            folded = phrase.casefold()
            assert not any(token in folded for token in _CLIENT)
            assert not set(label_keys(phrase)) & occupied
            hit = package.resolve(phrase)
            assert hit is not None and hit.concept == concept
            assert package.ambiguous_hits(phrase) == ()


def test_unmatched_label_binds_by_stated_line_code():
    package = load_catalog()
    coded = assign_rows([_row("tax", "Прочая строка", line_code="стр. 4124")], [], package)["tax"]
    assert coded.concept == "cash_taxes"
    assert coded.status == "bound"
    assert coded.source == "inferred"
    assert coded.evidence.get("line_code") == "стр. 4124"
    bare = assign_rows([_row("bare", "Прочая строка", line_code="4124")], [], package)["bare"]
    assert bare.concept is None
    named = assign_rows([_row("named", "4124")], [], package)["named"]
    assert named.concept == "cash_taxes"
    accrued = assign_rows([_row("accrued", "2410")], [], package)["accrued"]
    assert accrued.concept == "income_tax"


def test_universal_alias_binds_when_the_row_has_no_code():
    package = load_catalog()
    paid = assign_rows([_row("paid", "Income tax paid")], [], package)["paid"]
    assert paid.concept == "cash_taxes" and paid.status == "bound" and paid.is_primary
    russian = assign_rows([_row("ru", "Уплаченный налог на прибыль")], [], package)["ru"]
    assert russian.concept == "cash_taxes"
    expense = assign_rows([_row("expense", "Income tax expense")], [], package)["expense"]
    assert expense.concept == "income_tax"


def test_two_closing_cash_codes_stay_untied_until_one_is_confirmed():
    package = load_catalog()
    rows = [
        _row("a", "Строка А", line_code="стр. 4500"),
        _row("b", "Строка Б", line_code="стр. 4500"),
    ]
    tied = assign_rows(rows, [], package)
    assert tied["a"].concept == tied["b"].concept == "cash_balance"
    assert tied["a"].status == tied["b"].status == "ambiguous"
    assert tied["a"].is_primary is False and tied["b"].is_primary is False
    confirmed = assign_rows(
        rows,
        [
            {
                "seq": 1,
                "type": "concept.confirmed",
                "binding_key": "a",
                "value": "cash_balance",
                "actor_type": "human",
                "actor_id": "reader",
            }
        ],
        package,
    )
    assert confirmed["a"].source == "confirmed" and confirmed["a"].is_primary
    assert confirmed["a"].concept == "cash_balance"
    assert confirmed["b"].is_primary is False
