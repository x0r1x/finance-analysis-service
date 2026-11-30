"""Универсальная привязка unknown: код строки, затем алиас, затем подтверждение.

Подписи одной книги сюда не входят. Ничья двух строк одного понятия
не выбирает победителя, пока нет concept.confirmed.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.financial_catalog import load_financial_catalog
from finance_analysis.domain.glossary import label_keys
from finance_analysis.domain.mapping import SheetRoles, assign_rows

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
    "financial_investments_lt": (
        "Долгосрочные финансовые вложения",
        "Долгосрочные инвестиции",
        "1170",
        "стр. 1170",
    ),
    "financial_investments_st": (
        "Финансовые вложения (за исключением денежных эквивалентов)",
        "Краткосрочные финансовые вложения",
        "Краткосрочные инвестиции",
        "1240",
        "стр. 1240",
    ),
    "vat_receivable": ("Налог на добавленную стоимость по приобретенным ценностям", "1220", "стр. 1220"),
    "other_noncurrent_assets": ("Прочие внеоборотные активы", "1190", "стр. 1190"),
    "other_current_assets": ("Прочие оборотные активы", "1260", "стр. 1260"),
    "share_premium": ("Добавочный капитал (без переоценки)", "1350", "стр. 1350"),
    "statutory_reserve": ("Резервный капитал", "1360", "стр. 1360"),
    "other_lt_liabilities": ("Прочие долгосрочные обязательства", "1450", "стр. 1450"),
    "other_st_liabilities": ("Прочие краткосрочные обязательства", "1550", "стр. 1550"),
    "admin_expenses": ("Административные расходы", "2220", "стр. 2220"),
    "participation_income": ("Доходы от участия в других организациях", "2310", "стр. 2310"),
    "interest_income": ("Проценты к получению", "2320", "стр. 2320"),
    "dividends_paid": ("Дивиденды уплаченные", "4322", "стр. 4322"),
    "noncurrent_assets_total": ("Итого внеоборотных активов", "Итого по разделу I", "1100", "стр. 1100"),
    "current_assets_total": ("Итого оборотных активов", "Итого по разделу II", "1200", "стр. 1200"),
    "equity_total": ("Итого капитал и резервы", "1300", "стр. 1300"),
    "equity_and_liabilities": ("Итого обязательства и капитал", "1700", "стр. 1700"),
    "nwc_change": ("Изменение оборотного капитала", "Change in working capital"),
    "capex_vat_refund": ("Возмещение НДС по капитальным затратам",),
    "business_acquisitions": ("Приобретения организаций", "Acquisition of subsidiaries"),
    "construction_in_progress": ("Незавершенное строительство", "Construction in progress"),
    "other_payables": ("Прочие кредиторы", "Other payables"),
    "interest_coverage": ("ISCR",),
    "debt_to_ebitda": ("Долг/EBITDA", "Debt/EBITDA"),
    "return_on_assets": ("Рентабельность активов", "Return on assets"),
    "return_on_sales": ("Рентабельность продаж",),
    "other_gains_losses": ("Прочие доходы и расходы",),
    "operating_overhead": ("Общехозяйственные, административные, коммерческие и прочие операционные расходы",),
    "equity_issuance": ("Proceeds from issuance of shares",),
    "other_investing_cash": ("Прочие инвестиции, поступления от продажи активов",),
    "financial_investments_change": ("Изменение в финансовых вложениях",),
    "noncurrent_liabilities_total": ("Итого долгосрочные обязательства", "Итого долгосрочные обязательства:"),
    "current_liabilities_total": ("Итого краткосрочные обязательства", "Итого краткосрочные обязательства:"),
    "provisions": ("Резервы предстоящих расходов и платежей", "Оценочные обязательства", "1540"),
    "subscribed_capital_unpaid": ("Задолженность участников (учредителей) по взносам в уставный капитал",),
    "inventory_finished_goods": ("Готовая продукция и товары для перепродажи",),
    "trade_receivables": ("Покупатели и заказчики",),
    "trade_payables": ("Поставщики и подрядчики",),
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


def test_repeated_form_line_stays_bound_on_every_copy():
    package = load_catalog()
    rows = [
        _row("a", "Долгосрочные финансовые вложения", sheet="Баланс"),
        _row("b", "Долгосрочные финансовые вложения", sheet="Справка"),
    ]
    assigned = assign_rows(rows, [], package)
    assert assigned["a"].concept == assigned["b"].concept == "financial_investments_lt"
    assert assigned["a"].status == assigned["b"].status == "bound"
    assert assigned["a"].is_primary
    assert assigned["b"].is_primary is False


def test_generic_principal_repayment_binds_and_the_zero_row_drops():
    """«Погашение обязательств» — погашение кредитов, не имя клиента.

    Нулевая более узкая строка не остаётся основной.
    """

    package = load_catalog()
    phrase = "Погашение обязательств"
    occupied = {key for label in _fixture_labels() for key in label_keys(label)}
    assert not set(label_keys(phrase)) & occupied
    assert package.resolve(phrase).concept == "principal"
    assert package.ambiguous_hits(phrase) == ()
    rows = [
        _row("generic", "Погашение обязательств, за кв."),
        _row("specific", "Погашение обязательств по привлеченным кредитам за кв."),
    ]
    assigned = assign_rows(
        rows,
        [],
        package,
        periods={
            "generic": {("axis", "y"): Decimal(1)},
            "specific": {("axis", "y"): Decimal(0)},
        },
    )
    assert assigned["generic"].concept == assigned["specific"].concept == "principal"
    assert assigned["generic"].status == "bound" and assigned["generic"].is_primary
    assert assigned["specific"].status == "bound" and assigned["specific"].is_primary is False


def test_heading_and_assumption_sheet_are_not_a_line():
    package = load_catalog()
    roles = SheetRoles(statement=("Баланс",), outputs=("Outputs",), assumptions=("Inputs", "Предпосылки"))
    rows = [
        _row("head", "Коэффициент", sheet="Outputs"),
        _row("driver", "Объём", sheet="Inputs_base"),
        _row("named", "Input Assumptions"),
        _row("line", "Выручка от продаж", sheet="Inputs_base"),
    ]
    # «Input Assumptions» — лист Packt, не хвост слова Inputs.
    rows[2]["sheet"] = "Input Assumptions"
    assigned = assign_rows(rows, [], package, roles=roles)
    assert assigned["head"].status == "not_applicable"
    assert assigned["head"].concept is None
    assert assigned["driver"].status == "not_applicable"
    assert assigned["named"].status == "unknown"
    assert assigned["line"].concept == "revenue"
    assert assigned["line"].status == "bound"
