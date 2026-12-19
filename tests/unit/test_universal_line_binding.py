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
from finance_analysis.application.sheet_roles import load_sheet_roles
from finance_analysis.domain.mapping import (
    Candidate,
    RowEvidence,
    SheetRoles,
    assign_rows,
)
from finance_analysis.domain.periods import LabelHit, label_keys

CATALOG_VERSION = "23083259ed2f42cd"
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
    "vat_receivable": (
        "Налог на добавленную стоимость по приобретенным ценностям",
        "1220",
        "стр. 1220",
    ),
    "other_noncurrent_assets": ("Прочие внеоборотные активы", "1190", "стр. 1190"),
    "other_current_assets": ("Прочие оборотные активы", "1260", "стр. 1260"),
    "share_premium": ("Добавочный капитал (без переоценки)", "1350", "стр. 1350"),
    "statutory_reserve": ("Резервный капитал", "1360", "стр. 1360"),
    "other_lt_liabilities": ("Прочие долгосрочные обязательства", "1450", "стр. 1450"),
    "other_st_liabilities": ("Прочие краткосрочные обязательства", "1550", "стр. 1550"),
    "admin_expenses": ("Административные расходы", "2220", "стр. 2220"),
    "participation_income": (
        "Доходы от участия в других организациях",
        "2310",
        "стр. 2310",
    ),
    "interest_income": ("Проценты к получению", "2320", "стр. 2320"),
    "dividends_paid": ("Дивиденды уплаченные", "4322", "стр. 4322"),
    "noncurrent_assets_total": (
        "Итого внеоборотных активов",
        "Итого по разделу I",
        "1100",
        "стр. 1100",
    ),
    "current_assets_total": (
        "Итого оборотных активов",
        "Итого по разделу II",
        "1200",
        "стр. 1200",
        "Total current assets",
        "Оборотные активы",
    ),
    "equity_total": ("Итого капитал и резервы", "1300", "стр. 1300"),
    "equity_and_liabilities": ("Итого обязательства и капитал", "1700", "стр. 1700"),
    "nwc_change": ("Изменение оборотного капитала", "Change in working capital"),
    "capex_vat_refund": ("Возмещение НДС по капитальным затратам",),
    "business_acquisitions": (
        "Приобретения организаций",
        "Acquisition of subsidiaries",
    ),
    "construction_in_progress": (
        "Незавершенное строительство",
        "Construction in progress",
    ),
    "other_payables": ("Прочие кредиторы", "Other payables"),
    "interest_coverage": ("ISCR",),
    "debt_to_ebitda": ("Долг/EBITDA", "Debt/EBITDA"),
    "return_on_assets": ("Рентабельность активов", "Return on assets"),
    "return_on_sales": ("Рентабельность продаж",),
    "other_gains_losses": ("Прочие доходы и расходы",),
    "operating_overhead": (
        "Общехозяйственные, административные, коммерческие и прочие операционные расходы",
    ),
    "equity_issuance": ("Proceeds from issuance of shares",),
    "other_investing_cash": ("Прочие инвестиции, поступления от продажи активов",),
    "financial_investments_change": ("Изменение в финансовых вложениях",),
    "noncurrent_liabilities_total": (
        "Итого долгосрочные обязательства",
        "Итого долгосрочные обязательства:",
    ),
    "current_liabilities_total": (
        "Итого краткосрочные обязательства",
        "Итого краткосрочные обязательства:",
        "Total short-term liabilities",
        "Обязательства краткосрочные",
    ),
    "provisions": (
        "Резервы предстоящих расходов и платежей",
        "Оценочные обязательства",
        "1540",
    ),
    "subscribed_capital_unpaid": (
        "Задолженность участников (учредителей) по взносам в уставный капитал",
    ),
    "inventory_finished_goods": ("Готовая продукция и товары для перепродажи",),
    "trade_receivables": ("Покупатели и заказчики",),
    "trade_payables": ("Поставщики и подрядчики",),
    "opening_balance": (
        "Остаток на начало периода",
        "Opening balance",
        "Balance at the beginning of the period",
    ),
    "closing_balance": (
        "Остаток на конец периода",
        "Closing balance",
        "Balance at the end of the period",
    ),
    "working_capital": (
        "Net working capital",
        "Чистый оборотный капитал",
    ),
    "income_investments": ("Доходные вложения в материальные ценности", "1160"),
    "other_revenue": ("Прочая выручка", "Other revenue"),
    "ppe_purchases": (
        "Приобретение основных средств",
        "Purchase of property, plant and equipment",
    ),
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
    labels = _fixture_labels()
    for concept, phrases in _PHRASES.items():
        for phrase in phrases:
            folded = phrase.casefold()
            assert not any(token in folded for token in _CLIENT)
            keys = set(label_keys(phrase))
            # Общая подпись фикстуры допустима, только если это то же понятие.
            for label in labels:
                if not keys & set(label_keys(label)):
                    continue
                shared = package.resolve(label)
                assert shared is not None and shared.concept == concept, (phrase, label)
            hit = package.resolve(phrase)
            assert hit is not None and hit.concept == concept
            assert package.ambiguous_hits(phrase) == ()


def test_ambiguous_financial_labels_do_not_enter_the_glossary():
    package = load_catalog()
    for label in (
        "Оборотный капитал",
        "Working capital",
        "Приобретение дочерних организаций",
        "Погашено новых займов и кредитов",
        "Погашено существующих займов и кредитов",
    ):
        assert package.resolve(label) is None


def test_inventory_stock_requires_context_for_a_breakdown_total():
    """Хвост «в т.ч.» — сам итог. Две такие строки без различия остаются ничьёй.

    Строка дней в блоке оборачиваемости итогом запасов не становится.
    """

    package = load_catalog()
    got = assign_rows(
        [
            _row("days", "Запасы", label_path_json='["Оборачиваемость"]'),
            _row(
                "stock",
                "Запасы, в т.ч.,",
                parent_label="II. ОБОРОТНЫЕ АКТИВЫ",
                unit=None,
            ),
            _row("no_context", "Запасы, в т.ч.,", unit=None),
        ],
        [],
        package,
        evidence={
            "days": RowEvidence(candidates=(Candidate("inventory", lexical=True),))
        },
    )
    assert got["stock"].concept == got["no_context"].concept == "inventory"
    assert got["stock"].status == got["no_context"].status == "ambiguous"
    assert got["stock"].is_primary is False and got["no_context"].is_primary is False
    assert got["days"].concept is None
    assert got["days"].evidence["nil"] == "structure_filtered"


def test_unmatched_label_binds_by_stated_line_code():
    package = load_catalog()
    coded = assign_rows(
        [_row("tax", "Прочая строка", line_code="стр. 4124")], [], package
    )["tax"]
    assert coded.concept == "cash_taxes"
    assert coded.status == "bound"
    assert coded.source == "inferred"
    assert coded.evidence.get("line_code") == "стр. 4124"
    bare = assign_rows([_row("bare", "Прочая строка", line_code="4124")], [], package)[
        "bare"
    ]
    assert bare.concept == "cash_taxes"
    assert bare.status == "bound"
    named = assign_rows([_row("named", "4124")], [], package)["named"]
    assert named.concept == "cash_taxes"
    accrued = assign_rows([_row("accrued", "2410")], [], package)["accrued"]
    assert accrued.concept == "income_tax"


def test_universal_alias_binds_when_the_row_has_no_code():
    package = load_catalog()
    paid = assign_rows([_row("paid", "Income tax paid")], [], package)["paid"]
    assert paid.concept == "cash_taxes" and paid.status == "bound" and paid.is_primary
    russian = assign_rows([_row("ru", "Уплаченный налог на прибыль")], [], package)[
        "ru"
    ]
    assert russian.concept == "cash_taxes"
    expense = assign_rows([_row("expense", "Income tax expense")], [], package)[
        "expense"
    ]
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


def test_repeated_form_line_without_a_copy_stays_ambiguous():
    """Одинаковая подпись без доказательства копии не выбирает первую строку."""

    package = load_catalog()
    rows = [
        _row("a", "Долгосрочные финансовые вложения", sheet="Баланс"),
        _row("b", "Долгосрочные финансовые вложения", sheet="Справка"),
    ]
    assigned = assign_rows(rows, [], package)
    assert assigned["a"].concept == assigned["b"].concept == "financial_investments_lt"
    assert assigned["a"].status == assigned["b"].status == "ambiguous"
    assert assigned["a"].is_primary is False and assigned["b"].is_primary is False


def test_repeated_line_with_different_values_stays_ambiguous():
    package = load_catalog()
    label = "Долгосрочные финансовые вложения"
    rows = [
        _row("first", label),
        _row("second", label),
    ]
    assigned = assign_rows(
        rows,
        [],
        package,
        periods={
            "first": {("axis", "2020"): Decimal(1)},
            "second": {("axis", "2020"): Decimal(2)},
        },
    )
    assert assigned["first"].status == assigned["second"].status == "ambiguous"
    assert (
        assigned["first"].is_primary is False and assigned["second"].is_primary is False
    )


def test_same_periods_are_not_a_copy_and_order_is_not_priority():
    package = load_catalog()
    label = "Добавочный капитал (без переоценки)"
    series = {("axis", "2020"): Decimal(1), ("axis", "2021"): Decimal(4)}
    assigned = assign_rows(
        [_row("later", label), _row("earlier", label)],
        [],
        package,
        periods={"later": series, "earlier": dict(series)},
    )
    assert assigned["later"].concept == assigned["earlier"].concept == "share_premium"
    assert (
        assigned["later"].is_primary is False
        and assigned["earlier"].is_primary is False
    )
    assert assigned["later"].status == assigned["earlier"].status == "ambiguous"


def test_proven_copy_keeps_the_longer_source():
    package = load_catalog()
    label = "Добавочный капитал (без переоценки)"
    assigned = assign_rows(
        [_row("copy", label, sheet="Справка"), _row("source", label, sheet="Баланс")],
        [],
        package,
        periods={
            "source": {("axis", "2020"): Decimal(3), ("axis", "2021"): Decimal(3)},
            "copy": {("axis", "2020"): Decimal(3)},
        },
    )
    assert assigned["source"].status == "bound" and assigned["source"].is_primary
    assert assigned["copy"].status == "bound" and assigned["copy"].is_primary is False
    assert assigned["copy"].evidence.get("role") == "reference"


def test_alt_scenario_does_not_take_the_primary_by_order():
    package = load_catalog()
    label = "Добавочный капитал (без переоценки)"
    assigned = assign_rows(
        [
            _row("stress", label, parent_label="Stress case"),
            _row("base", label, parent_label="Base case"),
        ],
        [],
        package,
        periods={
            "stress": {("axis", "2020"): Decimal(9)},
            "base": {("axis", "2020"): Decimal(1)},
        },
    )
    assert assigned["base"].is_primary
    assert assigned["base"].status == "bound"
    assert assigned["stress"].is_primary is False


def test_received_borrowings_stay_unbound():
    """«Получено займов и кредитов» — заголовок блока, не строка 4310.

    Понятие допускает несколько основных строк. Точная фраза поступления
    «Получение кредитов и займов» по-прежнему привязывается.
    """

    package = load_catalog()
    assert package.resolve("Получено займов и кредитов") is None
    assert package.resolve("Получение кредитов и займов").concept == "financing_inflows"


def test_bare_repayment_phrase_is_not_loan_principal():
    """«Погашение обязательств» не доказывает тело кредита: это может быть лизинг.

    Кредитный контекст остаётся у более узкой фразы. Ненулевая голая строка
    не снимает её.
    """

    package = load_catalog()
    phrase = "Погашение обязательств"
    occupied = {key for label in _fixture_labels() for key in label_keys(label)}
    assert not set(label_keys(phrase)) & occupied
    assert (
        package.resolve(phrase) is None
        or package.resolve(phrase).concept != "principal"
    )
    credit = "Погашение обязательств по привлеченным кредитам"
    assert package.resolve(credit).concept == "principal"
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
    assert assigned["generic"].concept != "principal"
    assert assigned["generic"].is_primary is False
    assert assigned["specific"].concept == "principal"
    assert assigned["specific"].status == "bound" and assigned["specific"].is_primary


def test_numbered_balance_totals_beat_a_blank_heading_and_a_neighbor_statement():
    """Итог с числом остаётся источником. Пустой заголовок и соседний отчёт — нет.

    «Оборотные активы» и «Обязательства краткосрочные» — итоговые строки,
    когда на них есть число. Та же подпись без чисел — заголовок раздела.
    Та же подпись на ОФР или ОДДС не забирает привязку с баланса.
    """

    package = load_catalog()
    rows = [
        _row("assets", "Оборотные активы", sheet="Баланс"),
        _row("assets_heading", "Оборотные активы", sheet="Баланс"),
        _row("assets_neighbor", "Оборотные активы", sheet="ОФР"),
        _row("stock", "Запасы", sheet="Баланс"),
        _row("debt", "Обязательства краткосрочные", sheet="Баланс"),
        _row("debt_heading", "Обязательства краткосрочные", sheet="Баланс"),
        _row("debt_neighbor", "Обязательства краткосрочные", sheet="ОДДС"),
    ]
    assigned = assign_rows(
        rows,
        [],
        package,
        roles=load_sheet_roles(),
        periods={
            "assets": {("ax", "2017"): Decimal(60)},
            "assets_neighbor": {("ax", "2017"): Decimal(1)},
            "stock": {("ax", "2017"): Decimal(30)},
            "debt": {("ax", "2017"): Decimal(25)},
            "debt_neighbor": {("ax", "2017"): Decimal(2)},
        },
    )
    assert assigned["assets"].concept == "current_assets_total"
    assert assigned["assets"].status == "bound" and assigned["assets"].is_primary
    assert assigned["assets_heading"].is_primary is False
    assert assigned["assets_heading"].concept is None
    assert assigned["assets_neighbor"].is_primary is False
    assert assigned["stock"].concept == "inventory" and assigned["stock"].is_primary
    assert assigned["debt"].concept == "current_liabilities_total"
    assert assigned["debt"].status == "bound" and assigned["debt"].is_primary
    assert assigned["debt_heading"].is_primary is False
    assert assigned["debt_heading"].concept is None
    assert assigned["debt_neighbor"].is_primary is False


def test_heading_and_assumption_sheet_are_not_a_line():
    package = load_catalog()
    roles = SheetRoles(
        statement=("Баланс",),
        outputs=("Outputs",),
        assumptions=("Inputs", "Предпосылки"),
    )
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
    # «Объём» не заголовок блока и без чисел. Имя листа Inputs_base её не снимает.
    assert assigned["driver"].status == "unknown"
    assert assigned["driver"].concept is None
    assert assigned["named"].status == "unknown"
    assert assigned["line"].concept == "revenue"
    assert assigned["line"].status == "bound"


def test_numeric_line_on_an_assumption_sheet_stays_a_line():
    """Число, формула или период не дают снять строку по имени листа предпосылок."""

    package = load_catalog()
    roles = SheetRoles(
        statement=("Баланс",), outputs=("Outputs",), assumptions=("Inputs",)
    )
    rows = [
        _row("capex", "CAPEX", sheet="Inputs_base", has_formula=True),
        _row("cfads", "CFADS", sheet="Inputs_base"),
    ]
    assigned = assign_rows(
        rows,
        [],
        package,
        roles=roles,
        periods={"cfads": {("axis", "2020"): Decimal(4)}},
    )
    assert assigned["capex"].status != "not_applicable"
    assert assigned["cfads"].status != "not_applicable"
    assert assigned["cfads"].concept == "cfads"


def test_assumption_sheet_does_not_hide_the_row_from_model_candidates():
    package = load_catalog()
    roles = SheetRoles(
        statement=("Баланс",), outputs=("Outputs",), assumptions=("Inputs",)
    )
    evidence = {
        "driver": RowEvidence(
            candidates=(
                Candidate("capex", recall_cos=0.92, rerank_rank=1, rerank_gap=0.6),
            )
        )
    }
    assigned = assign_rows(
        [_row("driver", "Объём", sheet="Inputs_base")],
        [],
        package,
        roles=roles,
        evidence=evidence,
        periods={"driver": {("axis", "2020"): Decimal(8)}},
    )
    assert assigned["driver"].status == "bound"
    assert assigned["driver"].concept == "capex"


def test_known_line_code_binds_without_the_page_mark():
    """Однозначный код глоссария в поле line_code работает и числом, и строкой."""

    package = load_catalog()
    expected = {
        "1170": "financial_investments_lt",
        "1240": "financial_investments_st",
        "4124": "cash_taxes",
        "4311": "financing_inflows",
    }
    for digits, concept in expected.items():
        for raw in (digits, int(digits)):
            item = assign_rows(
                [_row(f"{digits}-{raw}", "Прочая строка", line_code=raw)], [], package
            )
            got = item[f"{digits}-{raw}"]
            assert got.concept == concept, (raw, got.concept)
            assert got.status == "bound"
            assert len(package.concepts_for_code(digits)) == 1


def test_unknown_line_code_does_not_bind():
    package = load_catalog()
    item = assign_rows([_row("bare", "Прочая строка", line_code="9999")], [], package)[
        "bare"
    ]
    assert item.concept is None
    assert item.status == "unknown"
    assert package.concepts_for_code("9999") == ()


def test_ambiguous_line_code_does_not_choose_a_concept():
    package = load_catalog()
    ambiguous = dict(package._ambiguous)
    ambiguous["7771"] = (
        LabelHit("financial_investments_lt", "alt", "7771"),
        LabelHit("financial_investments_st", "alt", "7771"),
    )
    shared = replace_package(package, ambiguous)
    item = assign_rows([_row("bare", "Прочая строка", line_code=7771)], [], shared)[
        "bare"
    ]
    assert item.concept is None
    assert item.status == "ambiguous"
    assert set(shared.concepts_for_code("7771")) == {
        "financial_investments_lt",
        "financial_investments_st",
    }


def replace_package(package, ambiguous):
    from dataclasses import replace

    return replace(package, _ambiguous=ambiguous)


def test_open_books_keep_glossary_hits_on_real_rows():
    """Новые коды проверяются на строках открытых фикстур. Клиентские подписи в тест не копируются."""

    package = load_catalog()
    root = Path(__file__).resolve().parents[1] / "fixtures" / "builder"
    coded = {
        code
        for code in ("1170", "1240", "4124", "4311")
        if package.concepts_for_code(code)
    }
    assert coded == {"1170", "1240", "4124", "4311"}
    owners = {package.concepts_for_code(code)[0] for code in coded}
    scanned = 0
    for path in sorted(root.glob("*/context.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        for row in _fact_rows(document):
            scanned += 1
            hit = package.resolve(str(row.get("label") or ""))
            if hit is None or hit.concept not in owners:
                continue
            assigned = assign_rows(
                [
                    _row(
                        row["row_key"],
                        row["label"],
                        sheet=row.get("sheet") or "Statement",
                    )
                ],
                [],
                package,
            )
            got = assigned[row["row_key"]]
            assert got.concept == hit.concept
            assert got.status != "not_applicable"
    assert scanned > 0


def _fact_rows(document: dict):
    for block in document.get("blocks") or []:
        for row in block.get("rows") or []:
            if row.get("kind") == "fact" and row.get("label") and row.get("row_key"):
                yield row
