"""mapping primary."""

from __future__ import annotations

from dataclasses import replace

from finance_analysis.domain.mapping.rows.references import blank_series
from finance_analysis.domain.model_types import sheet_name_key

from .mapping_cascade import cascade as _cascade
from .mapping_cascade import without_parts as _without_parts
from .mapping_codes import BALANCE_HOME as _BALANCE_HOME
from .mapping_codes import SPECIAL_PRIMARY as _SPECIAL_PRIMARY
from .mapping_codes import financing_part as _financing_part
from .mapping_codes import is_local_binding, many_primaries_ok
from .mapping_lexical import terms_key as _terms_key
from .mapping_lexical import via_heading as _via_heading
from .mapping_types import MODEL_LABEL, Assignment, SheetRoles
from .mapping_types import abbrev_only as _abbrev_only
from .mapping_types import blank_home as _blank_home
from .mapping_types import drop_primary as _drop_primary
from .mapping_types import sheet_role as _sheet_role


def _drop_borrowings_total(draft: list[tuple[dict, Assignment]]) -> None:
    """Итог заемных средств не входит в сумму, если на листе уже есть 1410 или 1510."""

    lined: set[str] = set()
    for row, item in draft:
        if (
            item.concept in {"borrowings_lt", "borrowings_st"}
            and item.is_primary
            and item.status in {"bound", "bound_with_warning"}
        ):
            lined.add(str(row.get("sheet") or ""))
    for index, (row, item) in enumerate(draft):
        if item.concept == "borrowings_total" and str(row.get("sheet") or "") in lined:
            draft[index] = (row, _drop_primary(item))


def _on_home_statement(
    draft, exact: list[int], roles: SheetRoles | None, periods: dict | None = None
) -> list[int]:
    """Оставляет итог на листе «Баланс», если та же подпись есть на другом листе.

    Две строки одного листа этот шаг не делит. Лист без имени не участвует.
    Групп нет — каскад идёт как раньше.
    """

    if (
        roles is None
        or not roles.groups
        or draft[exact[0]][1].concept not in _BALANCE_HOME
    ):
        return exact
    home = next(
        (
            group
            for group in roles.groups
            if any(sheet_name_key(name) == "баланс" for name in group)
        ),
        None,
    )
    if home is None:
        return exact
    home_names = {sheet_name_key(name) for name in home}

    on_home = [
        index
        for index in exact
        if sheet_name_key(str(draft[index][0].get("sheet") or "")) in home_names
    ]
    elsewhere = [
        index
        for index in exact
        if index not in on_home and str(draft[index][0].get("sheet") or "").strip()
    ]
    if not on_home or not elsewhere:
        return exact
    # Нулевой итог на «Балансе» не забирает ненулевой ряд другого листа.
    if _blank_home(draft, on_home, periods) and not _blank_home(
        draft, elsewhere, periods
    ):
        return exact
    for index in elsewhere:
        row, item = draft[index]
        draft[index] = (row, _drop_primary(item))
    return on_home


def _one_primary(
    draft: list[tuple[dict, Assignment]],
    roles: SheetRoles | None = None,
    periods: dict | None = None,
    filtered: dict[str, list[dict]] | None = None,
    calendar: dict | None = None,
) -> None:
    owners: dict[tuple[str, str | None], list[int]] = {}
    for index, (_row, item) in enumerate(draft):
        if (
            item.is_primary
            and item.concept
            and item.status in {"bound", "bound_with_warning"}
        ):
            # Разная основа цены — не одна величина. Пул основной строки у каждой свой.
            owners.setdefault((item.concept, _terms_key(item)), []).append(index)
    for key, indexes in list(owners.items()):
        _resolve_primary_group(draft, key, indexes, roles, periods, filtered, calendar)
    _drop_borrowings_total(draft)
    _release_split_terms(draft)
    _settle_remaining_primaries(draft)


def _resolve_primary_group(
    draft, key, indexes, roles, periods, filtered, calendar
) -> None:
    if key[0] in _SPECIAL_PRIMARY:
        return
    indexes = _prefer_labeled_over_heading(draft, indexes)
    indexes = _prefer_strong_over_abbrev(draft, indexes)
    indexes = _without_parts(draft, indexes)
    if len(indexes) < 2:
        _veto_assumptions(draft, indexes, roles, filtered or {})
        return
    confirmed = _confirmed_or_unique_lexical(draft, indexes)
    if len(confirmed) == 1:
        _keep_confirmed_primary(draft, indexes, confirmed)
        return
    exact = [index for index in indexes if _exact_lexical(draft[index][1])]
    if len(exact) >= 2:
        _resolve_exact_primaries(
            draft, indexes, exact, roles, periods, filtered, calendar
        )
        return
    drop = confirmed or indexes
    for index in drop:
        row, item = draft[index]
        draft[index] = (row, _drop_primary(item, ambiguous=True))


def _prefer_labeled_over_heading(draft, indexes: list[int]) -> list[int]:
    headed = [index for index in indexes if _via_heading(draft[index][1])]
    labeled = [index for index in indexes if index not in headed]
    if labeled and headed:
        for index in headed:
            row, item = draft[index]
            draft[index] = (row, _drop_primary(item))
        return labeled
    return indexes


def _prefer_strong_over_abbrev(draft, indexes: list[int]) -> list[int]:
    # Аббревиатура в скобке не спорит с телом той же метки (§5.5).
    # Её снимаем до частей и сценария, чтобы слабое совпадение не стало bound.
    if len(indexes) < 2:
        return indexes
    weak = [index for index in indexes if _abbrev_only(draft[index][1])]
    strong = [index for index in indexes if index not in weak]
    if strong and weak:
        for index in weak:
            row, item = draft[index]
            draft[index] = (row, _abbrev_aside(item))
        return strong
    return indexes


def _confirmed_or_unique_lexical(draft, indexes: list[int]) -> list[int]:
    confirmed = [index for index in indexes if draft[index][1].source == "confirmed"]
    if confirmed:
        return confirmed
    # Точная метка глоссария сильнее кандидата модели того же понятия.
    lexical = [index for index in indexes if _lexical(draft[index][1])]
    if len(lexical) == 1:
        return lexical
    return confirmed


def _keep_confirmed_primary(draft, indexes: list[int], confirmed: list[int]) -> None:
    for index in indexes:
        if index in confirmed:
            continue
        row, item = draft[index]
        draft[index] = (
            row,
            _drop_primary(
                item,
                ambiguous=not _lexical(item) and item.source != "confirmed",
            ),
        )


def _resolve_exact_primaries(
    draft, indexes, exact, roles, periods, filtered, calendar
) -> None:
    for index in indexes:
        if index in exact:
            continue
        row, item = draft[index]
        draft[index] = (row, _drop_primary(item, ambiguous=True))
    home = _on_home_statement(draft, exact, roles, periods)
    if len(home) == 1:
        _keep(draft, exact, home[0], "home_statement")
        return
    exact = home
    concept = draft[exact[0]][1].concept
    # Три итога разделов одной подписи — вход NCF, не ничья одной строки.
    if concept in {"cash_inflow", "cash_outflow"}:
        _keep(draft, exact, exact[0], "ncf_aggregate")
        return
    exact = _prefer_disclosure_notes(draft, exact)
    if exact is None:
        return
    _cascade_exact_primaries(draft, exact, roles, periods, filtered, calendar)


def _prefer_disclosure_notes(draft, exact: list[int]) -> list[int] | None:
    if draft[exact[0]][1].concept != "depreciation_notes":
        return exact
    # Один код формы может стоять у раскрытия и у расчётного ряда.
    disclosures = [
        index
        for index in exact
        if draft[index][1].evidence.get("depreciation_match") == "disclosure_label"
    ]
    if len(disclosures) == 1:
        _keep(draft, exact, disclosures[0], "disclosure_label")
        return None
    if disclosures:
        for index in set(exact) - set(disclosures):
            row, item = draft[index]
            draft[index] = (row, _drop_primary(item))
        return disclosures
    return exact


def _cascade_exact_primaries(draft, exact, roles, periods, filtered, calendar) -> None:
    marks = {
        str(draft[index][0].get("row_key")): {
            "role": draft[index][1].evidence.get("role"),
            "zero": periods is not None
            and blank_series(periods.get(str(draft[index][0].get("row_key")))),
        }
        for index in exact
    }
    winner, reason, tie, left = _cascade(
        [draft[index][0] for index in exact], roles, periods, marks, calendar
    )
    concept = draft[exact[0]][1].concept
    if winner is not None and _blocked_assumptions(
        winner, roles, concept, filtered or {}
    ):
        winner, reason, tie = None, None, ["sheet_role"]
    if winner is not None and reason:
        chosen = next(index for index in exact if draft[index][0] is winner)
        _keep(draft, exact, chosen, reason)
        return
    kept = [index for index in exact if any(draft[index][0] is row for row in left)]
    for index in exact:
        if index in kept:
            continue
        row, item = draft[index]
        draft[index] = (row, _drop_primary(item))
    # Каскад уже вернул бы единственный источник или доказанную копию.
    # Порядок списка победителем не является.
    _tie(draft, kept, tie)


def _settle_remaining_primaries(draft: list[tuple[dict, Assignment]]) -> None:
    """Сохраняет локальные привязки и разрешает несколько основных строк после каскада."""

    groups: dict[str, list[int]] = {}
    for index, (row, item) in enumerate(draft):
        if (
            not item.is_primary
            or not item.concept
            or item.status not in {"bound", "bound_with_warning"}
        ):
            continue
        if is_local_binding(item.concept):
            draft[index] = (
                row,
                replace(
                    item,
                    is_primary=False,
                    evidence={**item.evidence, "selection": "local_scope"},
                ),
            )
        else:
            groups.setdefault(item.concept, []).append(index)
    for concept, indexes in groups.items():
        if concept == "financing_inflows" and len(indexes) > 1:
            indexes = _without_financing_copies(draft, indexes)
        if len(indexes) < 2:
            continue
        confirmed = [
            index for index in indexes if draft[index][1].source == "confirmed"
        ]
        evidence = [draft[index][1].evidence for index in indexes]
        totals = [
            index
            for index, entry in zip(indexes, evidence, strict=True)
            if entry.get("flow_role") == "total"
        ]
        if len(confirmed) == 1:
            winner, reason = confirmed[0], "confirmed"
        elif len(confirmed) < 2 and len(totals) == 1:
            winner, reason = totals[0], "flow_total"
        elif many_primaries_ok(concept, evidence):
            continue
        else:
            winner, reason = None, "duplicate_primary"
        for index in indexes:
            if index == winner:
                continue
            row, item = draft[index]
            status = (
                "ambiguous"
                if winner is None and concept != "lease_liability"
                else item.status
            )
            draft[index] = (
                row,
                replace(
                    item,
                    status=status,
                    is_primary=False,
                    evidence={**item.evidence, "selection": reason},
                ),
            )


def _without_financing_copies(
    draft: list[tuple[dict, Assignment]], indexes: list[int]
) -> list[int]:
    sources = {
        str(draft[index][0]["row_key"]): draft[index][1].evidence for index in indexes
    }
    kept = []
    for index in indexes:
        row, item = draft[index]
        evidence = item.evidence
        ref = evidence.get("reference_of")
        target = sources.get(ref) if isinstance(ref, str) else None
        if (
            item.source != "confirmed"
            and target is not None
            and evidence.get("flow_role") == target.get("flow_role")
            and _financing_part(evidence) == _financing_part(target)
        ):
            draft[index] = (row, _drop_primary(item))
        else:
            kept.append(index)
    return kept


def _release_split_terms(draft: list[tuple[dict, Assignment]]) -> None:
    """Две основы одного понятия не выбирают одну основную строку и не становятся ничьей.

    `draft` — пары строки и привязки. Если у понятия две основные строки с разной
    `price_terms`, обе остаются `bound`, но ни одна не основная. Выбор реальной
    цены вместо номинальной здесь не делается. В `evidence` пишется
    `selection: price_terms`. Строки одной основы этот шаг не трогает.
    """

    primaries: dict[str, list[int]] = {}
    for index, (_row, item) in enumerate(draft):
        if (
            item.is_primary
            and item.concept
            and item.status in {"bound", "bound_with_warning"}
        ):
            primaries.setdefault(item.concept, []).append(index)
    for indexes in primaries.values():
        if len(indexes) < 2:
            continue
        terms = {_terms_key(draft[index][1]) for index in indexes}
        if len(terms) < 2:
            continue
        for index in indexes:
            row, item = draft[index]
            draft[index] = (
                row,
                replace(
                    item,
                    is_primary=False,
                    evidence={**item.evidence, "selection": "price_terms"},
                ),
            )


def _lexical(item: Assignment) -> bool:
    return bool(item.matched_label) and not str(item.matched_label).startswith(
        MODEL_LABEL
    )


def _exact_lexical(item: Assignment) -> bool:
    return _lexical(item) and not _abbrev_only(item)


def _abbrev_aside(item: Assignment) -> Assignment:
    """Слабая строка не bound и не ambiguous: остаётся кандидатом вопроса с пометкой."""

    evidence = {
        **item.evidence,
        "match_strength": "abbrev",
        "candidates": [
            {
                "concept": item.concept,
                "reasons": ["abbrev"],
                "match_strength": "abbrev",
                "structure_pass": True,
            }
        ],
    }
    return replace(
        item,
        concept=None,
        status="unknown",
        is_primary=False,
        matched_label=None,
        evidence=evidence,
    )


def _blocked_assumptions(
    row: dict, roles: SheetRoles | None, concept: str | None, filtered: dict
) -> bool:
    if roles is None or not concept or concept not in filtered:
        return False
    return _sheet_role(row, roles) == "assumptions"


def _veto_assumptions(draft, indexes, roles, filtered) -> None:
    if len(indexes) != 1:
        return
    index = indexes[0]
    row, item = draft[index]
    if item.source == "confirmed" or not item.is_primary:
        return
    if not _blocked_assumptions(row, roles, item.concept, filtered):
        return
    _tie(draft, [index], ["sheet_role"])


def _keep(draft, indexes, chosen: int, reason: str) -> None:
    for index in indexes:
        row, item = draft[index]
        if index == chosen:
            draft[index] = (
                row,
                replace(item, evidence={**item.evidence, "selection": reason}),
            )
            continue
        draft[index] = (row, _drop_primary(item))


def _tie(draft, indexes, reasons: list[str]) -> None:
    for index in indexes:
        row, item = draft[index]
        if item.source == "confirmed":
            continue
        evidence = item.evidence
        if reasons and item.concept:
            evidence = {
                **item.evidence,
                "candidates": [
                    {
                        "concept": item.concept,
                        "reasons": list(reasons),
                        "structure_pass": True,
                        "match_strength": item.evidence.get("match_strength", "exact"),
                    }
                ],
            }
        draft[index] = (
            row,
            replace(item, status="ambiguous", is_primary=False, evidence=evidence),
        )


abbrev_aside = _abbrev_aside


blocked_assumptions = _blocked_assumptions


drop_borrowings_total = _drop_borrowings_total


exact_lexical = _exact_lexical


keep = _keep


lexical = _lexical


on_home_statement = _on_home_statement


one_primary = _one_primary


release_split_terms = _release_split_terms


settle_remaining_primaries = _settle_remaining_primaries


tie = _tie


veto_assumptions = _veto_assumptions


without_financing_copies = _without_financing_copies

__all__ = [
    "abbrev_aside",
    "blocked_assumptions",
    "drop_borrowings_total",
    "exact_lexical",
    "keep",
    "lexical",
    "on_home_statement",
    "one_primary",
    "release_split_terms",
    "settle_remaining_primaries",
    "tie",
    "veto_assumptions",
    "without_financing_copies",
]
