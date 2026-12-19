"""bank lease."""

from __future__ import annotations

import json
from decimal import Decimal

from finance_analysis.domain.calculation.coverage.covenant.profile import (
    denominator_error,
)
from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    grain_months,
)
from finance_analysis.domain.mapping import marked_line_code
from finance_analysis.domain.model_types import (
    Composed,
    Side,
)
from finance_analysis.domain.periods import basis_of


def _icr_mode(profile: dict | None) -> str | None:
    raw = (profile or {}).get("icr_definition")
    if not isinstance(raw, dict):
        return None
    mode = raw.get("lease_mode")
    return mode if isinstance(mode, str) else None


def _ask(metric: str, subject: str, reason: str) -> dict:
    return {
        "metric": metric,
        "rows": [],
        "needs_input": [{"kind": "concept", "reason": reason, "subject": subject}],
        "warnings": [],
        "status": "needs_input",
        "missing_inputs": [subject],
    }


def _sign_name(value: Decimal) -> str:
    if value > 0:
        return "positive"
    if value < 0:
        return "negative"
    return "zero"


def _evidence_of(row: dict) -> dict:
    evidence = row.get("evidence")
    if isinstance(evidence, dict):
        return evidence
    raw = row.get("evidence_json")
    if isinstance(raw, str) and raw:
        try:
            loaded = json.loads(raw)
        except json.JSONDecodeError:
            loaded = {}
        if isinstance(loaded, dict):
            return loaded
    return {}


def _lease_scope(row: dict) -> str:
    scope = _evidence_of(row).get("lease_scope")
    return scope.strip() if isinstance(scope, str) else ""


def _finance_confirmed(profile: dict | None) -> bool:
    raw = (profile or {}).get("icr_definition")
    return isinstance(raw, dict) and raw.get("finance_costs_confirmed") is True


def _denominator(profile: dict | None) -> dict | None:
    raw = (profile or {}).get("icr_definition")
    if not isinstance(raw, dict):
        return None
    item = raw.get("denominator")
    return item if isinstance(item, dict) else None


def _require_interest_expense(
    profile, primaries, periods, binding_name: str
) -> dict | None:
    """Режим in_interest без состава знаменателя число не выпускает.

    Процентный расход, капитализированные затраты и уплаченные проценты — три разных
    знаменателя. Полный лизинговый платёж сюда не подставляется.
    """

    evidence = _denominator(profile)
    if evidence is None or denominator_error(evidence):
        return _ask("icr", "denominator_evidence", "missing")
    method = evidence.get("method")
    if method == "capitalised":
        return _ask("icr", "capitalised", "capitalised")
    if method == "interest_paid":
        return _ask("icr", "interest_paid", "interest_paid")
    if method != "interest_expense":
        return _ask("icr", "denominator_method", "missing")
    if evidence.get("binding") != binding_name or binding_name not in primaries:
        return _ask("icr", "denominator_evidence", "binding")
    axis = str(evidence.get("axis") or "").strip()
    period = str(evidence.get("period") or "").strip()
    if axis == "each":
        if period != "each":
            return _ask("icr", "denominator_evidence", "axis")
        return None
    pairs = {(item.get("axis_id"), item.get("period_id")) for item in periods}
    if axis not in {item[0] for item in pairs}:
        return _ask("icr", "denominator_evidence", "axis")
    if period != "each" and (axis, period) not in pairs:
        return _ask("icr", "denominator_evidence", "period")
    return None


def _unconfirmed_proxy() -> dict:
    warning = {"code": "finance_cost_proxy", "params": {"concept": "finance_costs"}}
    return {
        "metric": "icr",
        "rows": [],
        "needs_input": [],
        "warnings": [warning],
        "status": "not_computed",
        "message": "состав финансовых расходов не подтверждён",
    }


def _bank_formula(
    primaries: dict, mode: str, profile: dict | None
) -> tuple[Composed | None, list[dict], dict | None]:
    """Знаменатель по режиму аренды. EBIT в формулу не входит. Подписи строки не вычитаются."""

    warnings: list[dict] = []
    if "interest" in primaries:
        plus = ["interest"]
    elif "finance_costs" in primaries:
        if not _finance_confirmed(profile):
            return None, [], _unconfirmed_proxy()
        plus = ["finance_costs"]
        warnings.append(
            {"code": "finance_cost_proxy", "params": {"concept": "finance_costs"}}
        )
        minus: list[str] = []
        if mode == "in_interest" and "lease_interest" in primaries:
            warnings.append(
                {
                    "code": "lease_interest_double_count",
                    "params": {"concept": "lease_interest"},
                }
            )
        if mode == "add_interest":
            extra_plus, extra_minus, problem = _lease_terms(primaries)
            if problem:
                return None, [], problem
            plus = [*plus, *extra_plus]
            minus = extra_minus
        return (
            Composed(Side(("ebitda",), ()), Side(tuple(plus), tuple(minus)), "LTM"),
            warnings,
            None,
        )
    else:
        return None, [], _ask("icr", "interest", "concept_unknown")
    minus = []
    if mode == "in_interest" and "lease_interest" in primaries:
        warnings.append(
            {
                "code": "lease_interest_double_count",
                "params": {"concept": "lease_interest"},
            }
        )
    if mode == "add_interest":
        extra_plus, extra_minus, problem = _lease_terms(primaries)
        if problem:
            return None, [], problem
        plus = [*plus, *extra_plus]
        minus = extra_minus
    return (
        Composed(Side(("ebitda",), ()), Side(tuple(plus), tuple(minus)), "LTM"),
        warnings,
        None,
    )


def _lease_terms(primaries: dict) -> tuple[list[str], list[str], dict | None]:
    if "lease_interest" in primaries:
        return ["lease_interest"], [], None
    payments = primaries.get("lease_payments")
    principal = primaries.get("lease_principal")
    if payments is not None and principal is not None:
        scope = _lease_scope(payments)
        if not scope or scope != _lease_scope(principal):
            return [], [], _ask("icr", "lease_scope", "scope_mismatch")
        return ["lease_payments"], ["lease_principal"], None
    return [], [], _ask("icr", "lease_interest", "concept_unknown")


_STATEMENT = frozenset({"ras", "ifrs"})


_RAS_INTEREST = frozenset({"ф.2 (2330)", "ф.2 (070)"})


_LEASE_STANDARD = {
    "ifrs16": "ifrs16",
    "ifrs_16": "ifrs16",
    "fsbu25": "fsbu25",
    "fsbu_25": "fsbu25",
    "operating": "operating",
}


_CAPITAL_LEASE = frozenset({"ifrs16", "fsbu25"})


_VALUE_BASIS = frozenset({"period", "ytd", "annual"})


_DEPRECIATION_MISSING = (
    "Коэффициент не посчитан: нет амортизации из пояснений за тот же период. "
    "Строка EBITDA из модели сюда не подставляется."
)


_STATEMENT_LINE_MISSING = (
    "Коэффициент не посчитан: нет строки прибыли отчётности для выбранной методики расчёта EBITDA. "
    "Строка EBITDA из модели сюда не подставляется."
)


_BASIS_MISMATCH = (
    "Коэффициент не посчитан: база EBITDA не совпадает с базой знаменателя. "
    "РСБУ ждёт строку 2330 или 070, МСФО — финансовые расходы или проценты без этих кодов."
)


_LEASE_DOUBLE = (
    "Коэффициент не посчитан: методика EBITDA по IFRS 16 или ФСБУ 25 не сочетается с режимом add_interest. "
    "Проценты по аренде уже входят в знаменатель."
)


_DEP_PERIOD = "Амортизация пояснений другого зерна. Годовое значение на квартальный LTM не раскладывается."


_ROU_MIXED = (
    "Коэффициент не посчитан: амортизация пояснений включает право пользования, "
    "а отделить эту часть нельзя. В EBITDA по РСБУ она не входит."
)


_ROU_UNKNOWN = (
    "Коэффициент не посчитан: для МСФО не подтверждено, входит ли амортизация права пользования "
    "в сумму пояснений. Нужна строка depreciation_rou или пометка includes_rou."
)


_ROU_MARK = "Коэффициент не посчитан: пометка includes_rou должна быть да или нет и с источником подтверждения."


_DEP_BASIS = (
    "Коэффициент не посчитан: у амортизации нет подтверждённой базы суммы "
    "(value_basis: period, ytd или annual). Зерно периода книги её не заменяет."
)


_INTERNAL_ICR_NOTE = (
    "Внутренний профиль icr.bank. Не ICR по Указанию Банка России № 6960-У. "
    "Числитель — утверждённая формула этого профиля, не универсальная EBITDA по РСБУ."
)


def _held(reason: str, message: str) -> dict:
    return {
        "metric": "icr",
        "rows": [],
        "needs_input": [],
        "missing_inputs": [],
        "warnings": [{"code": reason, "params": {"message": message}}],
        "status": "not_computed",
        "reason": reason,
        "message": message,
    }


def _form_code(row: dict) -> str | None:
    raw = row.get("line_code")
    if not isinstance(raw, str) or not raw:
        raw = _evidence_of(row).get("line_code")
    return marked_line_code(raw)


def _basis_conflict(kind: str, denominator: str, primaries: dict) -> bool:
    """РСБУ — строка 2330 или 070. МСФО — финансовые расходы или проценты без этих кодов."""

    ras_line = _form_code(primaries[denominator]) in _RAS_INTEREST
    if kind == "ras":
        return denominator != "interest" or not ras_line
    return not (
        denominator == "finance_costs" or (denominator == "interest" and not ras_line)
    )


def _standard_token(profile: dict | None) -> str | None:
    """Стандарт учёта аренды. База отчётности — это ebitda_definition, не это поле."""

    evidence = _denominator(profile) or {}
    raw = evidence.get("standard")
    if not isinstance(raw, str):
        return None
    token = "".join(raw.casefold().replace("ё", "е").split()).replace("-", "_")
    token = token.replace("фсбу", "fsbu")
    return _LEASE_STANDARD.get(token)


def _lease_double_counts(mode: str, profile: dict | None) -> bool:
    """IFRS 16 и ФСБУ 25 уже держат проценты аренды в знаменателе. add_interest задваивает их."""

    if mode != "add_interest":
        return False
    return _standard_token(profile) in _CAPITAL_LEASE


def _reported_grains(facts: list[dict], row: dict, periods: list[dict]) -> set[int]:
    row_key = row.get("row_key")
    present = {
        (fact.get("axis_id"), fact.get("period_id"))
        for fact in facts
        if fact.get("row_key") == row_key
        and fact.get("normalized_value") not in (None, "")
    }
    grains: set[int] = set()
    for item in periods:
        if (item.get("axis_id"), item.get("period_id")) not in present:
            continue
        months = grain_months(item.get("grain"))
        if months is not None:
            grains.add(months)
    return grains


def _include_rou(profile: dict | None) -> bool:
    raw = (profile or {}).get("icr_definition")
    return isinstance(raw, dict) and raw.get("include_rou_depreciation") is True


def _notes_include_rou(row: dict) -> bool | None:
    """True, False или None, если пометка есть, но она не bool или без источника."""

    evidence = _evidence_of(row)
    if "includes_rou" not in evidence:
        return False
    mark = evidence.get("includes_rou")
    if not isinstance(mark, bool):
        return None
    source = evidence.get("includes_rou_source")
    if mark and (not isinstance(source, str) or not source.strip()):
        return None
    return mark


def _value_basis(row: dict) -> str | None:
    raw = _evidence_of(row).get("value_basis")
    if raw not in _VALUE_BASIS:
        return None
    if raw == "ytd" and basis_of(row)[0] != "ytd":
        return None
    return raw


def _statement_terms(kind: str, primaries: dict, profile: dict | None):
    """Плюс и минус числителя. Право пользования в РСБУ не входит без явного флага.

    Общая строка с пометкой includes_rou для РСБУ годится, только если рядом есть
    отдельная сумма depreciation_rou и её можно вычесть. Иначе отказ.
    МСФО считает, только если право пользования отдельно или итог явно помечен includes_rou.
    """

    profit = "profit_from_sales" if kind == "ras" else "ifrs_operating_profit"
    if profit not in primaries:
        return None, _held("statement_line_missing", _STATEMENT_LINE_MISSING)
    if "depreciation_notes" not in primaries:
        return None, _held("depreciation_missing", _DEPRECIATION_MISSING)
    mixed = _notes_include_rou(primaries["depreciation_notes"])
    if mixed is None:
        return None, _held("includes_rou_invalid", _ROU_MARK)
    separate = "depreciation_rou" in primaries
    allow = _include_rou(profile)
    if kind == "ifrs" and not separate and not mixed:
        return None, _held("depreciation_rou_completeness_unknown", _ROU_UNKNOWN)
    if kind == "ras" and mixed and not allow and not separate:
        return None, _held("depreciation_rou_unseparated", _ROU_MIXED)
    plus = [profit, "depreciation_notes"]
    minus: list[str] = []
    if kind == "ifrs" and separate and not mixed:
        plus.append("depreciation_rou")
    elif kind == "ras" and mixed and not allow:
        minus.append("depreciation_rou")
    elif kind == "ras" and separate and allow and not mixed:
        plus.append("depreciation_rou")
    return (tuple(plus), tuple(minus)), None


def _depreciation_grain_mismatch(grains: set[int], period: dict) -> bool:
    """Год не заполняет квартальный LTM. Чужое зерно не переводится и не делится."""

    months = grain_months(period.get("grain"))
    if months is None or not grains:
        return True
    if months >= 12:
        return not any(grain >= 12 for grain in grains)
    return months not in grains


BASIS_MISMATCH = _BASIS_MISMATCH


CAPITAL_LEASE = _CAPITAL_LEASE


DEPRECIATION_MISSING = _DEPRECIATION_MISSING


DEP_BASIS = _DEP_BASIS


DEP_PERIOD = _DEP_PERIOD


INTERNAL_ICR_NOTE = _INTERNAL_ICR_NOTE


LEASE_DOUBLE = _LEASE_DOUBLE


LEASE_STANDARD = _LEASE_STANDARD


RAS_INTEREST = _RAS_INTEREST


ROU_MARK = _ROU_MARK


ROU_MIXED = _ROU_MIXED


ROU_UNKNOWN = _ROU_UNKNOWN


STATEMENT = _STATEMENT


STATEMENT_LINE_MISSING = _STATEMENT_LINE_MISSING


VALUE_BASIS = _VALUE_BASIS


ask = _ask


bank_formula = _bank_formula


basis_conflict = _basis_conflict


denominator = _denominator


depreciation_grain_mismatch = _depreciation_grain_mismatch


evidence_of = _evidence_of


finance_confirmed = _finance_confirmed


form_code = _form_code


held = _held


icr_mode = _icr_mode


include_rou = _include_rou


lease_double_counts = _lease_double_counts


lease_scope = _lease_scope


lease_terms = _lease_terms


notes_include_rou = _notes_include_rou


reported_grains = _reported_grains


require_interest_expense = _require_interest_expense


sign_name = _sign_name


standard_token = _standard_token


statement_terms = _statement_terms


unconfirmed_proxy = _unconfirmed_proxy


value_basis = _value_basis

__all__ = [
    "BASIS_MISMATCH",
    "CAPITAL_LEASE",
    "DEPRECIATION_MISSING",
    "DEP_BASIS",
    "DEP_PERIOD",
    "INTERNAL_ICR_NOTE",
    "LEASE_DOUBLE",
    "LEASE_STANDARD",
    "RAS_INTEREST",
    "ROU_MARK",
    "ROU_MIXED",
    "ROU_UNKNOWN",
    "STATEMENT",
    "STATEMENT_LINE_MISSING",
    "VALUE_BASIS",
    "ask",
    "bank_formula",
    "basis_conflict",
    "denominator",
    "depreciation_grain_mismatch",
    "evidence_of",
    "finance_confirmed",
    "form_code",
    "held",
    "icr_mode",
    "include_rou",
    "lease_double_counts",
    "lease_scope",
    "lease_terms",
    "notes_include_rou",
    "reported_grains",
    "require_interest_expense",
    "sign_name",
    "standard_token",
    "statement_terms",
    "unconfirmed_proxy",
    "value_basis",
]
