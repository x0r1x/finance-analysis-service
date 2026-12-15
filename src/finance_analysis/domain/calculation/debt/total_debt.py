"""Долг на дату: заемные средства плюс обязательство по аренде.

Частное не считается. Знак потока на запас не вешается. Разбор 76.07 — гипотеза.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation, localcontext
from itertools import product

from finance_analysis.domain.book import parse_decimal_text
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    figure as _figure,
)
from finance_analysis.domain.calculation.evidence.measure import metadata_factor
from finance_analysis.domain.calculation.plan.metric_contract import (
    ConceptDependency,
    ConceptGroup,
    DynamicInputs,
    implements,
)
from finance_analysis.domain.mapping import HUMAN_SOURCES, declared_concept
from finance_analysis.domain.mapping import as_decimal as _decimal
from finance_analysis.domain.mapping import figure_taken as _figure_taken

_STANDARDS = frozenset({"ras", "ifrs", "gaap"})
_METHODOLOGY = {
    "ras": "Долг (РСБУ: ФСБУ 4/2023, ФСБУ 25/2018)",
    "ifrs": "Долг (МСФО: IFRS 16)",
    "gaap": "Долг (US GAAP: ASC 842)",
}
_FORM_CODES = frozenset({"1400", "1410", "1500", "1510", "1520", "510", "610"})
_BOUND = frozenset({"bound", "bound_with_warning"})
# Гипотеза 1С требует все четыре субсчёта. Отсутствующий не заменяется нулём: .2 и .9 тоже обязательны.
_REQUIRED_SUBACCOUNTS = ("1", "2", "5", "9")
_DASH = frozenset({"-", "—", "–", "−"})
# Запас на дату. Нарастающий итог и чужая размерность в этот состав не входят.
_DATED_CONCEPTS = frozenset({
    "borrowings_lt",
    "borrowings_st",
    "borrowings_total",
    "lease_liability",
    "finance_lease_liability",
    "operating_lease_liability",
})
_LEASE_CONCEPTS = frozenset({"lease_liability", "finance_lease_liability", "operating_lease_liability"})
# The proof may use several direct copies, but must finish at an observed value.
_MAX_DISCLOSURE_HOPS = 32
_CURRENCIES = frozenset({"rub", "usd", "eur", "gbp", "cny", "jpy", "chf", "kzt", "byn", "uah"})
_RUB_SCALES = {
    "руб": 1, "рублей": 1, "₽": 1, "ruble": 1, "rur": 1,
    "384": 1_000, "тысруб": 1_000, "тысрублей": 1_000, "тысячрублей": 1_000, "thousand_rub": 1_000,
    "385": 1_000_000, "млнруб": 1_000_000, "млнрублей": 1_000_000, "million_rub": 1_000_000,
    "млрдруб": 1_000_000_000, "млрдрублей": 1_000_000_000,
}
_LEASE_CURRENT_PREFIX = r"non[-‐‑– ]?current"
_LEASE_CURRENT_NOUN = r"(?:lease\s+|financial\s+|operating\s+)*(?:liabilit(?:y|ies)|obligations?|portion)"
_LEASE_CURRENT = re.compile(
    rf"\b(?P<term>{_LEASE_CURRENT_PREFIX}|current)\s+{_LEASE_CURRENT_NOUN}\b",
)
_LEASE_CURRENT_DIVIDER = r"(?:\s+(?:and|or)\s+|\s*[/&,]\s*)"
_LEASE_BOTH_CURRENT = re.compile(
    rf"\b(?:{_LEASE_CURRENT_PREFIX}{_LEASE_CURRENT_DIVIDER}current"
    rf"|current{_LEASE_CURRENT_DIVIDER}{_LEASE_CURRENT_PREFIX})\s+{_LEASE_CURRENT_NOUN}\b",
)
_LEASE_CURRENT_PORTION = re.compile(
    rf"\bcurrent\s+portion\s+of\s+(?:the\s+)?"
    rf"(?:(?:{_LEASE_CURRENT_PREFIX}|long[-‐‑– ]term)\s+)?"
    rf"(?:{_LEASE_CURRENT_NOUN}|(?:lease\s+)?debt|borrowings)\b",
)

_CONFLICT = object()
_UNIT_CONFLICT = object()
_BORROWING_SPLIT = frozenset({"borrowings_lt", "borrowings_st"})
_LEASE_MATURITIES = ("long", "short")
_PERIMETER_ALIASES = {
    "group": "consolidated", "consolidated": "consolidated",
    "separate": "standalone", "individual": "standalone", "standalone": "standalone",
}
_EN_REPORT = (
    r"\s+(?:(?:interim|condensed|unaudited|audited)\s+){0,4}"
    r"(?:(?:financial\s+)?statements?|balance\s+sheets?|accounts)\b"
)
_RU_MODIFIER = r"\s+\(?(?:бухгалтерск|финансов|промежуточн|сокращенн|(?:не)?аудированн)\w+\)?"
# «Балансовый» — прилагательное, не имя отчёта «баланс». Склонения баланса остаются.
_RU_BALANCE = r"баланс(?:ами|ах|ом|ов|а|у|е|ы)?(?!\w)"
_RU_POSITION = rf"(?:{_RU_BALANCE}|отчет\w*\s+о\s+финансовом\s+положении)"
_RU_STATEMENTS = r"отчетност\w*"
_RU_REPORT_NOUN = rf"(?:{_RU_STATEMENTS}|{_RU_POSITION})"
# Квалификатор стоит перед именем отчёта. Между ними могут быть уточнения.
_RU_REPORT = rf"(?:{_RU_MODIFIER}){{0,4}}\s+{_RU_REPORT_NOUN}"
_RU_GROUP_WORD = r"консолидированн\w*"
# Предлог сам по себе не отличает «по МСФО» от «по счёту 66».
_RU_REPORT_UNITS = r"(?:тыс(?:ячах)?|млн|миллионах|млрд|миллиардах|руб(?:лях|лей)?)\b"
_RU_REPORT_DATE = (
    r"(?:(?:(?:на|за|от|по\s+состоянию\s+на)\s+)?"
    r"(?:0?[1-9]|[12]\d|3[01])(?:\.(?:0[1-9]|1[0-2])\.\d{4}"
    r"|\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)(?:\s+\d{4})?)"
    r"|(?:на|за)\s+\d{4})"
    # «31.12.2015 г.» — дата, «01.02.2015.01» может быть номером счёта.
    rf"(?:[^\S\r\n]*(?:г\.?|года?))?[^\S\r\n]*(?=$|[(),;\r\n]|в\s+{_RU_REPORT_UNITS})"
)
_RU_REPORT_NOTE = (
    r"\s*(?:[,;:(]\s*)?(?:"
    rf"{_RU_REPORT_DATE}|(?:в\s+)?{_RU_REPORT_UNITS}"
    r"|на\s+отчетную\s+дату\b|за\s+год\b"
    r"|за\s+\d{1,2}\s+(?:месяц(?:а|ев)?|квартал(?:а|ов)?)\b"
    r"|(?:(?:по|согласно)\s+)?(?:мсфо|рсбу)\b)"
    r"|[^\S\r\n]*[\r\n]\s*(?:приложени|примечани|пояснени)[ея]\b"
)


def _ru_qualified_report(word: str) -> str:
    """После тире учитываем, к какому существительному относится определение."""

    tag = rf"\s*[-‐‑‒–—−,:]\s*{word}\b"
    explicit = rf"{_RU_REPORT_NOUN}(?:\s*\(\s*{word}\s*\)|{tag}\s*$)"
    # «Отдельный» согласуется с «балансом», но не с «приложением».
    # Перенос не разрывает «отдельный балансовый счёт» или «отдельное приложение».
    position = rf"{_RU_POSITION}{tag}(?<=ый)"
    statements = rf"{_RU_STATEMENTS}{tag}(?<=ая)"
    return (
        rf"\b(?:{explicit}|(?:{position}|{statements})(?={_RU_REPORT_NOTE})"
        rf"|{statements}(?=[^\S\r\n]*[\r\n]\s*(?:(?:вне)?балансовый\s+)?счет\b))"
    )


_NEGATION_JOIN = r"\s*(?:[-‐‑‒–—−]\s*)?"
_EN_NEGATED_GROUP = rf"(?:non{_NEGATION_JOIN}consolidated|unconsolidated)"
_RU_NEGATED_GROUP = rf"не{_NEGATION_JOIN}консолидированн\w*"
_RU_SEPARATE_WORD = rf"(?:отдельн\w+|индивидуальн\w+|{_RU_NEGATED_GROUP})"
_NEGATED_GROUP = re.compile(rf"\b(?:{_EN_NEGATED_GROUP}|{_RU_NEGATED_GROUP})\b")
_GROUP_REPORT = re.compile(
    rf"(?:^consolidated$"
    rf"|\bconsolidated{_EN_REPORT}"
    rf"|\b{_RU_GROUP_WORD}{_RU_REPORT}"
    rf"|{_ru_qualified_report(_RU_GROUP_WORD)})"
)
_SEPARATE_REPORT = re.compile(
    rf"(?:^(?:standalone|separate|{_EN_NEGATED_GROUP}|{_RU_NEGATED_GROUP})$"
    rf"|\b(?:standalone|separate|individual|{_EN_NEGATED_GROUP}){_EN_REPORT}"
    rf"|\b{_RU_SEPARATE_WORD}{_RU_REPORT}"
    rf"|{_ru_qualified_report(_RU_SEPARATE_WORD)})"
)
_EXPLICIT_MARKERS = frozenset({"actual", "plan", "estimate"})
_LEASE_EXCLUDED_PORTION = re.compile(
    r"(?:"
    r"\bexcluding\s+current\s+portion\b(?!\s+of\b)"
    r"|за\s+вычетом\s+(?:текущ\w+|краткосрочн\w+)\s+част\w+"
    r")"
)
# «excluding current portion of …» тоже исключает текущую часть, даже когда
# слова long-term стоят только внутри вырезанной фразы.
_LEASE_EXCLUDES_CURRENT = re.compile(
    r"(?:"
    r"\bexcluding\s+(?:the\s+)?current\s+portion\b"
    r"|\bnot\s+including\s+(?:the\s+)?current\s+portion\b"
    r"|за\s+вычетом\s+(?:текущ\w+|краткосрочн\w+)\s+част\w+"
    r")"
)
# После снятия срока и слов «аренда/долг» остаётся предмет строки.
_LEASE_SUBJECT_NOISE = re.compile(
    r"(?:"
    r"\bnot\s+including\b"
    r"|\bof\s+which\b"
    r"|\b(?:including|excluding|o/w)\b"
    r"|\bcurrent\s+portion\b"
    r"|\b(?:long|short)[-‐‑– ]term\b"
    r"|\bnon[-‐‑– ]?current\b"
    r"|\b(?:total|итого|всего|current|the|and|for|of|a)\b"
    r"|\b(?:lease|debt|liabilit(?:y|ies)|obligations?)\b"
    r"|долгосроч\w*|краткосроч\w*|текущ\w*|част\w*"
    r"|обязательств\w*|аренд\w*"
    r"|за\s+вычетом|в\s+том\s+числе|из\s+них|включая"
    r")"
)
_RU_LEASE_PORTION = re.compile(
    r"\b(?P<term>краткосрочн\w*|текущ\w*|долгосрочн\w*)\s+част\w+"
    r"(?:\s+(?:долгосрочн\w+|краткосрочн\w+))?"
    r"(?:\s+обязательств\w+)?"
    r"(?:\s+по\s+аренд\w+)?"
)
# Вводные слова и тире перед названием части не задают её срок и не снимают его.
_LEASE_INTRO = re.compile(
    r"^(?:"
    r"[-‐‑‒–—−]\s*"
    r"|включая\s*:?\s*"
    r"|из\s+них\s*:?\s*"
    r"|в\s+том\s+числе\s*:?\s*"
    r"|в\s+т\.\s*ч\.\s*"
    r"|including\s*:?\s*"
    r"|of\s+which\s*:?\s*"
    r"|o/w\s*"
    r")"
)
# Оба прилагательных относятся к имени отчёта, а не к приложению в том же заголовке.
_EN_SCOPE_WORD = rf"(?:{_EN_NEGATED_GROUP}|consolidated|standalone|separate|individual)"
_RU_SCOPE_WORD = rf"(?:{_RU_NEGATED_GROUP}|{_RU_GROUP_WORD}|отдельн\w+|индивидуальн\w*)"
_MIXED_REPORT = re.compile(
    rf"\b(?:{_EN_SCOPE_WORD}(?:\s+(?:and|or)\s+{_EN_SCOPE_WORD})+{_EN_REPORT}"
    rf"|{_RU_SCOPE_WORD}(?:\s+(?:и|или)\s+{_RU_SCOPE_WORD})+{_RU_REPORT})"
)
_SCOPE_WORD = re.compile(rf"{_EN_SCOPE_WORD}|{_RU_SCOPE_WORD}")


def debt_standard_error(value) -> str | None:
    if isinstance(value, str) and value in _STANDARDS:
        return None
    return "debt_standard: ras, ifrs или gaap"


def debt_standard(profile: dict | None) -> str:
    """Пустой профиль считает РСБУ. Язык подписи стандарт не выбирает."""

    raw = (profile or {}).get("debt_standard")
    if raw in (None, ""):
        return "ras"
    if isinstance(raw, str) and raw in _STANDARDS:
        return raw
    return "invalid"


def operating_lease_flag_error(value) -> str | None:
    if isinstance(value, bool):
        return None
    return "include_operating_lease_liability: true или false"


def include_operating_lease(profile: dict | None) -> bool | None:
    """По умолчанию операционная аренда входит в долг US GAAP. Ветки РСБУ и МСФО флаг не читают."""

    if profile is None or "include_operating_lease_liability" not in profile:
        return True
    raw = profile.get("include_operating_lease_liability")
    if isinstance(raw, bool):
        return raw
    return None


_TOTAL_DEBT_DYNAMIC = DynamicInputs(
    groups=(
        ConceptGroup("заемные", ("borrowings_lt", "borrowings_st", "borrowings_total")),
        ConceptGroup("итоги разделов", ("section_lt_total", "section_st_total")),
        ConceptGroup("аренда", ("lease_liability",)),
    ),
    dependencies=(
        ConceptDependency("standard", "gaap", ("finance_lease_liability",)),
        ConceptDependency("profile", "include_operating_lease_liability", ("operating_lease_liability",)),
    ),
)


@implements(
    "total_debt",
    "total_debt",
    mode="dynamic",
    reason="набор зависит от debt_standard и флага аренды",
    dynamic_inputs=_TOTAL_DEBT_DYNAMIC,
    implementation_version="total_debt@3",
)
def total_debt_result(
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    profile: dict | None = None,
    marker_class: str | None = None,
    plan=None,
) -> dict:
    standard = debt_standard(profile)
    flag = include_operating_lease(profile)
    selected = bindings
    owned: frozenset[str] = frozenset()
    if plan is not None:
        from finance_analysis.domain.calculation.plan.resolved_plan import (
            bindings_for_plan,
        )

        # План хранит основные привязки книги. На дату, где у них нет значения,
        # состав добирается из других строк того же понятия.
        selected = list(bindings_for_plan(bindings, plan))
        owned = _owned_concepts(plan)
    active = _DATED_CONCEPTS - _LEASE_CONCEPTS
    if standard == "gaap":
        active |= {"finance_lease_liability"}
        if flag:
            active |= {"operating_lease_liability"}
    else:
        active |= {"lease_liability"}
    ends = {(item.get("axis_id"), item.get("period_id")): item for item in periods}
    facts = _disclosure_measurements(facts, bindings, ends)
    facts = _note_source_markers(facts, ends)
    disclosures = [fact for fact in facts if fact.get("disclosure_currency")]
    pool = _dated_pool(facts, bindings, ends, owned & active)
    if standard == "invalid" or flag is None:
        return _blocked("debt_standard: ras, ifrs или gaap; include_operating_lease_liability: true или false")
    rows = []
    for period in periods:
        marker = period.get("marker_class")
        if marker_class and marker and marker != marker_class:
            continue
        rows.append(_debt_on_period(
            period, periods, facts, bindings, selected, pool, active, standard, flag, disclosures, ends, plan,
        ))
    if not rows:
        return {"metric": "total_debt", "rows": [], "needs_input": [], "warnings": [], "status": "missing_input"}
    if any(row["status"] == "computed" for row in rows):
        status = "succeeded"
    elif any(row["status"] == "not_computed" for row in rows):
        status = "not_computed"
    else:
        status = "missing_input"
    result = {"metric": "total_debt", "rows": rows, "needs_input": [], "warnings": [], "status": status}
    if status != "succeeded":
        result["message"] = rows[0].get("message")
    return result


def _debt_on_period(
    period, periods, facts, bindings, selected, pool, active, standard, flag, disclosures, ends, plan,
):
    """Один состав на дату. Разные явные фазы входов не сшиваются, даже без маркера оси."""

    markers = _input_markers(period, facts, bindings, ends, active)
    if not markers:
        return _debt_for_period(
            period, periods, facts, selected, pool, active, standard, flag, disclosures, ends, plan,
        )
    results = []
    computed = []
    blocking = False
    for marker in sorted(markers):
        stamped = {**period, "marker_class": marker}
        counts = []
        result = _debt_for_period(
            stamped, periods, facts, selected, pool, active, standard, flag, disclosures, ends, plan,
            complete_counts=counts,
        )
        results.append(result)
        if result["status"] == "computed" and result not in computed:
            computed.append(result)
        blocking = blocking or any(count >= 2 for count in counts)
    return _chosen_lane(period, results, computed, standard, flag, blocking=blocking)


def _debt_for_period(
    period, periods, facts, selected, pool, active, standard, flag, disclosures, ends, plan,
    *, complete_counts=None,
):
    currencies: dict[str, set[str]] = defaultdict(set)
    for fact in disclosures:
        if _on_date(fact, period, ends):
            currencies[fact["row_key"]].add(fact["disclosure_currency"])
    if plan is None:
        by_row, _ends, _pools = pool
        present = [
            (row, amount) for row in selected if declared_concept(row) in active
            and row.get("status") in _BOUND and (amount := _dated_amount(row, period, by_row, ends)) is not None
        ]
        if (
            any(amount is _UNIT_CONFLICT for _, amount in present)
            or not _compatible_units([row for row, _ in present], currencies)
        ):
            return _row(period, None, "not_computed", "unit_unknown", [], standard, flag, [], [], False, {})
        return _one_period(period, periods, facts, selected, standard, flag)
    return _planned_period(
        period, periods, facts, selected, pool, active, standard, flag, currencies,
        complete_counts=complete_counts,
    )


def _chosen_lane(period, results, computed, standard, flag, *, blocking=False):
    """Один полный состав остаётся. Несколько полных — отказ, неполный набор — тоже.

    Фаза с несколькими полными составами закрывает число и на оси без маркера.
    Конфликт строк, в котором ни один состав не собран, полный состав другой фазы не скрывает.
    """

    if blocking or len(computed) > 1:
        reason = "ambiguous_composition"
    elif len(computed) == 1:
        return computed[0]
    elif any(item["reason"] == "ambiguous_composition" for item in results):
        reason = "ambiguous_composition"
    elif any(item["reason"] == "unit_unknown" for item in results):
        reason = "unit_unknown"
    elif results and all(item["reason"] == "no_binding" for item in results):
        return results[0]
    else:
        reason = "missing_component"
    return _row(period, None, "not_computed", reason, [], standard, flag, [], [], False, {})


def _blocked(message: str) -> dict:
    return {
        "metric": "total_debt",
        "rows": [],
        "needs_input": [],
        "warnings": [],
        "status": "not_computed",
        "message": message,
    }


def _one_period(
    period: dict, periods: list[dict], facts: list[dict], bindings: list[dict],
    standard: str, flag: bool, *, historical_lease: bool = False,
) -> dict:
    form = _form_seen(bindings)
    missing: list[str] = []
    inferred: list[str] = []
    anomaly = False
    components: list[dict] = []
    total = Decimal(0)
    conflict = False

    borrowings, borrow_missing, borrow_inferred, borrow_conflict, borrow_anomaly, borrow_parts = _borrowings(
        period, periods, facts, bindings
    )
    missing.extend(borrow_missing)
    inferred.extend(borrow_inferred)
    anomaly = anomaly or borrow_anomaly
    conflict = conflict or borrow_conflict
    components.extend(borrow_parts)
    if borrowings is not None:
        total += borrowings

    lease, lease_missing, lease_anomaly, lease_part = _lease(
        period, periods, facts, bindings, standard, flag, historical=historical_lease,
    )
    missing.extend(lease_missing)
    anomaly = anomaly or lease_anomaly
    if lease_part.get("conflict"):
        conflict = True
    if lease is not None:
        total += lease
    if lease_part.get("parts"):
        components.extend(lease_part["parts"])
    elif lease_part:
        components.append(
            {key: value for key, value in lease_part.items() if key not in {"conflict", "missing_subaccounts"}}
        )

    engaged = form or any(item.get("value") is not None for item in components) or inferred
    if lease_part.get("missing_subaccounts"):
        return _row(period, None, "not_computed", "missing_subaccount", missing, standard, flag, components, inferred, anomaly, lease_part)
    if _mixed_units(components):
        return _row(period, None, "not_computed", "unit_unknown", missing, standard, flag, components, inferred, anomaly, lease_part)
    if conflict:
        return _row(period, None, "not_computed", "source_conflict", missing, standard, flag, components, inferred, anomaly, lease_part)
    if missing and engaged:
        return _row(period, None, "not_computed", "missing_component", missing, standard, flag, components, inferred, anomaly, lease_part)
    if missing:
        return _row(period, None, "missing_input", "no_binding", missing, standard, flag, components, inferred, anomaly, lease_part)
    return _row(period, total, "computed", None, missing, standard, flag, components, inferred, anomaly, lease_part)


def _row(period, value, status, reason, missing, standard, flag, components, inferred, anomaly, lease_part) -> dict:
    item = {
        "metric": "total_debt",
        "period_id": period.get("period_id"),
        "axis_id": period.get("axis_id"),
        "value": value,
        "status": status,
        "reason": reason,
        "missing_inputs": missing,
        "inputs": ["borrowings_lt", "borrowings_st", "lease_liability"],
        "methodology": _METHODOLOGY[standard],
        "standard": standard,
        "components": components,
        "inferred_zero": inferred,
        "sign_anomaly": anomaly,
        "lease_source": lease_part.get("source"),
        "lease_measurement": lease_part.get("measurement"),
    }
    if standard == "gaap":
        item["include_operating_lease_liability"] = flag
    if status != "computed":
        item["message"] = _message(status, reason, missing)
    return item


def _message(status: str, reason: str | None, missing: list[str]) -> str:
    if reason == "source_conflict":
        return "На одну дату квартал и год дают разные числа. Долг не выпущен."
    if reason == "ambiguous_composition":
        return "На одну дату есть несколько равноценных составов долга. Долг не рассчитан."
    if reason == "unit_unknown":
        return "Компоненты долга указаны в несопоставимых единицах."
    if reason == "missing_subaccount":
        return "Нет субсчетов гипотезы 1С: " + ", ".join(missing) + ". Отсутствие в книге не считается нулём."
    if missing:
        return "Не хватает компонента: " + ", ".join(missing)
    return status


def _owned_concepts(plan) -> frozenset[str]:
    controls = tuple(
        item
        for item in (getattr(plan, "execution_control", ()) or ())
        if getattr(item, "binding_key", None) or getattr(item, "row_key", None)
    )
    items = (
        *tuple(getattr(plan, "inputs", ()) or ()),
        *tuple(getattr(plan, "diagnostic", ()) or ()),
        *tuple(getattr(plan, "rejected", ()) or ()),
        *controls,
    )
    return frozenset(item.concept for item in items)


def _scenario(row: dict) -> str:
    """Сценарий из evidence. Пустое значение — базовый, как у выбора маржи."""

    return str(_evidence(row).get("scenario") or "base")


def _basis(row: dict) -> str:
    return str(_evidence(row).get("period_basis") or "period")


def _row_measure(
    row: dict, fact: dict | None = None, *, explicit_currency: bool = False,
) -> tuple[set[str], set[Decimal], bool]:
    """Explicit units must agree; missing metadata is not evidence against money."""

    currencies: set[str] = set()
    scales: set[Decimal] = set()
    valid = True
    for source in (row, row.get("debt_row_metadata") or {}, _evidence(row), fact or {}):
        currency = str(source.get("currency") or "").strip().casefold()
        if currency and not (explicit_currency and source.get("currency_source") == "book_single"):
            currencies.add("rub" if currency == "rur" else currency)
        if source.get("unit_per"):
            valid = False
        unit = re.sub(r"[.\s]+", "", str(source.get("unit") or "").casefold())
        if unit in _CURRENCIES:
            currencies.add(unit)
            scales.add(Decimal(1))
        elif unit in _RUB_SCALES:
            currencies.add("rub")
            scales.add(Decimal(_RUB_SCALES[unit]))
        elif unit not in {"", "money"}:
            valid = False
        scale = metadata_factor(source)
        if scale is not None and scale.is_finite() and scale > 0:
            scales.add(scale)
        elif source.get("scale_factor") not in (None, ""):
            valid = False
    return currencies, scales, valid and len(currencies) < 2 and len(scales) < 2


def _currencies(rows: list[dict]) -> set[str]:
    return {currency for row in rows for currency in _row_measure(row)[0]}


def _compatible_units(rows: list[dict], disclosed: dict[str, set[str]] | None = None) -> bool:
    """Сумма только из денежных остатков одной валюты, включая единицы из dim_row."""

    currencies: set[str] = set()
    for row in rows:
        known, _, valid = _row_measure(row)
        currencies.update(known)
        if disclosed is not None:
            currencies.update(disclosed.get(row.get("row_key"), ()))
        if not valid or len(currencies) > 1:
            return False
    return True


def _disclosure_measurements(facts, bindings, ends):
    """Use the source unit on this observation only, and only for the same debt component."""
    by_row = defaultdict(list)
    resolved_by_row = defaultdict(list)
    for row in bindings:
        concept = declared_concept(row)
        if not concept or row.get("status") not in _BOUND or row.get("stale"):
            continue
        resolved_by_row[row.get("row_key")].append(row)
        if (concept in _DATED_CONCEPTS
                and (_evidence(row).get("role") != "component" or row.get("source") in HUMAN_SOURCES)):
            by_row[row.get("row_key")].append(row)
    disclosures = [
        index for index, fact in enumerate(facts)
        if fact.get("value_source_cell") and fact.get("row_key") in by_row
    ]
    if not disclosures:
        return facts
    targets = {fact["value_source_cell"] for fact in facts if fact.get("value_source_cell")}
    by_cell = defaultdict(list)
    for fact in facts:
        if fact.get("cell_id") in targets:
            by_cell[fact["cell_id"]].append(fact)
    measured = list(facts)
    for index in disclosures:
        measured[index] = _disclosure_measurement(facts[index], by_cell, by_row, resolved_by_row, ends)
    return measured


def _disclosure_source(fact, alias, candidates, by_row, ends):
    date = _period_record(ends, fact) or {
        "axis_id": fact.get("axis_id"),
        "period_id": fact.get("period_id"),
        "period_end": None,
    }
    sources = [source for source in candidates if _on_date(source, date, ends)]
    if len(sources) != 1:
        return None
    source = sources[0]
    rows = by_row.get(source.get("row_key"), ())
    if len(rows) != 1 or source["row_key"] == fact.get("row_key"):
        return None
    row = rows[0]
    if _disclosure_identity_mismatch(row, alias):
        return None
    raw, source_raw = _disclosure_raw(fact), _disclosure_raw(source)
    if raw is None or source_raw is None or not source_raw.is_finite() or not raw.is_finite() or raw != source_raw:
        return None
    return source, row


def _unrelated_disclosure_source(fact, alias, candidates, resolved_by_row, ends) -> bool:
    """Prove that the first source does not identify this debt, not that it is missing."""
    if len(candidates) != 1:
        return False
    source = candidates[0]
    rows = resolved_by_row.get(source.get("row_key"), ())
    if len(rows) != 1 or source.get("row_key") == fact.get("row_key"):
        return False
    row = rows[0]
    own_end = _period_end(ends, fact.get("axis_id"), fact.get("period_id"))
    source_end = _period_end(ends, source.get("axis_id"), source.get("period_id"))
    return (
        (own_end is not None and source_end is not None and own_end != source_end)
        or _disclosure_identity_mismatch(row, alias, definitive=True)
    )


def _disclosure_identity_mismatch(row, alias, *, definitive: bool = False) -> bool:
    """A first source is unrelated only if its mismatch is not caused by missing evidence."""
    concept = declared_concept(row)
    # Base scenario and period basis are effective defaults; explicit
    # diagnostic markers do not prove a different identity.
    dimensions = (
        (concept, declared_concept(alias)),
        (_scenario(row), _scenario(alias)),
        (_basis(row), _basis(alias)),
        *zip(_reporting_scope(row), _reporting_scope(alias), strict=True),
    )
    unknown = {"", "unknown", "ambiguous"}
    if any(a != b and (not definitive or (
        str(a or "").strip().casefold() not in unknown and str(b or "").strip().casefold() not in unknown
    )) for a, b in dimensions):
        return True
    # A reference can represent the same debt as the total. Only an explicit
    # total proves that a known component belongs to a different row identity.
    role, alias_role = _evidence(row).get("role"), _evidence(alias).get("role")
    if ((role == "component") != (alias_role == "component")
            and (not definitive or "total" in (role, alias_role))):
        return True
    if concept not in _LEASE_CONCEPTS:
        return False
    kind, alias_kind = _historical_lease_kind(row), _historical_lease_kind(alias)
    if kind == alias_kind or not definitive:
        return kind != alias_kind
    # The lease parser defaults to "total" without a maturity qualifier.
    if kind == "ambiguous" or alias_kind == "ambiguous":
        return False
    return (kind != "total" or role == "total") and (alias_kind != "total" or alias_role == "total")


def _disclosure_raw(fact):
    for field in ("value_dec", "value_raw", "value"):
        if (value := _decimal(fact.get(field))) is not None:
            return value
    return None


def _raw_for_normalization(fact: dict) -> Decimal | None:
    saved = _disclosure_raw(fact)
    original = parse_decimal_text(fact.get("value_raw"))
    if saved is None or original is None or not saved.is_finite() or not original.is_finite():
        return saved
    if original == saved:
        # No precision was lost; preserve the typed value's published exponent.
        return saved
    # On read from Parquet, value_dec has at most ten fractional digits.
    # Recover additional digits only if the original (including localised
    # decimals) round-trips to that exact typed value.
    with localcontext() as context:
        context.prec = 38
        try:
            return original if original.quantize(Decimal("0.0000000001"), rounding=ROUND_HALF_EVEN) == saved else saved
        except InvalidOperation:
            return saved


def _normalized_amount_agrees(raw, factor, normalized) -> bool:
    if not raw.is_finite() or not normalized.is_finite():
        return False
    # Match decimal128(38,6) storage rounding, not the generic relative tolerance.
    with localcontext() as context:
        context.prec = 38
        try:
            expected = raw * factor
            return normalized == expected or normalized == expected.quantize(
                Decimal("0.000001"), rounding=ROUND_HALF_EVEN,
            )
        except InvalidOperation:
            return False


def _is_raw_fallback(fact, raw, normalized) -> bool:
    supplied = fact.get("normalized_value_supplied")
    return supplied is False or (supplied is None and normalized == raw)


def _verified_disclosure_amount(fact, factor, *, locally_unscaled=False):
    raw = _raw_for_normalization(fact)
    if raw is None or not raw.is_finite():
        return None
    normalized = _decimal(fact.get("normalized_value"))
    factor = factor or Decimal(1)
    # FCB also publishes an identity value for a row with no denomination.
    # It becomes a normalized amount only once this copy proves a factor.
    identity = locally_unscaled and normalized is not None and _normalized_amount_agrees(
        raw, Decimal(1), normalized,
    )
    if (normalized is not None and not identity and not _is_raw_fallback(fact, _disclosure_raw(fact), normalized)
            and not _normalized_amount_agrees(raw, factor, normalized)):
        return None
    if normalized is None and fact.get("normalized_value_supplied") is True:
        return None
    with localcontext() as context:
        context.prec = 38
        return raw * factor


def _disclosure_measurement(fact, by_cell, by_row, resolved_by_row, ends):
    aliases = by_row.get(fact.get("row_key"), ())
    if len(aliases) != 1:
        return fact
    alias = aliases[0]
    currency, local_scales, valid = _row_measure(alias, fact, explicit_currency=True)
    scales = set(local_scales)
    conflict = {**fact, "disclosure_unit_conflict": True}
    if not valid:
        return conflict
    seen = {fact.get("cell_id")}
    proof = [(fact, local_scales)]
    source_scale = None
    amount_unit_proved = False
    source, row = fact, alias
    while target := source.get("value_source_cell"):
        if target in seen or len(proof) > _MAX_DISCLOSURE_HOPS:
            return conflict
        candidates = by_cell.get(target, ())
        edge = _disclosure_source(source, row, candidates, by_row, ends)
        if edge is None:
            if _foreign_phase_candidates(fact, candidates, ends):
                # Формула из другой явной фазы не доказывает единицы этого компонента.
                return fact
            if (len(proof) == 1 and currency and local_scales
                    and _unrelated_disclosure_source(fact, alias, candidates, resolved_by_row, ends)):
                # Do not borrow anything from the unrelated branch. Local
                # evidence must establish currency, multiplier and amount.
                if _verified_disclosure_amount(fact, next(iter(local_scales))) is None:
                    return conflict
                return {**fact, "disclosure_currency": next(iter(currency))}
            # A source pointer can be a legitimate copy of an unrelated Excel
            # value. An inapplicable stand-alone link attests nothing about the
            # debt component. But a partial chain cannot attest a currency;
            # nor may an inapplicable origin justify scaled, unlabelled debt.
            if (len(proof) > 1 or any(item.get("value_source_cell") for item in candidates)
                    or (local_scales and not currency)):
                return conflict
            return fact
        source, row = edge
        seen.add(target)
        known, factors, source_valid = _row_measure(row, source, explicit_currency=True)
        proof.append((source, factors))
        currency.update(known)
        scales.update(factors)
        if not source_valid or len(currency) > 1 or len(scales) > 1:
            return conflict
        if factors:
            source_scale = next(iter(factors))
        amount_unit_proved |= _has_known_amount_unit(row, source)

    if not currency and (scales or len(proof) > 2):
        return conflict
    # The proof belongs to this observation. Do not mutate the row, the other
    # periods of that row, or the original observations used in the citations.
    measured = {**fact, "disclosure_currency": next(iter(currency), None)}
    if not scales and len(proof) == 2:
        return measured
    factor = next(iter(scales), None)
    amount = _verified_disclosure_amount(fact, factor, locally_unscaled=not local_scales)
    if amount is None or any(
        _verified_disclosure_amount(item, factor, locally_unscaled=not local_factors) != amount
        for item, local_factors in proof[1:]
    ):
        return conflict
    if source_scale is None:
        return measured
    if declared_concept(alias) in _LEASE_CONCEPTS:
        # Lease selection has distinct total/maturity/subaccount rules. A copy
        # can attest the currency, but must not enable new lease compositions.
        if amount != 0 and source_scale != 1 and not local_scales:
            return conflict
        return measured
    if _unit_scale(alias) is None and amount_unit_proved:
        return {
            **_measurement_fact(measured, source_scale),
            "normalized_value": amount,
            "disclosure_scale": source_scale,
        }
    # A generic x1 does not make an otherwise unscaled component scaled.
    return measured


def _dated_pool(facts, bindings, ends, owned: frozenset[str]):
    """Факты строки и кандидаты понятий плана. На каждую дату список не перечитывается."""

    by_row = defaultdict(list)
    for fact in facts:
        by_row[fact.get("row_key")].append(fact)
    pools = {}
    for concept in owned & _DATED_CONCEPTS:
        pools[concept] = [
            row for row in bindings
            if declared_concept(row) == concept
            and row.get("status") in _BOUND
            and not row.get("stale")
            and not (
                _evidence(row).get("role") == "component" and row.get("source") not in HUMAN_SOURCES
            )
        ]
    return by_row, ends, pools


def _period_record(ends: dict, axis, period_id=None) -> dict | None:
    """Период по оси. Старый вызов передавал только дату окончания."""

    if period_id is None:
        key = (axis.get("axis_id"), axis.get("period_id"))
    else:
        key = (axis, period_id)
    if key not in ends:
        return None
    found = ends[key]
    if isinstance(found, dict):
        return found
    return {"axis_id": key[0], "period_id": key[1], "period_end": found}


def _period_end(ends: dict, axis, period_id):
    record = _period_record(ends, axis, period_id)
    return None if record is None else record.get("period_end")


def _explicit_marker(period: dict | None) -> str | None:
    if not period:
        return None
    marker = str(period.get("marker_class") or "").strip().casefold()
    return marker if marker in _EXPLICIT_MARKERS else None


def _markers_compatible(left: dict | None, right: dict | None) -> bool:
    one, other = _explicit_marker(left), _explicit_marker(right)
    return one is None or other is None or one == other


def _note_source_markers(facts, ends):
    located: dict[str, set[str]] = defaultdict(set)
    for fact in facts:
        cell = fact.get("cell_id")
        marker = _explicit_marker(_period_record(ends, fact))
        if cell and marker:
            located[cell].add(marker)
    marked = []
    for fact in facts:
        markers = located.get(fact.get("value_source_cell"))
        if markers:
            marked.append({**fact, "source_markers": frozenset(markers)})
        else:
            marked.append(fact)
    return marked


def _foreign_source(fact: dict, period: dict) -> bool:
    """Формула, чей источник лежит в другой явной фазе, в этот состав не входит."""

    markers = fact.get("source_markers")
    target = _explicit_marker(period)
    if not markers or target is None:
        return False
    return any(marker != target for marker in markers)


def _foreign_phase_candidates(fact, candidates, ends) -> bool:
    own = _explicit_marker(_period_record(ends, fact))
    if own is None or not candidates:
        return False
    for source in candidates:
        marker = _explicit_marker(_period_record(ends, source))
        if marker is None or marker == own:
            return False
    return True


def _same_end(fact: dict, period: dict, ends: dict) -> bool:
    fact_period = _period_record(ends, fact)
    end = period.get("period_end")
    if end is None:
        return fact.get("axis_id") == period.get("axis_id") and fact.get("period_id") == period.get("period_id")
    fact_end = None if fact_period is None else fact_period.get("period_end")
    return fact_end == end


def _input_markers(period, facts, bindings, ends, active) -> list[str]:
    """Явные фазы входов одной даты, если их больше одной, а у оси маркера нет."""

    if _explicit_marker(period) is not None:
        return []
    keys = {
        row.get("row_key") for row in bindings
        if declared_concept(row) in active and row.get("status") in _BOUND and not row.get("stale")
    }
    found: list[str] = []
    for fact in facts:
        if fact.get("row_key") not in keys or not _same_end(fact, period, ends):
            continue
        markers = set()
        own = _explicit_marker(_period_record(ends, fact))
        if own:
            markers.add(own)
        for marker in fact.get("source_markers") or ():
            if marker in _EXPLICIT_MARKERS:
                markers.add(marker)
        for marker in markers:
            if marker not in found:
                found.append(marker)
    return found if len(found) > 1 else []


def _on_date(fact: dict, period: dict, ends: dict) -> bool:
    """Та же дата окончания. Явные actual, plan и estimate между собой не смешиваются.

    Неизвестный маркер старого экспорта дату не делит. Ось без маркера фазу не задаёт:
    разные явные фазы её входов разбираются по отдельности.
    """

    return (
        _same_end(fact, period, ends)
        and _markers_compatible(period, _period_record(ends, fact))
        and not _foreign_source(fact, period)
    )


def _dated_amount(row: dict, period: dict, by_row, ends: dict, *, lease_dash: bool = True):
    """Число строки на дату. Прочерк — ноль только у аренды. Пустая ячейка — не ноль.

    Чтение не отмечает ячейку: в расчёт попадёт только выбранный состав.
    """

    found = []
    scale = _unit_scale(row)
    own = by_row.get(row.get("row_key"), ())
    for fact in own:
        if not _on_date(fact, period, ends) or _foreign_source(fact, period):
            continue
        if fact.get("disclosure_unit_conflict"):
            return _UNIT_CONFLICT
        number = _figure_taken(_measurement_fact(fact, scale))[0]
        if number is not None:
            if _invalid_normalized_amount(row, fact):
                return _UNIT_CONFLICT
            found.append(number)
    if len(set(found)) > 1:
        return _CONFLICT
    if found:
        return found[0]
    if not lease_dash or declared_concept(row) not in _LEASE_CONCEPTS:
        return None
    for fact in own:
        if not _on_date(fact, period, ends) or _foreign_source(fact, period):
            continue
        if str(fact.get("display") or "").strip() in _DASH:
            return Decimal(0)
    return None


def _report_headings(row: dict) -> tuple[str, ...]:
    raw = row.get("label_path")
    if isinstance(raw, (list, tuple)) and all(isinstance(part, str) for part in raw):
        return tuple(raw)
    structured = row.get("label_path_json")
    if isinstance(structured, str):
        try:
            raw = json.loads(structured)
        except json.JSONDecodeError:
            raw = None
        if isinstance(raw, list) and all(isinstance(part, str) for part in raw):
            return tuple(raw)
    # В плоской проекции подпись может сама содержать разделитель.
    # Сначала удалить её целиком, и только потом делить путь предков.
    path = str(row.get("label_path_text") or "").rstrip()
    label = str(row.get("label") or "").rstrip()
    if not label or not path.endswith(label):
        return ()
    prefix = path[:-len(label)].rstrip()
    return tuple(prefix[:-1].split("›")) if prefix.endswith("›") else ()


def _scope_kinds(text: str) -> set[str]:
    kinds = set()
    for word in _SCOPE_WORD.findall(text):
        separate = word.startswith((
            "non", "unconsolidated", "standalone", "separate", "individual",
            "не", "отдельн", "индивидуальн",
        ))
        kinds.add("standalone" if separate else "consolidated")
    return kinds


def _heading_scope(heading: str) -> str | None:
    """Периметр одного заголовка. Слово относится к отчёту, а не к приложению."""

    folded = heading.strip().casefold().replace("ё", "е")
    mixed = _MIXED_REPORT.search(folded)
    if mixed is not None and _scope_kinds(mixed.group(0)) == {"consolidated", "standalone"}:
        return "mixed"
    cleaned = _NEGATED_GROUP.sub(" ", folded)
    group = bool(_GROUP_REPORT.search(cleaned))
    separate = bool(_SEPARATE_REPORT.search(folded))
    if group and separate:
        return "mixed"
    if group:
        return "consolidated"
    if separate:
        return "standalone"
    return None


def _reporting_scope(row: dict) -> tuple[str, str]:
    """Явный охват отчётности; произвольное имя листа не является периметром."""

    evidence = _evidence(row)
    perimeter = str(row.get("perimeter") or evidence.get("perimeter") or "").strip().casefold()
    company = str(row.get("company") or evidence.get("company") or "").strip().casefold()
    if perimeter:
        return _PERIMETER_ALIASES.get(perimeter, perimeter), company
    metadata = row.get("debt_row_metadata")
    hierarchy = {**row, **metadata} if metadata else row
    for heading in reversed(_report_headings(hierarchy)):
        kind = _heading_scope(heading)
        if kind:
            return kind, company
    return "", company


def _mixed_scope_heading(row: dict) -> str | None:
    metadata = row.get("debt_row_metadata")
    hierarchy = {**row, **metadata} if metadata else row
    for heading in reversed(_report_headings(hierarchy)):
        if _heading_scope(heading) == "mixed":
            return heading.strip().casefold().replace("ё", "е")
    return None


def _representative_debt_rows(bindings: list[dict], active: frozenset[str]) -> list[dict]:
    """Один представитель на роль; при дублях берётся строка с доказанным охватом."""

    by_concept: dict[str, list[dict]] = defaultdict(list)
    for row in bindings:
        concept = declared_concept(row)
        if concept in active:
            by_concept[concept].append(row)
    reps: list[dict] = []
    for group in by_concept.values():
        if len(group) == 1:
            reps.append(group[0])
            continue
        proven = [row for row in group if _reporting_scope(row)[0] not in ("", "mixed")]
        if len(proven) == 1:
            reps.append(proven[0])
    return reps


def _unproven_mixed_composition_reason(bindings: list[dict], active: frozenset[str]) -> str | None:
    """Смешанный охват не доказывает один отчёт и не склеивает разные смешанные заголовки."""

    reps = _representative_debt_rows(bindings, active)
    if not reps:
        return None
    mixed_heads = {
        heading for row in reps if (heading := _mixed_scope_heading(row)) is not None
        and _reporting_scope(row)[0] == "mixed"
    }
    if len(mixed_heads) > 1:
        return "ambiguous_composition"
    kinds = {kind for row in reps if (kind := _reporting_scope(row)[0])}
    if "mixed" in kinds and kinds - {"mixed"}:
        return "ambiguous_composition"
    if kinds == {"mixed"} and len(reps) >= 2:
        return "ambiguous_composition"
    return None


def _scope_matches(row: dict, scope: tuple[str, str]) -> bool:
    value, company = _reporting_scope(row)
    expected, expected_company = scope
    # Смешанный охват не доказывает периметр и не совместим ни с пустым, ни с другим отчётом.
    if value == "mixed" or expected == "mixed":
        return False
    if value and expected and value != expected:
        return False
    return not (company and expected_company and company != expected_company)


def _planned_period(
    period, periods, facts, planned, pool, active, standard, flag, currencies, *, complete_counts=None,
):
    """Общий итог заимствований проверяется только в ветке его использования."""

    by_row, ends, pools = pool
    if "borrowings_total" in pools or any(declared_concept(row) == "borrowings_total" for row in planned):
        split_pool = by_row, ends, {concept: rows for concept, rows in pools.items() if concept != "borrowings_total"}
        split_rows = [row for row in planned if declared_concept(row) != "borrowings_total"]
        split = _evaluate_compositions(
            period, periods, facts, split_rows, split_pool, active, standard, flag, currencies,
            complete_counts=complete_counts,
        )
        if split["reason"] not in {"missing_component", "no_binding"} or not _BORROWING_SPLIT.issubset(split["missing_inputs"]):
            return split
    return _evaluate_compositions(
        period, periods, facts, planned, pool, active, standard, flag, currencies,
        complete_counts=complete_counts,
    )


def _compatible_lanes(
    period, periods, facts, planned, pool, active, standard, flag, currencies, lanes, *, complete_counts=None,
):
    """Один сценарий и одна основа периода на весь состав.

    Неполный состав — ``missing_component``. Несколько полных несовместимых
    составов — ``ambiguous_composition``. Такой отказ закрывает число и у другой
    группы. Конфликт строк без единого полного состава его не закрывает.
    """

    def refused(reason):
        return _row(period, None, "not_computed", reason, [], standard, flag, [], [], False, {})

    def remember(count):
        if complete_counts is not None:
            complete_counts.append(count)

    results = []
    computed = []
    blocking = False
    for scenario, basis in lanes:
        lane_plan = [
            row for row in planned
            if declared_concept(row) not in active or (_scenario(row), _basis(row)) == (scenario, basis)
        ]
        counts = []
        result = _evaluate_compositions(
            period, periods, facts, lane_plan, pool, active, standard, flag, currencies,
            lane=(scenario, basis), complete_counts=counts,
        )
        results.append(result)
        if result["status"] == "computed" and result not in computed:
            computed.append(result)
        blocking = blocking or any(count >= 2 for count in counts)
    if blocking or len(computed) > 1:
        remember(max(len(computed), 2))
        return refused("ambiguous_composition")
    if len(computed) == 1:
        return computed[0]
    if any(item["reason"] == "ambiguous_composition" for item in results):
        return refused("ambiguous_composition")
    if any(item["reason"] == "unit_unknown" for item in results):
        return refused("unit_unknown")
    if results and all(item["reason"] == "no_binding" for item in results):
        return results[0]
    return refused("missing_component")


def _evaluate_compositions(
    period, periods, facts, planned, pool, active, standard, flag, currencies,
    *, lane=None, complete_counts=None,
):
    """На дату добирается один полный состав, не смесь разных отчётностей.

    Сценарий и основа периода общие для основных и добранных строк. Неполный
    состав — ``missing_component``. Несколько полных несовместимых составов —
    ``ambiguous_composition``.
    """

    if lane is None:
        lanes = []
        for row in planned:
            if declared_concept(row) not in active:
                continue
            item = (_scenario(row), _basis(row))
            if item not in lanes:
                lanes.append(item)
        if len(lanes) > 1:
            return _compatible_lanes(
                period, periods, facts, planned, pool, active, standard, flag, currencies, lanes,
                complete_counts=complete_counts,
            )
        lane = lanes[0] if lanes else ("base", "period")
    scenario, basis = lane

    def refused(reason):
        return _row(period, None, "not_computed", reason, [], standard, flag, [], [], False, {})

    by_row, ends, pools = pool
    taken = {row.get("row_key") for row in planned}
    anchor = []
    invalid = set()
    for row in planned:
        if declared_concept(row) not in active:
            continue
        amount = _dated_amount(row, period, by_row, ends)
        if amount is _UNIT_CONFLICT:
            return refused("unit_unknown")
        if not _compatible_units([row], currencies):
            if amount is not None and row.get("source") in HUMAN_SOURCES:
                return refused("unit_unknown")
            if amount is not None:
                invalid.add(row.get("row_key"))
        elif amount is not None and amount is not _CONFLICT:
            anchor.append(row)
    if not _compatible_units(anchor, currencies):
        return refused("unit_unknown")

    candidates = {}
    require_lease_maturities = False
    for concept in sorted(pools):
        current = [row for row in planned if declared_concept(row) == concept]
        if any(row.get("source") in HUMAN_SOURCES for row in current):
            continue
        measured = [
            (row, amount) for row in current
            if row.get("row_key") not in invalid
            and (amount := _dated_amount(row, period, by_row, ends)) is not None
        ]
        lease = concept == "lease_liability"
        replacing_dash = lease and measured and all(
            _dated_amount(row, period, by_row, ends, lease_dash=False) is None for row, _ in measured
        )
        is_auto_maturity = lease and measured and all(
            _historical_lease_kind(row) in _LEASE_MATURITIES for row, _ in measured
        )
        is_auto_subaccount = lease and measured and all(
            _historical_lease_kind(row) in _REQUIRED_SUBACCOUNTS for row, _ in measured
        )
        if measured and not (is_auto_maturity or is_auto_subaccount or replacing_dash):
            if lease and _conflicting_planned_lease_total(measured, pools[concept], period, by_row, ends, currencies):
                return refused("ambiguous_composition")
            continue
        if is_auto_maturity:
            require_lease_maturities = True
        present = [] if replacing_dash else list(measured)
        for row in pools[concept]:
            if row.get("row_key") in taken or _scenario(row) != scenario or _basis(row) != basis:
                continue
            if replacing_dash and not all(_may_replace_lease_dash(old, row, currencies) for old, _ in measured):
                continue
            amount = _dated_amount(row, period, by_row, ends, lease_dash=not replacing_dash)
            if amount is not None:
                present.append((row, amount))
        if present:
            candidates[concept] = present

    scope_values = []
    mixed_perimeters = False
    # Конфликт закреплённых охватов ещё не значит, что собраны два полных состава.
    conflicted = False
    for index in range(2):
        pinned = {scope[index] for row in anchor if (scope := _reporting_scope(row))[index]}
        available = {
            scope[index] for present in candidates.values() for row, _ in present
            if (scope := _reporting_scope(row))[index]
        }
        if index == 0:
            mixed_perimeters = len(pinned | available) > 1
        if len(pinned) > 1:
            conflicted = True
            scope_values.append(sorted(pinned))
            continue
        scope_values.append(sorted(pinned or available or {""}))

    selected_plan = [row for row in planned if row.get("row_key") not in invalid]
    invalid_concepts = {declared_concept(row) for row in planned if row.get("row_key") in invalid}
    results = []
    computed = []
    for scope in product(*scope_values):
        plan_rows, anchor_rows = selected_plan, anchor
        if conflicted:
            plan_rows = [row for row in selected_plan if _scope_matches(row, scope)]
            anchor_rows = [row for row in anchor if _scope_matches(row, scope)]
        dated = _bindings_for_date(
            plan_rows, candidates, anchor_rows, scope, currencies,
            require_lease_maturities=require_lease_maturities, mixed_perimeters=mixed_perimeters,
        )
        if isinstance(dated, str):
            results.append(refused(dated))
            continue
        selected, historical_lease = dated
        # Книжная привязка без значения на эту дату не доказывает конфликт состава.
        measured = [
            row for row in selected
            if declared_concept(row) in active and _dated_amount(row, period, by_row, ends) is not None
        ]
        if reason := _unproven_mixed_composition_reason(measured, active):
            results.append(refused(reason))
            continue
        result = _one_period(
            period, periods, facts, selected, standard, flag, historical_lease=historical_lease,
        )
        if invalid_concepts.intersection(result["missing_inputs"]):
            result = refused("unit_unknown")
        results.append(result)
        if result["status"] == "computed" and result not in computed:
            computed.append(result)

    def remember(count):
        if complete_counts is not None:
            complete_counts.append(count)

    if len(computed) == 1:
        return computed[0]
    if conflicted or len(computed) > 1 or (len(results) > 1 and any(item != results[0] for item in results[1:])):
        remember(len(computed))
        return refused("ambiguous_composition")
    return results[0]


def _same_lease_disclosure(left: dict, right: dict, currencies) -> bool:
    """Сверяем источники только при сопоставимом охвате, валюте и масштабе."""

    return (
        _reporting_scope(left) == _reporting_scope(right)
        and _currencies([left]) == _currencies([right])
        and _compatible_units([left, right], currencies)
        and _has_explicit_lease_scale(left) == _has_explicit_lease_scale(right)
    )


def _has_explicit_lease_scale(row: dict) -> bool:
    return _unit_scale(row) is not None


def _may_replace_lease_dash(left: dict, right: dict, currencies) -> bool:
    if not _same_lease_disclosure(left, right, currencies):
        return False
    left_sheet = (left.get("debt_row_metadata") or left).get("sheet")
    right_sheet = (right.get("debt_row_metadata") or right).get("sheet")
    if left_sheet and left_sheet == right_sheet:
        return True
    return (
        bool(left_sheet and right_sheet)
        and any(_reporting_scope(left))
        and all(
            any(source.get("currency") for source in (row, row.get("debt_row_metadata") or {}, _evidence(row)))
            for row in (left, right)
        )
        and _has_explicit_lease_scale(left)
        and _has_explicit_lease_scale(right)
    )


def _conflicting_planned_lease_total(measured, pool, period, by_row, ends, currencies) -> bool:
    """Полные сопоставимые раскрытия проверяют итог плана."""

    for primary, amount in measured:
        if amount is _CONFLICT or _historical_lease_kind(primary) != "total":
            continue
        alternatives = []
        for row in pool:
            if (
                _historical_lease_kind(row) not in (*_LEASE_MATURITIES, *_REQUIRED_SUBACCOUNTS)
                or _scenario(row) != _scenario(primary)
                or _basis(row) != _basis(primary)
                or not _same_lease_disclosure(primary, row, currencies)
            ):
                continue
            value = _dated_amount(row, period, by_row, ends, lease_dash=False)
            if value is not None and value is not _UNIT_CONFLICT:
                alternatives.append((row, value))
        if _historical_lease_rows([(primary, amount), *alternatives], currencies) is None:
            return True
    return False


def _bindings_for_date(
    planned, candidates, original_anchor, scope, currencies, *,
    require_lease_maturities=False, mixed_perimeters=False,
):
    """Основная строка с числом и явное закрепление имеют приоритет."""

    chosen = list(planned)
    taken = {row.get("row_key") for row in chosen}
    anchor = list(original_anchor)
    unit_blocked = False
    historical_lease = False
    if mixed_perimeters and any(
        declared_concept(row) in _BORROWING_SPLIT | {"borrowings_total"} and not _reporting_scope(row)[0]
        and row.get("source") not in HUMAN_SOURCES
        for row in original_anchor
    ):
        return "ambiguous_composition"
    for concept, present in candidates.items():
        complete_lease = concept == "lease_liability" and require_lease_maturities
        scoped = [(row, amount) for row, amount in present
                  if (concept == "lease_liability" or row.get("row_key") not in taken)
                  and _scope_matches(row, scope)]
        if mixed_perimeters:
            proven = [(row, amount) for row, amount in scoped if _reporting_scope(row)[0]]
            if scoped and not proven:
                return "ambiguous_composition"
            scoped = proven
        if not scoped:
            continue
        if any(amount is _UNIT_CONFLICT for _, amount in scoped):
            return "unit_unknown"
        fitting = [(row, amount) for row, amount in scoped if _compatible_units([*anchor, row], currencies)]
        if not fitting:
            unit_blocked = True
            continue
        if concept == "lease_liability":
            extra = _historical_lease_rows(fitting, currencies, require_maturities=complete_lease)
            if extra is None:
                return "ambiguous_composition"
            # Пустой общий итог не должен заслонять заполненную разбивку.
            chosen = [row for row in chosen if declared_concept(row) != concept]
            historical_lease = True
        else:
            extra = _equal_disclosures(fitting)
            if extra is None:
                return "ambiguous_composition"
        extra = sorted(extra, key=lambda row: str(row.get("row_key") or ""))
        if not _compatible_units([*anchor, *extra], currencies):
            return "unit_unknown"
        chosen.extend(extra)
        taken.update(row.get("row_key") for row in extra)
        anchor.extend(row for row, amount in fitting if row in extra and amount is not _CONFLICT)
    if unit_blocked:
        return "unit_unknown"
    return chosen, historical_lease


def _equal_disclosures(present):
    if len({amount for _, amount in present}) > 1:
        return None
    return [row for row, _ in present]


def _historical_lease_rows(present, currencies, *, require_maturities=False):
    """Сверить полные раскрытия и взять один состав аренды."""
    grouped = defaultdict(list)
    for row, amount in present:
        grouped[_historical_lease_kind(row)].append((row, amount))

    # Prefer a complete, scale-evidenced disclosure over a fallback with an
    # unknown denomination. Zero totals do not require a multiplier.
    measured = {
        key: [(row, amount) for row, amount in options
              if _has_known_amount_unit(row) or amount == 0]
        for key, options in grouped.items()
    }
    disclosure_keys = (_LEASE_MATURITIES,) if require_maturities else (
        ("total",), _LEASE_MATURITIES, _REQUIRED_SUBACCOUNTS,
    )
    if any(all(measured.get(key) for key in keys) for keys in disclosure_keys):
        grouped = {key: rows for key, rows in measured.items() if rows}

    complete = [
        keys for keys in (("total",), _LEASE_MATURITIES, _REQUIRED_SUBACCOUNTS)
        if all(key in grouped for key in keys)
    ]
    if require_maturities and _LEASE_MATURITIES not in complete:
        return None
    if complete:
        selected = _LEASE_MATURITIES if require_maturities else complete[0]
    elif any(key in grouped for key in _REQUIRED_SUBACCOUNTS):
        # Preserve the missing-subaccount diagnostic when there is no alternative.
        selected = tuple(key for key in _REQUIRED_SUBACCOUNTS if key in grouped)
    else:
        return None

    chosen = [row for key in selected for row, _ in grouped[key]]
    amounts = set()
    for keys in complete or [selected]:
        disclosure = [(row, amount) for key in keys for row, amount in grouped[key]]
        if keys != selected and not _compatible_units([*chosen, *(row for row, _ in disclosure)], currencies):
            continue
        values = [{amount for _, amount in grouped[key]} for key in keys]
        if any(len(items) != 1 or _CONFLICT in items for items in values):
            return None
        pieces = tuple(next(iter(items)) for items in values)
        amounts.add(_lease_subaccount_net(pieces) if keys == _REQUIRED_SUBACCOUNTS else sum(pieces))
    return chosen if len(amounts) == 1 else None


def _lease_subaccount_net(pieces) -> Decimal:
    long, short, deferred, adjustment = pieces
    return long + short - abs(deferred) - abs(adjustment)


def _historical_lease_kind(row: dict) -> str:
    key = _lease_kind(row)
    if key in _REQUIRED_SUBACCOUNTS:
        return key
    metadata = row.get("debt_row_metadata") or {}
    label = str(row.get("label") or metadata.get("label") or "").casefold()
    maturity = _lease_maturity(label)
    if maturity in _LEASE_MATURITIES:
        return maturity
    if _evidence(row).get("role") == "total" or re.search(
        r"\b(?:итог[о]?|всего|total)\b", label,
    ):
        return "total"
    if maturity == "ambiguous":
        return maturity
    hierarchy = {**row, **metadata} if metadata else row
    ancestor = _ancestor_lease_maturity(hierarchy)
    if ancestor in _LEASE_MATURITIES:
        return ancestor
    return "total"


def _without_lease_intro(text: str) -> str:
    current = text.lstrip()
    while True:
        cleared = _LEASE_INTRO.sub("", current, count=1)
        if cleared == current:
            return current
        current = cleared.lstrip()


def _ancestor_lease_maturity(row: dict) -> str | None:
    """Срок аренды по заголовку над строкой, а не по совпадающей подписи."""

    label = str(row.get("label") or "").casefold().strip()
    parent = row.get("parent_label")
    ancestors = _report_headings(row)
    if parent:
        ancestors = (*ancestors, str(parent))
    for heading in reversed(ancestors):
        folded = heading.casefold().strip()
        if not folded or folded == label:
            continue
        maturity = _lease_maturity(folded)
        if maturity in _LEASE_MATURITIES:
            return maturity
        if maturity is None and _LEASE_EXCLUDES_CURRENT.search(folded):
            return "long"
    return None


def _lease_maturity(text: str) -> str | None:
    # «Долгосрочные» в имени исходного обязательства не задают срок части.
    # «За вычетом текущей части» и excluding current portion — вторичные упоминания.
    # Вводный префикс снимаем до срока: иначе фраза части не с начала строки.
    # Фразу части вырезаем только когда она сама классифицировала строку.
    text = _without_lease_intro(text)
    text = _LEASE_EXCLUDED_PORTION.sub(" ", text)
    if _LEASE_BOTH_CURRENT.search(text):
        return "ambiguous"
    portion = _LEASE_CURRENT_PORTION.match(text.lstrip())
    text = _LEASE_CURRENT_PORTION.sub(" ", text)
    text = _without_lease_intro(text)
    russian = _RU_LEASE_PORTION.match(text.lstrip())
    if russian:
        text = _RU_LEASE_PORTION.sub(" ", text)
    portion_long = bool(russian and russian["term"].startswith("долгосроч"))
    liability_terms = {
        "long" if match["term"].startswith("non") else "short"
        for match in _LEASE_CURRENT.finditer(text)
    }
    long = (
        portion_long
        or "long" in liability_terms
        or "долгосроч" in text
        or re.search(r"\blong[-‐‑– ]term\b", text)
    )
    short = (
        bool(portion)
        or bool(russian and not portion_long)
        or "short" in liability_terms
        or "краткосроч" in text
        or re.search(r"\bshort[-‐‑– ]term\b", text)
    )
    if long and short:
        return "ambiguous"
    if long:
        return "long"
    return "short" if short else None


def _borrowings(period, periods, facts, bindings):
    long_rows = _bound(bindings, "borrowings_lt")
    short_rows = _bound(bindings, "borrowings_st")
    total_rows = _bound(bindings, "borrowings_total")
    parts = []
    missing = []
    inferred = []
    conflict = False
    anomaly = False
    amount = Decimal(0)
    found_line = False
    for concept, rows in (("borrowings_lt", long_rows), ("borrowings_st", short_rows)):
        value, problem, flagged, cells, scaled = _stock(period, periods, facts, rows)
        if problem == "conflict":
            conflict = True
        if flagged:
            anomaly = True
        if value is None and not rows:
            zero = _inferred_zero(period, periods, facts, bindings, concept)
            if zero is not None:
                inferred.append(concept)
                parts.append({"role": concept, "value": "0", "source": "inferred_zero", "cells": [], "scaled": False})
                found_line = True
                continue
            missing.append(concept)
            continue
        if value is None:
            missing.append(concept)
            continue
        amount += value
        found_line = True
        parts.append({"role": concept, "value": _text(value), "source": _code(rows), "cells": cells, "scaled": scaled})
    if not found_line and total_rows and "borrowings_lt" in missing and "borrowings_st" in missing:
        value, problem, flagged, cells, scaled = _stock(period, periods, facts, total_rows)
        if problem == "conflict":
            conflict = True
        anomaly = anomaly or flagged
        if value is not None:
            missing = [name for name in missing if name not in {"borrowings_lt", "borrowings_st"}]
            amount += value
            parts.append({"role": "borrowings_total", "value": _text(value), "source": "total", "cells": cells, "granularity": "total", "scaled": scaled})
    return amount if not missing else None, missing, inferred, conflict, anomaly, parts


def _inferred_zero(period, periods, facts, bindings, concept: str):
    total_concept = "section_lt_total" if concept == "borrowings_lt" else "section_st_total"
    marker = "долгосрочные обязательства" if concept == "borrowings_lt" else "краткосрочные обязательства"
    totals = _bound(bindings, total_concept)
    if not totals:
        return None
    total, problem, _flag, _cells, _scaled_amount = _stock(period, periods, facts, totals)
    if total is None or problem:
        return None
    others = Decimal(0)
    seen = False
    for row in bindings:
        if row.get("row_key") in {item.get("row_key") for item in totals}:
            continue
        blob = _label(row)
        if marker not in blob and "раздел iv" not in blob and "раздел v" not in blob:
            continue
        if concept == "borrowings_lt" and "долгосроч" not in blob and "раздел iv" not in blob:
            continue
        if concept == "borrowings_st" and "краткосроч" not in blob and "раздел v" not in blob:
            continue
        value, problem, _flag, _cells, _scaled_amount = _stock(period, periods, facts, [row])
        if value is None or problem:
            return None
        others += value
        seen = True
    if seen and others == total:
        return Decimal(0)
    return None


def _lease(period, periods, facts, bindings, standard: str, flag: bool, *, historical: bool = False):
    if standard == "gaap":
        return _gaap_lease(period, periods, facts, bindings, flag)
    rows = _bound(bindings, "lease_liability")
    if not rows:
        if _confirmed_zero(bindings):
            part = {"role": "lease_liability", "value": "0", "source": "confirmed_zero", "measurement": None, "cells": [], "scaled": False}
            return Decimal(0), [], False, part
        return None, ["lease_liability"], False, {}
    value, measurement, source, anomaly, conflict, cells, missing_subs = _lease_amount(period, periods, facts, rows, historical=historical)
    if missing_subs:
        return None, missing_subs, anomaly, {
            "role": "lease_liability",
            "value": None,
            "source": source,
            "measurement": measurement,
            "cells": cells,
            "scaled": False,
            "missing_subaccounts": missing_subs,
        }
    if conflict:
        return None, [], anomaly, {"role": "lease_liability", "value": None, "source": source, "conflict": True, "cells": cells}
    if value is None:
        return None, ["lease_liability"], anomaly, {}
    part = {
        "role": "lease_liability",
        "value": _text(value),
        "source": source,
        "measurement": measurement,
        "cells": cells,
        "scaled": _scaled(rows),
    }
    return value, [], anomaly, part


def _gaap_lease(period, periods, facts, bindings, flag: bool):
    finance_rows = _bound(bindings, "finance_lease_liability")
    operating_rows = _bound(bindings, "operating_lease_liability")
    finance, fin_problem, fin_flag, fin_cells, _fin_scaled = _stock(period, periods, facts, finance_rows)
    operating, op_problem, op_flag, op_cells, _op_scaled = _stock(period, periods, facts, operating_rows)
    missing = []
    if finance is None:
        missing.append("finance_lease_liability")
    # Выключенная операционная аренда остаётся в разборе и не меняет статус, конфликт и знак.
    if flag and op_problem != "conflict" and operating is None:
        missing.append("operating_lease_liability")
    conflict = fin_problem == "conflict" or (flag and op_problem == "conflict")
    anomaly = fin_flag or (flag and op_flag)
    amount = None
    if not missing and not conflict and finance is not None:
        amount = finance
        if flag and operating is not None:
            amount += operating
    extra = []
    if finance is not None:
        extra.append(
            {
                "role": "finance_lease_liability",
                "value": _text(finance),
                "source": "asc_842",
                "cells": fin_cells,
                "scaled": _scaled(finance_rows),
            }
        )
    if operating_rows:
        extra.append(
            {
                "role": "operating_lease_liability",
                "value": None if operating is None else _text(operating),
                "source": "asc_842",
                "cells": op_cells,
                "included": flag,
                "scaled": _scaled(operating_rows),
            }
        )
    part = {
        "role": "lease_gaap",
        "value": None if amount is None else _text(amount),
        "source": "asc_842",
        "measurement": None,
        "cells": [*fin_cells, *op_cells] if flag else fin_cells,
        "conflict": conflict,
        "parts": extra,
    }
    return amount, missing, anomaly, part


def _lease_amount(period, periods, facts, rows, *, historical: bool = False):
    grouped = defaultdict(list)
    for row in rows:
        key = _historical_lease_kind(row) if historical else _lease_kind(row)
        grouped[key].append(row)
    anomaly = False

    def take(bucket: str):
        if historical:
            value, problem, flagged, cells, _scaled_amount = _stock(period, periods, facts, grouped[bucket])
            if value in (None, Decimal(0)) and problem is None:
                dashes = [
                    dash for row in grouped[bucket]
                    if (dash := _dash_zero([row], period, periods, facts)) is not None
                ]
                if dashes:
                    cells.extend(dash["cell_id"] for dash in dashes if dash.get("cell_id"))
                    return Decimal(0), flagged, cells, False
            return value, flagged, cells, problem == "conflict"
        values = []
        cells = []
        flagged = False
        for row in grouped[bucket]:
            value, problem, flag, row_cells, _scaled_amount = _stock(period, periods, facts, [row])
            if problem == "conflict":
                return None, True, row_cells, True
            if flag:
                flagged = True
            if value is not None:
                values.append(value)
                cells.extend(row_cells)
        if not values:
            return None, flagged, cells, False
        return sum(values, Decimal(0)), flagged, cells, False

    if any(grouped[key] for key in _REQUIRED_SUBACCOUNTS):
        # shortcut: дебет 76.07.5 и 76.07.9 вычитается по модулю, живую книгу сверяет E1.
        # Все четыре субсчёта обязательны. Нет строки или нет числа — не ноль.
        pieces = {}
        cells = []
        conflict = False
        missing = []
        for key in _REQUIRED_SUBACCOUNTS:
            code = f"76.07.{key}"
            if not grouped[key]:
                missing.append(code)
                continue
            value, flagged, row_cells, row_conflict = take(key)
            anomaly = anomaly or flagged
            cells.extend(row_cells)
            if row_conflict:
                conflict = True
                continue
            if value is None:
                dash = _dash_zero(grouped[key], period, periods, facts)
                if dash is not None:
                    value = Decimal(0)
                    if cell := dash.get("cell_id"):
                        cells.append(cell)
            if value is None:
                missing.append(code)
                continue
            pieces[key] = value
        if missing:
            return None, "pv_hypothesis", "76", anomaly, False, cells, missing
        if conflict:
            return None, "pv_hypothesis", "76", anomaly, True, cells, []
        amount = _lease_subaccount_net(pieces[key] for key in _REQUIRED_SUBACCOUNTS)
        return amount, "pv_hypothesis", "76", anomaly, False, cells, []
    if historical and not grouped["total"]:
        long, long_flag, long_cells, long_conflict = take("long")
        short, short_flag, short_cells, short_conflict = take("short")
        value = None if long is None or short is None else long + short
        return value, "as_reported", _lease_source(rows), long_flag or short_flag, long_conflict or short_conflict, long_cells + short_cells, []
    if grouped["total"] and grouped["part"]:
        uncovered = [
            row for row in grouped["part"]
            if not any(_part_of_total(row, total) for total in grouped["total"])
        ]
        if not uncovered:
            value, flagged, cells, row_conflict = take("total")
            return value, "as_reported", _lease_source(rows), anomaly or flagged, row_conflict, cells, []
        saved = grouped["part"]
        grouped["part"] = uncovered
        part_value, part_flag, part_cells, part_conflict = take("part")
        grouped["part"] = saved
        total_value, total_flag, total_cells, total_conflict = take("total")
        conflict = part_conflict or total_conflict
        present = [value for value in (total_value, part_value) if value is not None]
        value = None if conflict or not present else sum(present, Decimal(0))
        return (
            value, "as_reported", _lease_source(rows),
            anomaly or total_flag or part_flag, conflict, total_cells + part_cells, [],
        )
    bucket = "part" if grouped["part"] else "total"
    value, flagged, cells, row_conflict = take(bucket)
    return value, "as_reported", _lease_source(rows), anomaly or flagged, row_conflict, cells, []


def _dash_zero(rows: list[dict], period: dict, periods: list[dict], facts: list[dict]) -> dict | None:
    """Прочерк в существующей ячейке — подтверждённый ноль, не пропуск строки."""

    end = period.get("period_end")
    for row in rows:
        for fact in facts:
            if fact.get("row_key") != row.get("row_key"):
                continue
            if not _same_date(fact, period, periods, end):
                continue
            if _figure(fact) is not None:
                continue
            if str(fact.get("display") or "").strip() in _DASH:
                return fact
    return None


def _lease_hierarchy(row: dict) -> dict:
    metadata = row.get("debt_row_metadata") or {}
    return {**row, **metadata} if metadata else row


def _lease_subject(row: dict) -> str:
    """Предмет аренды без срока и без слов итога. Пустой предмет — та же аренда."""

    text = _LEASE_SUBJECT_NOISE.sub(" ", _label(_lease_hierarchy(row)))
    return " ".join(re.sub(r"[^0-9a-zа-я]+", " ", text).split())


def _lease_path(row: dict) -> tuple[str, ...]:
    hierarchy = _lease_hierarchy(row)
    text = str(hierarchy.get("label_path_text") or "")
    parts = [part.strip().casefold() for part in text.split("›") if part.strip()]
    if parts:
        return tuple(parts)
    label = str(hierarchy.get("label") or "").strip().casefold()
    parent = str(hierarchy.get("parent_label") or "").strip().casefold()
    if parent and label:
        return (parent, label)
    return (label,) if label else ()


def _part_of_total(part: dict, total: dict) -> bool:
    """Часть принадлежит итогу, если предмет тот же или строка лежит под ним."""

    if _lease_subject(part) == _lease_subject(total):
        return True
    part_path = _lease_path(part)
    total_path = _lease_path(total)
    return len(part_path) > len(total_path) and part_path[:len(total_path)] == total_path


def _lease_kind(row: dict) -> str:
    hierarchy = _lease_hierarchy(row)
    text = _label(hierarchy)
    for key, pattern in (("1", r"76\s*\.\s*07\s*\.\s*1"), ("2", r"76\s*\.\s*07\s*\.\s*2"), ("5", r"76\s*\.\s*07\s*\.\s*5"), ("9", r"76\s*\.\s*07\s*\.\s*9")):
        if re.search(pattern, text):
            return key
    if _ancestor_lease_maturity(hierarchy) in _LEASE_MATURITIES:
        return "part"
    if "долгосроч" in text or "краткосроч" in text:
        return "part"
    return "total"


def _lease_source(rows: list[dict]) -> str:
    text = " ".join(_label(row) for row in rows)
    if "76" in text:
        return "76"
    if "8.1" in text or "наличие и движение обязательств" in text:
        return "note_8_1"
    return "balance_line"


def _confirmed_zero(bindings: list[dict]) -> bool:
    text = " ".join(_label(row) for row in bindings)
    note = "4.2" in text and "пользован" in text and "отсутств" in text
    exempt = "пункт 11" in text or "упрощен" in text
    return note and exempt


def _stock(period, periods, facts, rows):
    """Одно число на дату. Одинаковые значения схлопываются, разные — конфликт."""

    if not rows:
        return None, None, False, [], False
    end = period.get("period_end")
    found: list[tuple[Decimal, bool, str]] = []
    known_scale = _any_unit(rows)
    all_measured = True
    for row in rows:
        scale = _unit_scale(row)
        monetary = _compatible_units([row])
        for fact in facts:
            if fact.get("row_key") != row.get("row_key"):
                continue
            if not _same_date(fact, period, periods, end):
                continue
            measured = _measurement_fact(fact, scale)
            number = _figure_taken(measured)[0]
            if number is None:
                continue
            if not monetary or _invalid_normalized_amount(row, fact):
                return None, "unit", False, [], False
            display = str(fact.get("display") or "")
            anomaly = number < 0 or display.strip().startswith(("(", "-"))
            copied_scale = fact.get("disclosure_scale") is not None
            if scale is None and known_scale and not copied_scale:
                return None, "unit", False, [], False
            all_measured &= copied_scale or _has_known_amount_unit(row)
            _figure(measured)
            cell = str(fact.get("cell_id") or "")
            found.append((number, anomaly, cell))
    if not found:
        if known_scale and any(_unit_scale(row) is None for row in rows):
            return None, "unit", False, [], False
        return None, None, False, [], False
    amounts = {item[0] for item in found}
    if len(amounts) > 1:
        return None, "conflict", any(item[1] for item in found), [item[2] for item in found if item[2]], False
    return found[0][0], None, any(item[1] for item in found), [item[2] for item in found if item[2]], all_measured


def _same_date(fact: dict, period: dict, periods: list[dict], end) -> bool:
    own = fact.get("axis_id") == period.get("axis_id") and fact.get("period_id") == period.get("period_id")
    fact_period = None
    for item in periods:
        if item.get("axis_id") == fact.get("axis_id") and item.get("period_id") == fact.get("period_id"):
            fact_period = item
            break
    if end is None:
        same = own
    elif fact_period is not None:
        same = fact_period.get("period_end") == end
    else:
        same = own
    return bool(same) and _markers_compatible(period, fact_period) and not _foreign_source(fact, period)


def _mixed_units(components: list[dict]) -> bool:
    flags = [
        part["scaled"]
        for part in components
        if "scaled" in part and part.get("included", True) is not False
        and part.get("value") is not None and Decimal(part["value"]) != 0
        and part.get("source") not in {"inferred_zero", "confirmed_zero"}
    ]
    return bool(flags) and any(flags) and not all(flags)


def _scaled(rows: list[dict]) -> bool:
    return bool(rows) and all(_has_known_amount_unit(row) for row in rows)


def _has_known_amount_unit(row: dict, fact: dict | None = None) -> bool:
    _, scales, valid = _row_measure(row, fact)
    scale = next(iter(scales)) if valid and scales else None
    if scale is None:
        return False
    if scale != 1:
        return True
    if _explicit_base_money(row):
        return True
    metadata = row.get("debt_row_metadata") or {}
    return any(
        str(source.get("unit") or "").strip().casefold() not in {"", "money"}
        for source in (row, metadata, _evidence(row), fact or {})
    )


def _explicit_base_money(row: dict) -> bool:
    # FCB "unit" means a denomination named in text, not the arithmetic
    # identity used when no scale is known. Do not rely on book-wide currency.
    return any(
        source.get("unit") == "money"
        and str(source.get("currency") or "").strip().casefold() in (_CURRENCIES | {"rur"})
        and source.get("currency_source") != "book_single"
        and source.get("scale") == "unit"
        and (factor := metadata_factor(source)) is not None
        and factor.is_finite()
        and factor == 1
        for source in (row, row.get("debt_row_metadata") or {}, _evidence(row))
    )


def _invalid_normalized_amount(row: dict, fact: dict) -> bool:
    _, scales, valid = _row_measure(row, fact)
    if not valid:
        # Nonmonetary fallback rows are filtered by the component selector.
        # A selected monetary row with conflicting fact metadata is not usable.
        return _row_measure(row)[2]
    if not scales:
        return False
    normalized = _decimal(fact.get("normalized_value"))
    raw = _raw_for_normalization(fact)
    # Legacy direct fixtures/inputs may contain only a sheet value. Once
    # projection declares the supplied normalization, missing raw is not proof.
    if raw is None or normalized is None:
        return fact.get("normalized_value_supplied") is True
    return not (raw.is_finite() and normalized.is_finite() and (
        _is_raw_fallback(fact, _disclosure_raw(fact), normalized)
        or _normalized_amount_agrees(raw, next(iter(scales)), normalized)
    ))


def _any_unit(rows: list[dict]) -> bool:
    return any(_has_known_amount_unit(row) for row in rows)


def _unit_scale(row: dict) -> Decimal | None:
    _, scales, valid = _row_measure(row)
    return next(iter(scales)) if valid and scales else None


def _measurement_fact(fact: dict, scale: Decimal | None) -> dict:
    """Treat a unit scale like a projected multiplier, never as a second conversion."""

    if scale is None:
        return fact
    if fact.get("normalized_value_supplied") is False and (raw := _raw_for_normalization(fact)) is not None:
        return {**fact, "scale_factor": scale, "value_dec": raw, "normalized_value": None}
    if fact.get("scale_factor") not in (None, ""):
        return fact
    if fact.get("value_dec") in (None, "") and fact.get("value") in (None, ""):
        # Historical direct inputs may supply only the number on the sheet.
        return {**fact, "scale_factor": scale, "value_dec": fact.get("normalized_value")}
    return {**fact, "scale_factor": scale}


def _bound(bindings: list[dict], concept: str) -> list[dict]:
    return [
        row
        for row in bindings
        if declared_concept(row) == concept and row.get("status") in _BOUND
    ]


def _label(row: dict) -> str:
    return " ".join(
        str(row.get(key) or "") for key in ("label", "label_path_text", "parent_label")
    ).casefold().replace("ё", "е")


def _code(rows: list[dict]) -> str | None:
    for row in rows:
        evidence = _evidence(row)
        code = evidence.get("line_code")
        if code:
            return str(code)
    return None


def _evidence(row: dict) -> dict:
    raw = row.get("evidence")
    if isinstance(raw, dict):
        return raw
    text = row.get("evidence_json")
    if isinstance(text, str) and text:
        try:
            loaded = json.loads(text)
        except json.JSONDecodeError:
            return {}
        return loaded if isinstance(loaded, dict) else {}
    return {}


def _form_seen(bindings: list[dict]) -> bool:
    for row in bindings:
        code = _evidence(row).get("line_code")
        if code in _FORM_CODES:
            return True
        text = _label(row)
        if any(needle in text for needle in ("0710001", "долгосрочные обязательства", "краткосрочные обязательства", "раздел iv", "раздел v")):
            return True
    return False


def _text(value: Decimal) -> str:
    return format(value, "f")
