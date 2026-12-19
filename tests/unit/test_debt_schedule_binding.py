"""График долга привязывается по роли строки, без новой метки глоссария."""

from finance_analysis.application.catalog import load_catalog
from finance_analysis.domain.mapping import assign_rows


def _row(key: str, label: str, **extra) -> dict:
    item = {
        "kind": "fact",
        "binding_key": key,
        "row_key": key,
        "label": label,
        "unit": "money",
        "sheet": "Debt",
        "parent_label": "Кредит 1",
    }
    item.update(extra)
    return item


def _assigned(rows: list[dict]):
    return assign_rows(rows, [], load_catalog())


def test_debt_schedule_roles_bind_without_a_glossary_label():
    got = _assigned(
        [
            _row("open", "Начальный остаток"),
            _row("draw", "Привлечение"),
            _row("repay", "Погашение"),
            _row("close", "Конечный остаток"),
        ]
    )
    assert got["open"].concept == "opening_balance"
    assert got["draw"].concept == "financing_inflows"
    assert got["repay"].concept == "principal"
    assert got["close"].concept == "closing_balance"
    assert got["draw"].evidence["schedule_role"] == "draw"
    assert got["repay"].evidence["schedule_role"] == "repayment"
    assert got["open"].evidence["schedule_role"] == "opening"
    assert got["close"].evidence["schedule_role"] == "closing"
    assert got["draw"].is_primary is False
    assert got["draw"].status == "bound"


def test_two_instruments_keep_separate_schedule_bindings():
    got = _assigned(
        [
            _row("open", "Начальный остаток", parent_label="Кредит 1"),
            _row("draw", "Привлечение", parent_label="Кредит 1"),
            _row("repay", "Погашение", parent_label="Кредит 1"),
            _row("close", "Конечный остаток", parent_label="Кредит 1"),
            _row("open2", "Начальный остаток", parent_label="Кредит 2"),
            _row("draw2", "Привлечение", parent_label="Кредит 2"),
            _row("repay2", "Погашение", parent_label="Кредит 2"),
            _row("close2", "Конечный остаток", parent_label="Кредит 2"),
        ]
    )
    for key, role in (
        ("open", "opening"),
        ("draw", "draw"),
        ("repay", "repayment"),
        ("close", "closing"),
        ("open2", "opening"),
        ("draw2", "draw"),
        ("repay2", "repayment"),
        ("close2", "closing"),
    ):
        assert got[key].status == "bound"
        assert got[key].evidence["schedule_role"] == role
        assert got[key].evidence["role"] == "component"


def test_short_balance_and_drawdown_labels_bind_on_a_debt_sheet():
    got = _assigned(
        [
            _row("open", "Остаток на начало", sheet="Debt", parent_label="Блок"),
            _row("draw", "Выборка", sheet="Debt", parent_label="Блок"),
            _row("close", "Остаток на конец", sheet="Debt", parent_label="Блок"),
        ]
    )
    assert got["open"].concept == "opening_balance"
    assert got["draw"].concept == "financing_inflows"
    assert got["draw"].evidence["schedule_role"] == "draw"
    assert got["close"].concept == "closing_balance"


def test_the_same_labels_outside_a_debt_schedule_stay_unknown():
    got = _assigned(
        [
            _row("draw", "Привлечение", sheet="ОПиУ", parent_label="Выручка"),
            _row("repay", "Погашение", sheet="ОПиУ", parent_label="Выручка"),
            _row("open", "Начальный остаток", sheet="ОПиУ", parent_label="Выручка"),
        ]
    )
    assert got["draw"].concept is None
    assert got["repay"].concept is None
    assert got["open"].concept is None


def test_draw_between_balances_binds_even_when_the_parent_is_not_an_instrument():
    got = _assigned(
        [
            _row(
                "open",
                "Остаток на начало периода",
                sheet="Предпосылки",
                parent_label="График 1",
            ),
            _row("draw", "Привлечение", sheet="Предпосылки", parent_label="График 1"),
            _row(
                "close",
                "Остаток на конец периода",
                sheet="Предпосылки",
                parent_label="График 1",
            ),
            _row(
                "open2",
                "Остаток на начало периода",
                sheet="Предпосылки",
                parent_label="График 2",
            ),
            _row("draw2", "Привлечение", sheet="Предпосылки", parent_label="График 2"),
            _row(
                "close2",
                "Остаток на конец периода",
                sheet="Предпосылки",
                parent_label="График 2",
            ),
            _row("loose", "Привлечение", sheet="Предпосылки", parent_label="Прочее"),
        ]
    )
    assert got["open"].concept == "opening_balance"
    assert got["close"].concept == "closing_balance"
    for key in ("draw", "draw2"):
        assert got[key].concept == "financing_inflows"
        assert got[key].status == "bound"
        assert got[key].is_primary is False
        assert got[key].evidence["schedule_role"] == "draw"
    assert got["loose"].concept is None


def test_statement_borrowing_line_is_not_marked_as_a_schedule_draw():
    got = _assigned(
        [
            _row(
                "line",
                "Получение кредитов и займов",
                sheet="ОДДС",
                parent_label="Финансовая деятельность",
            ),
        ]
    )
    assert got["line"].concept == "financing_inflows"
    assert "schedule_role" not in got["line"].evidence


def test_balance_words_inside_a_longer_label_bind_on_a_debt_schedule():
    parent = "Выплата кредитов по кредиторам"
    got = _assigned(
        [
            _row(
                "open",
                "Остаток задолженности по основному кредиту на начало периода",
                parent_label=parent,
            ),
            _row(
                "close",
                "Остаток задолженности по основному кредиту на конец периода",
                parent_label=parent,
            ),
            _row(
                "raw",
                "Остаток сырья на начало периода",
                sheet="ОПиУ",
                parent_label="Запасы",
            ),
            _row(
                "cash",
                "Остаток денежных средств на начало периода",
                parent_label=parent,
            ),
        ]
    )
    assert got["open"].concept == "opening_balance"
    assert got["open"].evidence["schedule_role"] == "opening"
    assert got["open"].status == "bound"
    assert got["close"].concept == "closing_balance"
    assert got["close"].evidence["schedule_role"] == "closing"
    assert got["close"].status == "bound"
    assert got["raw"].concept is None
    assert got["cash"].concept == "cash_opening"
    assert "schedule_role" not in got["cash"].evidence


def test_received_borrowings_bind_as_the_draw_between_balances():
    got = _assigned(
        [
            _row(
                "open",
                "Остаток на начало периода",
                sheet="Предпосылки",
                parent_label="График 1",
            ),
            _row(
                "draw",
                "Получено займов и кредитов",
                sheet="Предпосылки",
                parent_label="График 1",
            ),
            _row(
                "repay",
                "Погашено новых займов и кредитов",
                sheet="Предпосылки",
                parent_label="График 1",
            ),
            _row(
                "close",
                "Остаток на конец периода",
                sheet="Предпосылки",
                parent_label="График 1",
            ),
            _row(
                "open2",
                "Остаток на начало периода",
                sheet="Предпосылки",
                parent_label="График 2",
            ),
            _row(
                "draw2",
                "Получено займов и кредитов",
                sheet="Предпосылки",
                parent_label="График 2",
            ),
            _row(
                "close2",
                "Остаток на конец периода",
                sheet="Предпосылки",
                parent_label="График 2",
            ),
            _row(
                "loose",
                "Получено займов и кредитов",
                sheet="Предпосылки",
                parent_label="Прочее",
            ),
        ]
    )
    for key in ("draw", "draw2"):
        assert got[key].concept == "financing_inflows"
        assert got[key].status == "bound"
        assert got[key].is_primary is False
        assert got[key].evidence["schedule_role"] == "draw"
    assert got["repay"].concept != "financing_inflows"
    assert got["repay"].evidence.get("schedule_role") != "draw"
    assert got["loose"].concept is None


def test_same_parent_in_another_block_does_not_take_the_draw():
    """Общий parent_label не отдаёт привлечение строке другого блока."""

    got = _assigned(
        [
            _row(
                "open",
                "Остаток на начало периода",
                sheet="Предпосылки",
                parent_label="Шапка",
                label_path=["Блок 1"],
            ),
            _row(
                "draw",
                "Получено займов и кредитов",
                sheet="Предпосылки",
                parent_label="Шапка",
                label_path=["Блок 1"],
            ),
            _row(
                "close",
                "Остаток на конец периода",
                sheet="Предпосылки",
                parent_label="Шапка",
                label_path=["Блок 1"],
            ),
            _row(
                "foreign",
                "Получено займов и кредитов",
                sheet="Предпосылки",
                parent_label="Шапка",
                label_path=["Блок 2"],
            ),
            _row(
                "repay",
                "Погашено новых займов и кредитов",
                sheet="Предпосылки",
                parent_label="Шапка",
                label_path=["Блок 1"],
            ),
        ]
    )
    assert got["draw"].concept == "financing_inflows"
    assert got["draw"].status == "bound"
    assert got["draw"].is_primary is False
    assert got["draw"].evidence["schedule_role"] == "draw"
    assert got["foreign"].concept is None
    assert got["repay"].concept != "financing_inflows"
    assert got["repay"].evidence.get("schedule_role") != "draw"


def test_principal_repayment_at_a_floating_rate_stays_repayment():
    """Ставка в подписи не снимает погашение основного долга."""

    got = _assigned(
        [
            _row(
                "open",
                "Остаток на начало периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row("draw", "Привлечение", sheet="Долг", parent_label="Кредит 1"),
            _row(
                "pay",
                "Погашение основного долга по кредиту с плавающей процентной ставкой",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row(
                "close",
                "Остаток на конец периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
        ]
    )
    assert got["pay"].concept == "principal"
    assert got["pay"].status == "bound"
    assert got["pay"].is_primary is False
    assert got["pay"].evidence["schedule_role"] == "repayment"


def test_principal_repayment_without_a_fee_stays_repayment():
    """«Без комиссии» не снимает погашение основного долга."""

    got = _assigned(
        [
            _row(
                "open",
                "Остаток на начало периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row("draw", "Привлечение", sheet="Долг", parent_label="Кредит 1"),
            _row(
                "pay",
                "Погашение основного долга по кредиту без комиссии",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row(
                "close",
                "Остаток на конец периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
        ]
    )
    assert got["pay"].concept == "principal"
    assert got["pay"].status == "bound"
    assert got["pay"].is_primary is False
    assert got["pay"].evidence["schedule_role"] == "repayment"


def test_a_paid_bank_fee_after_without_guarantees_is_not_a_draw():
    """«Без гарантий» не делает оплаченную комиссию чистым привлечением."""

    got = _assigned(
        [
            _row(
                "open",
                "Остаток на начало периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row(
                "draw",
                "Получение кредита без гарантий, обязательная банковская комиссия оплачена",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row("pay", "Погашение", sheet="Долг", parent_label="Кредит 1"),
            _row(
                "close",
                "Остаток на конец периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
        ]
    )
    assert got["draw"].concept != "financing_inflows"
    assert got["draw"].evidence.get("schedule_role") != "draw"


def test_without_collateral_and_a_fee_stays_a_draw():
    """«Без» покрывает и залог, и комиссию, соединённые «и»."""

    got = _assigned(
        [
            _row(
                "open",
                "Остаток на начало периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row(
                "draw",
                "Получение кредита без залога и комиссии",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row("pay", "Погашение", sheet="Долг", parent_label="Кредит 1"),
            _row(
                "close",
                "Остаток на конец периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
        ]
    )
    assert got["draw"].concept == "financing_inflows"
    assert got["draw"].status == "bound"
    assert got["draw"].evidence["schedule_role"] == "draw"


def test_a_fee_included_after_without_collateral_is_not_a_draw():
    """«Без залога» не отменяет «комиссия включена»: это не чистое привлечение."""

    got = _assigned(
        [
            _row(
                "open",
                "Остаток на начало периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row(
                "draw",
                "Получение кредита без залога, банковская комиссия включена",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row("pay", "Погашение", sheet="Долг", parent_label="Кредит 1"),
            _row(
                "close",
                "Остаток на конец периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
        ]
    )
    assert got["draw"].concept != "financing_inflows"
    assert got["draw"].evidence.get("schedule_role") != "draw"


def test_a_loan_received_without_a_bank_fee_stays_a_draw():
    """«Без» доходит до комиссии через «банковской»: это привлечение кредита."""

    got = _assigned(
        [
            _row(
                "open",
                "Остаток на начало периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row(
                "draw",
                "Получение кредита без банковской комиссии",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row("pay", "Погашение", sheet="Долг", parent_label="Кредит 1"),
            _row(
                "close",
                "Остаток на конец периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
        ]
    )
    assert got["draw"].concept == "financing_inflows"
    assert got["draw"].status == "bound"
    assert got["draw"].evidence["schedule_role"] == "draw"


def test_fee_or_penalty_received_is_not_a_draw():
    """Комиссия и штраф не заполняют привлечение. Получение кредитов остаётся им."""

    got = _assigned(
        [
            _row(
                "open",
                "Остаток на начало периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row(
                "fee",
                "Получение комиссии по выданному кредиту",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row(
                "fine",
                "Получение штрафов по выданным займам",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row(
                "draw",
                "Получение кредитов и займов",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row(
                "close",
                "Остаток на конец периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
        ]
    )
    assert got["fee"].concept != "financing_inflows"
    assert got["fee"].evidence.get("schedule_role") != "draw"
    assert got["fine"].concept != "financing_inflows"
    assert got["fine"].evidence.get("schedule_role") != "draw"
    assert got["draw"].concept == "financing_inflows"
    assert got["draw"].status == "bound"


def test_early_repayment_commission_is_not_principal_repayment():
    """Комиссия за досрочное погашение не заполняет погашение тела."""

    got = _assigned(
        [
            _row(
                "open",
                "Остаток на начало периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row("draw", "Привлечение", sheet="Долг", parent_label="Кредит 1"),
            _row(
                "fee",
                "Комиссия за досрочное погашение кредита",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row(
                "close",
                "Остаток на конец периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
        ]
    )
    assert got["fee"].concept != "principal"
    assert got["fee"].evidence.get("schedule_role") != "repayment"


def test_interest_received_on_issued_loans_is_not_a_draw():
    """Получение процентов по выданным займам не становится привлечением тела."""

    got = _assigned(
        [
            _row(
                "open",
                "Остаток на начало периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row(
                "draw",
                "Получение процентов по выданным займам",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row(
                "close",
                "Остаток на конец периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
        ]
    )
    assert got["draw"].concept != "financing_inflows"
    assert got["draw"].evidence.get("schedule_role") != "draw"


def test_interest_repayment_is_not_principal_repayment():
    """«Погашение процентов по банковским кредитам» не становится погашением тела."""

    got = _assigned(
        [
            _row(
                "open",
                "Остаток на начало периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row("draw", "Привлечение", sheet="Долг", parent_label="Кредит 1"),
            _row(
                "pay",
                "Погашение процентов по банковским кредитам",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
            _row(
                "close",
                "Остаток на конец периода",
                sheet="Долг",
                parent_label="Кредит 1",
            ),
        ]
    )
    assert got["pay"].concept != "principal"
    assert got["pay"].evidence.get("schedule_role") != "repayment"


def test_repaid_existing_borrowings_count_as_the_schedule_repayment():
    """«Погашено существующих займов и кредитов» между остатками — погашение графика."""

    got = _assigned(
        [
            _row(
                "open",
                "Остаток на начало периода",
                sheet="Предпосылки",
                parent_label="График 1",
            ),
            _row(
                "repay",
                "Погашено существующих займов и кредитов",
                sheet="Предпосылки",
                parent_label="График 1",
            ),
            _row(
                "close",
                "Остаток на конец периода",
                sheet="Предпосылки",
                parent_label="График 1",
            ),
            _row(
                "loose",
                "Погашено существующих займов и кредитов",
                sheet="ОДДС",
                parent_label="Финансовая деятельность",
            ),
        ]
    )
    assert got["repay"].concept == "principal"
    assert got["repay"].status == "bound"
    assert got["repay"].is_primary is False
    assert got["repay"].evidence["schedule_role"] == "repayment"
    assert got["loose"].evidence.get("schedule_role") != "repayment"


def test_unrelated_row_on_a_debt_sheet_is_not_a_schedule_role():
    got = _assigned([_row("fee", "Комиссия банка")])
    assert got["fee"].evidence.get("schedule_role") is None
