from __future__ import annotations

import json

from finance_analysis.application.catalog import load_catalog
from finance_analysis.domain.mapping import assign_rows, check_derived


def _row(key: str, label: str, **extra) -> dict:
    return {
        "kind": "fact",
        "binding_key": key,
        "row_key": key,
        "label": label,
        "unit": "money",
        "sheet": "Statement",
        **extra,
    }


def _review(assigned):
    bindings = [
        {
            "row_key": key,
            "effective_concept": item.concept,
            "is_primary": item.is_primary,
            "status": item.status,
            "evidence_json": json.dumps(item.evidence),
        }
        for key, item in assigned.items()
    ]
    return check_derived(
        {"bindings": bindings}, catalog=load_catalog().ids, row_keys=frozenset(assigned)
    )


def test_financing_inflows_parts_remain_additive_without_a_total():
    assigned = assign_rows(
        [
            _row("loan", "Получение кредитов и займов", line_code="4311"),
            _row("stock", "Вклады участников", line_code="4312"),
        ],
        [],
        load_catalog(),
    )
    assert all(
        item.is_primary and item.evidence["flow_role"] == "part"
        for item in assigned.values()
    )
    assert _review(assigned).accepted


def test_financing_inflows_do_not_add_a_copy_of_a_statement_part():
    assigned = assign_rows(
        [
            _row("loan", "Получение кредитов и займов", line_code="4311", row_num=5),
            _row(
                "copy",
                "Получение кредитов и займов",
                line_code="4311",
                row_num=6,
                formula="=R[-1]C[0]",
            ),
            _row("stock", "Вклады участников", line_code="4312"),
        ],
        [],
        load_catalog(),
    )
    assert assigned["loan"].is_primary and assigned["stock"].is_primary
    assert assigned["copy"].status == "bound" and not assigned["copy"].is_primary
    assert assigned["copy"].evidence["reference_of"] == "loan"
    assert _review(assigned).accepted


def test_financing_inflows_do_not_add_two_unresolved_rows_of_one_part():
    assigned = assign_rows(
        [
            _row("loan", "Получение кредитов и займов", line_code="4311"),
            _row("second", "Proceeds from borrowings", sheet="Notes"),
            _row("stock", "Вклады участников", line_code="4312"),
        ],
        [],
        load_catalog(),
    )
    assert all(
        not item.is_primary and item.status == "ambiguous" for item in assigned.values()
    )
    assert _review(assigned).accepted


def test_two_financing_totals_leave_no_usable_financing_primary():
    assigned = assign_rows(
        [
            _row("first", "Поступления - всего", line_code="4310"),
            _row("second", "Gross financing inflows", sheet="Notes"),
            _row("draw", "Получение кредитов и займов", line_code="4311"),
        ],
        [],
        load_catalog(),
    )
    assert all(
        not item.is_primary and item.status == "ambiguous" for item in assigned.values()
    )
    assert _review(assigned).accepted


def test_derived_guard_rejects_total_and_parts_marked_primary():
    bindings = [
        {
            "row_key": key,
            "effective_concept": "financing_inflows",
            "is_primary": True,
            "status": "bound",
            "evidence_json": json.dumps({"flow_role": role}),
        }
        for key, role in (("inflows", "total"), ("draw", "part"))
    ]
    verdict = check_derived(
        {"bindings": bindings},
        catalog=load_catalog().ids,
        row_keys=frozenset({"inflows", "draw"}),
    )
    assert verdict.code == "concept_already_bound"


def test_two_conflicting_global_confirmations_become_ambiguous():
    events = [
        {
            "seq": 1,
            "type": "concept.confirmed",
            "target": "a",
            "binding_key": "a",
            "value": "principal",
        },
        {
            "seq": 2,
            "type": "concept.confirmed",
            "target": "b",
            "binding_key": "b",
            "value": "principal",
        },
    ]
    assigned = assign_rows(
        [_row("a", "Строка A"), _row("b", "Строка B", sheet="Notes")],
        events,
        load_catalog(),
    )
    assert all(
        item.source == "confirmed" and item.status == "ambiguous"
        for item in assigned.values()
    )
    assert all(not item.is_primary for item in assigned.values())
    assert _review(assigned).accepted


def test_lease_subaccounts_remain_bound_without_duplicate_primaries():
    assigned = assign_rows(
        [
            _row("long", "76.07 долгосрочные"),
            _row("short", "76.07 краткосрочные"),
        ],
        [],
        load_catalog(),
    )
    assert all(
        item.concept == "lease_liability" and item.status == "bound"
        for item in assigned.values()
    )
    assert all(not item.is_primary for item in assigned.values())
    assert _review(assigned).accepted
