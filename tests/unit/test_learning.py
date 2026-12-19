"""Сигналы, LF, glossary_mine в режиме предложений, unmapped/ и кластеры (§5.10.4, §5.11)."""

import json
from decimal import Decimal

import pytest

from finance_analysis.adapters.ml.cluster import HdbscanCluster
from finance_analysis.adapters.storage.parquet_io import PyarrowParquet
from finance_analysis.adapters.storage.store import LocalStore
from finance_analysis.adapters.vector.numpy_index import NumpyIndex
from finance_analysis.application.catalog import (
    load_catalog,
    load_git_document,
    load_identities,
)
from finance_analysis.application.examples import ExampleStore
from finance_analysis.application.glossary import GlossaryStore
from finance_analysis.application.learning import Learning
from finance_analysis.application.ports import Models
from finance_analysis.domain.mapping import LabelingInput, lexical_relation, mine
from finance_analysis.domain.model_types import UnitSpec
from finance_analysis.domain.periods import normalize_label
from finance_analysis.plugins.labeling import (
    identity,
    ratio_numerator,
    rollforward,
    sum_component,
    unit_sign,
)
from finance_analysis.settings import Settings
from tests.models import FakeClm, FakeEmbed, FakeLlm, text_vector

CATALOG = load_catalog()
P = [("t", str(year)) for year in range(2026, 2031)]


def _binding(key, concept, source="inferred", status="bound"):
    return {
        "binding_key": key,
        "row_key": key,
        "effective_concept": concept,
        "is_primary": True,
        "status": status,
        "source": source,
    }


def _input(values, precedents, bindings, rows=None, currency=None, units=None):
    if rows is None:
        extra = {"currency": currency} if currency else {}
        rows = [
            {"binding_key": key, "row_key": key, "label": key, **extra}
            for key in values
        ]
    return LabelingInput(
        rows=rows,
        values={
            key: dict(zip(P, map(Decimal, series), strict=True))
            for key, series in values.items()
        },
        precedents=precedents,
        bindings={item["binding_key"]: item for item in bindings},
        concepts=dict(CATALOG.concepts),
        identities=load_identities(),
        order={period: index for index, period in enumerate(P)},
        units=units or {},
    )


def _money_units():
    return {
        "USD": UnitSpec("money", "USD", 1),
        "RUB": UnitSpec("money", "RUB", 1),
        "thousand_rub": UnitSpec("money", "RUB", 1000),
    }


def test_ratio_numerator_and_sum_component():
    data = _input(
        {
            "cash": [130, 120, 110, 100, 90],
            "ds": [100, 100, 100, 100, 100],
            "dscr": ["1.3", "1.2", "1.1", "1.0", "0.9"],
            "fee": [1, 1, 1, 1, 1],
        },
        {"dscr": {"cash", "ds"}, "ds": {"fee"}},
        [_binding("dscr", "dscr"), _binding("ds", "debt_service")],
    )
    assert [(v.binding_key, v.concept, v.kind) for v in ratio_numerator(data)] == [
        ("cash", "cfads", "lf.ratio_numerator")
    ]
    assert [(v.binding_key, v.kind) for v in sum_component(data)] == [
        ("fee", "lf.sum_component")
    ]


def test_identity_needs_human_components_and_rollforward():
    values = {
        "int": [10, 10, 10, 10, 10],
        "prn": [5, 5, 5, 5, 5],
        "total": [15, 15, 15, 15, 15],
        "bal": [100, 95, 90, 85, 80],
    }
    precedents = {"total": {"int", "prn"}, "bal": {"bal", "prn"}}
    machine = _input(
        values, precedents, [_binding("int", "interest"), _binding("prn", "principal")]
    )
    assert identity(machine) == []
    rows = [
        {
            "binding_key": key,
            "row_key": key,
            "label": key,
            "unit": "RUB",
            "currency": "RUB",
        }
        for key in values
    ]
    human = _input(
        values,
        precedents,
        [
            _binding("int", "interest", "confirmed"),
            _binding("prn", "principal", "confirmed"),
        ],
        rows=rows,
        units=_money_units(),
    )
    assert [(v.binding_key, v.concept) for v in identity(human)] == [
        ("total", "debt_service")
    ]
    assert [(v.binding_key, v.concept) for v in rollforward(human)] == [
        ("bal", "debt_outstanding")
    ]
    cash = _input(
        {"cash": [1, 2, 3, 4, 5], "prn": [9, 9, 9, 9, 9]},
        {"cash": {"cash", "prn"}},
        [_binding("prn", "principal", "confirmed")],
    )
    assert rollforward(cash) == []


def test_identity_follows_composed_of_when_the_identity_file_is_longer():
    from dataclasses import replace

    from finance_analysis.domain.periods import ConceptRelation

    concepts = dict(CATALOG.concepts)
    concepts["debt_service"] = replace(
        concepts["debt_service"],
        relations=(ConceptRelation("composed_of", "interest"),),
    )
    values = {
        "int": [10, 10, 10, 10, 10],
        "prn": [5, 5, 5, 5, 5],
        "only": [10, 10, 10, 10, 10],
        "both": [15, 15, 15, 15, 15],
    }
    data = LabelingInput(
        rows=[
            {
                "binding_key": key,
                "row_key": key,
                "label": key,
                "unit": "RUB",
                "currency": "RUB",
            }
            for key in values
        ],
        values={
            key: dict(zip(P, map(Decimal, series), strict=True))
            for key, series in values.items()
        },
        precedents={"only": {"int"}, "both": {"int", "prn"}},
        bindings={
            item["binding_key"]: item
            for item in (
                _binding("int", "interest", "confirmed"),
                _binding("prn", "principal", "confirmed"),
            )
        },
        concepts=concepts,
        identities={"debt_service": ["interest", "principal"]},
        order={period: index for index, period in enumerate(P)},
        units=_money_units(),
    )
    assert [(vote.binding_key, vote.concept) for vote in identity(data)] == [
        ("only", "debt_service")
    ]


def test_identity_abstains_unless_one_known_currency():
    values = {
        "int": [10, 10, 10, 10, 10],
        "prn": [5, 5, 5, 5, 5],
        "total": [15, 15, 15, 15, 15],
    }
    precedents = {"total": {"int", "prn"}}
    bindings = [
        _binding("int", "interest", "confirmed"),
        _binding("prn", "principal", "confirmed"),
    ]
    rows = [
        {
            "binding_key": key,
            "row_key": key,
            "label": key,
            "unit": "RUB",
            "currency": "RUB",
        }
        for key in values
    ]
    same = _input(values, precedents, bindings, rows=rows, units=_money_units())
    assert [(vote.binding_key, vote.polarity) for vote in identity(same)] == [
        ("total", "+")
    ]
    mixed_rows = [
        {"binding_key": "int", "row_key": "int", "label": "int", "currency": "RUB"},
        {"binding_key": "prn", "row_key": "prn", "label": "prn", "currency": "USD"},
        {
            "binding_key": "total",
            "row_key": "total",
            "label": "total",
            "currency": "RUB",
        },
    ]
    mixed = _input(values, precedents, bindings, rows=mixed_rows)
    assert identity(mixed) == []
    unknown = _input(values, precedents, bindings)
    assert identity(unknown) == []


def test_identity_reads_usd_from_the_unit_when_the_row_currency_is_empty():
    values = {
        "int": [10, 10, 10, 10, 10],
        "prn": [5, 5, 5, 5, 5],
        "total": [15, 15, 15, 15, 15],
    }
    precedents = {"total": {"int", "prn"}}
    bindings = [
        _binding("int", "interest", "confirmed"),
        _binding("prn", "principal", "confirmed"),
    ]
    rows = [
        {"binding_key": key, "row_key": key, "label": key, "unit": "USD"}
        for key in values
    ]
    data = _input(values, precedents, bindings, rows=rows, units=_money_units())
    assert [(vote.binding_key, vote.polarity) for vote in identity(data)] == [
        ("total", "+")
    ]


def test_identity_abstains_when_rub_and_usd_units_differ():
    values = {
        "int": [10, 10, 10, 10, 10],
        "prn": [5, 5, 5, 5, 5],
        "total": [15, 15, 15, 15, 15],
    }
    precedents = {"total": {"int", "prn"}}
    bindings = [
        _binding("int", "interest", "confirmed"),
        _binding("prn", "principal", "confirmed"),
    ]
    rows = [
        {"binding_key": "int", "row_key": "int", "label": "int", "unit": "RUB"},
        {"binding_key": "prn", "row_key": "prn", "label": "prn", "unit": "USD"},
        {"binding_key": "total", "row_key": "total", "label": "total", "unit": "RUB"},
    ]
    data = _input(values, precedents, bindings, rows=rows, units=_money_units())
    assert identity(data) == []


def test_identity_abstains_when_thousand_rub_and_rub_share_a_currency():
    precedents = {"total": {"int", "prn"}}
    bindings = [
        _binding("int", "interest", "confirmed"),
        _binding("prn", "principal", "confirmed"),
    ]
    rows = [
        {
            "binding_key": "int",
            "row_key": "int",
            "label": "int",
            "unit": "RUB",
            "currency": "RUB",
        },
        {
            "binding_key": "prn",
            "row_key": "prn",
            "label": "prn",
            "unit": "RUB",
            "currency": "RUB",
        },
        {
            "binding_key": "total",
            "row_key": "total",
            "label": "total",
            "unit": "thousand_rub",
            "currency": "RUB",
        },
    ]
    same_numbers = {
        "int": [10, 10, 10, 10, 10],
        "prn": [5, 5, 5, 5, 5],
        "total": [15, 15, 15, 15, 15],
    }
    false_match = _input(
        same_numbers, precedents, bindings, rows=rows, units=_money_units()
    )
    assert identity(false_match) == []
    scaled = {
        "int": [10000, 10000, 10000, 10000, 10000],
        "prn": [5000, 5000, 5000, 5000, 5000],
        "total": [15, 15, 15, 15, 15],
    }
    true_base = _input(scaled, precedents, bindings, rows=rows, units=_money_units())
    assert identity(true_base) == []


def test_identity_abstains_when_explicit_currency_disagrees_with_the_unit():
    values = {
        "int": [10, 10, 10, 10, 10],
        "prn": [5, 5, 5, 5, 5],
        "total": [15, 15, 15, 15, 15],
    }
    precedents = {"total": {"int", "prn"}}
    bindings = [
        _binding("int", "interest", "confirmed"),
        _binding("prn", "principal", "confirmed"),
    ]
    rows = [
        {
            "binding_key": key,
            "row_key": key,
            "label": key,
            "unit": "USD",
            "currency": "EUR",
        }
        for key in values
    ]
    data = _input(values, precedents, bindings, rows=rows, units=_money_units())
    assert identity(data) == []


def test_unknown_unit_does_not_become_a_catalog_currency():
    values = {
        "int": [10, 10, 10, 10, 10],
        "prn": [5, 5, 5, 5, 5],
        "total": [15, 15, 15, 15, 15],
    }
    precedents = {"total": {"int", "prn"}}
    bindings = [
        _binding("int", "interest", "confirmed"),
        _binding("prn", "principal", "confirmed"),
    ]
    blank = [
        {"binding_key": key, "row_key": key, "label": key, "unit": "FOO"}
        for key in values
    ]
    assert (
        identity(_input(values, precedents, bindings, rows=blank, units=_money_units()))
        == []
    )
    named = [
        {
            "binding_key": key,
            "row_key": key,
            "label": key,
            "unit": "FOO",
            "currency": "RUB",
        }
        for key in values
    ]
    voted = _input(values, precedents, bindings, rows=named, units=_money_units())
    assert identity(voted) == []


def _identity_book(
    unit_of, *, currency_of=None, units=None, extra_rows=(), scale_of=None
):
    values = {
        "int": [10, 10, 10, 10, 10],
        "prn": [5, 5, 5, 5, 5],
        "total": [15, 15, 15, 15, 15],
    }
    rows = []
    for key in values:
        row = {"binding_key": key, "row_key": key, "label": key, "unit": unit_of[key]}
        named = (currency_of or {}).get(key)
        if named:
            row["currency"] = named
        if scale_of and key in scale_of and scale_of[key] is not None:
            row["scale_factor"] = scale_of[key]
        rows.append(row)
    rows.extend(extra_rows)
    return _input(
        values,
        {"total": {"int", "prn"}},
        [
            _binding("int", "interest", "confirmed"),
            _binding("prn", "principal", "confirmed"),
        ],
        rows=rows,
        units=_money_units() if units is None else units,
    )


def test_identity_abstains_when_dimension_differs_at_the_same_currency_and_scale():
    from finance_analysis.domain.model_types import UnitSpec

    units = _money_units()
    units["RUB/MWh"] = UnitSpec("currency_per_energy", "RUB", 1)
    data = _identity_book(
        {"int": "RUB", "prn": "RUB/MWh", "total": "RUB"},
        currency_of={"int": "RUB", "prn": "RUB", "total": "RUB"},
        units=units,
    )
    assert identity(data) == []


def test_identity_abstains_when_a_component_unit_is_unknown():
    data = _identity_book(
        {"int": "FOO", "prn": "RUB", "total": "RUB"},
        currency_of={"int": "RUB", "prn": "RUB", "total": "RUB"},
    )
    assert identity(data) == []


def test_identity_abstains_when_the_total_unit_is_unknown():
    data = _identity_book(
        {"int": "RUB", "prn": "RUB", "total": "FOO"},
        currency_of={"int": "RUB", "prn": "RUB", "total": "RUB"},
    )
    assert identity(data) == []


def test_identity_abstains_when_row_key_is_duplicated():
    data = _identity_book(
        {"int": "RUB", "prn": "RUB", "total": "RUB"},
        currency_of={"int": "RUB", "prn": "RUB", "total": "RUB"},
        extra_rows=[
            {
                "binding_key": "int-copy",
                "row_key": "int",
                "label": "int",
                "unit": "RUB",
                "currency": "RUB",
            }
        ],
    )
    assert identity(data) == []


def test_identity_votes_when_dimension_currency_and_scale_agree():
    data = _identity_book(
        {"int": "RUB", "prn": "RUB", "total": "RUB"},
        currency_of={"int": "RUB", "prn": "RUB", "total": "RUB"},
    )
    assert [(vote.binding_key, vote.polarity) for vote in identity(data)] == [
        ("total", "+")
    ]


def test_identity_abstains_when_currencies_differ():
    data = _identity_book(
        {"int": "RUB", "prn": "USD", "total": "RUB"},
        currency_of={"int": "RUB", "prn": "USD", "total": "RUB"},
    )
    assert identity(data) == []


def test_identity_abstains_when_scales_differ():
    data = _identity_book(
        {"int": "RUB", "prn": "RUB", "total": "thousand_rub"},
        currency_of={"int": "RUB", "prn": "RUB", "total": "RUB"},
    )
    assert identity(data) == []


def test_identity_votes_when_plain_units_share_dimension_and_scale():
    from finance_analysis.domain.model_types import UnitSpec

    data = _identity_book(
        {"int": "MWh", "prn": "MWh", "total": "MWh"},
        units={"MWh": UnitSpec("energy", None, 1)},
    )
    assert [(vote.binding_key, vote.polarity) for vote in identity(data)] == [
        ("total", "+")
    ]


def test_identity_abstains_when_a_plain_unit_names_a_currency():
    from finance_analysis.domain.model_types import UnitSpec

    data = _identity_book(
        {"int": "MWh", "prn": "MWh", "total": "MWh"},
        currency_of={"int": "RUB", "prn": "RUB", "total": "RUB"},
        units={"MWh": UnitSpec("energy", None, 1)},
    )
    assert identity(data) == []


def test_identity_abstains_when_power_units_differ():
    data = _identity_book(
        {"int": "MW", "prn": "kW", "total": "MW"},
        units={
            "MW": UnitSpec("power", None, 1),
            "kW": UnitSpec("power", None, "0.001"),
        },
    )
    assert identity(data) == []


def test_identity_abstains_when_energy_units_differ():
    from decimal import Decimal

    data = _identity_book(
        {"int": "MWh", "prn": "kWh", "total": "MWh"},
        units={
            "MWh": UnitSpec("energy", None, 1),
            "kWh": UnitSpec("energy", None, Decimal("0.001")),
        },
    )
    assert identity(data) == []


def test_identity_abstains_when_calendar_units_differ():
    data = _identity_book(
        {"int": "year", "prn": "month", "total": "year"},
        units={"year": UnitSpec("duration"), "month": UnitSpec("duration")},
    )
    assert identity(data) == []


def test_identity_abstains_when_the_scale_is_unknown():
    data = _identity_book(
        {"int": "kW", "prn": "kW", "total": "kW"},
        units={"kW": UnitSpec("power")},
    )
    assert identity(data) == []


def test_identity_abstains_when_scale_factors_differ():
    data = _identity_book(
        {"int": "RUB", "prn": "RUB", "total": "RUB"},
        currency_of={"int": "RUB", "prn": "RUB", "total": "RUB"},
        scale_of={"int": 1, "prn": 1, "total": 1000},
    )
    assert identity(data) == []


def test_identity_votes_when_scale_factors_match():
    data = _identity_book(
        {"int": "RUB", "prn": "RUB", "total": "RUB"},
        currency_of={"int": "RUB", "prn": "RUB", "total": "RUB"},
        scale_of={"int": 1000, "prn": 1000, "total": 1000},
    )
    assert [(vote.binding_key, vote.polarity) for vote in identity(data)] == [
        ("total", "+")
    ]


def test_identity_abstains_when_scale_factor_is_missing_next_to_a_stated_one():
    units = {"int": "RUB", "prn": "RUB", "total": "RUB"}
    currency = {"int": "RUB", "prn": "RUB", "total": "RUB"}
    beside_thousand = _identity_book(
        units, currency_of=currency, scale_of={"int": 1000, "prn": 1000}
    )
    beside_one = _identity_book(
        units, currency_of=currency, scale_of={"int": 1, "prn": 1}
    )
    assert identity(beside_thousand) == []
    assert identity(beside_one) == []


def test_labeling_input_keeps_the_row_scale_factor():
    from finance_analysis.application.learning import labeling_input

    prepared = [
        {
            "binding_key": "r",
            "row_key": "r",
            "label": "r",
            "unit": "RUB",
            "scale_factor": 1000,
        }
    ]
    data = labeling_input(prepared, [], [], [], CATALOG, {})
    assert data.rows[0]["scale_factor"] == 1000


def test_identity_votes_when_the_same_unit_has_one_scale():
    data = _identity_book(
        {"int": "MW", "prn": "MW", "total": "MW"},
        units={"MW": UnitSpec("power", None, 1)},
    )
    assert [(vote.binding_key, vote.polarity) for vote in identity(data)] == [
        ("total", "+")
    ]


def test_identity_abstains_for_a_price_unit_without_a_rule():
    from finance_analysis.domain.model_types import UnitSpec

    data = _identity_book(
        {"int": "RUB/MWh", "prn": "RUB/MWh", "total": "RUB/MWh"},
        currency_of={"int": "RUB", "prn": "RUB", "total": "RUB"},
        units={"RUB/MWh": UnitSpec("currency_per_energy", "RUB", 1)},
    )
    assert identity(data) == []


def test_labeling_input_passes_the_unit_catalog():
    from finance_analysis.application.learning import labeling_input

    data = labeling_input([], [], [], [], CATALOG, {})
    assert data.units["USD"].currency == "USD"
    assert data.units["USD"].scale == 1
    assert data.units["thousand_rub"].currency == "RUB"
    assert data.units["thousand_rub"].scale == 1000
    assert data.units["MWh"].currency is None
    assert data.units["RUB/MWh"].currency == "RUB"


def test_fact_slices_match_one_pass():
    from collections import defaultdict

    from finance_analysis.application.learning import (
        _abs_by_row,
        _absorb_facts,
        _labeling_from,
        labeling_input,
    )

    facts = [
        {
            "axis_id": "a",
            "period_id": "p1",
            "row_key": "r",
            "cell_id": "c1",
            "value_dec": "1",
        },
        {
            "axis_id": "a",
            "period_id": "p2",
            "row_key": "r",
            "cell_id": "c2",
            "value_dec": "-2",
        },
        {
            "axis_id": "a",
            "period_id": "p1",
            "row_key": "r",
            "cell_id": "c1",
            "normalized_value": "9",
        },
    ]
    links = [{"row_key": "parent", "ref_cell": "c2"}]
    whole = labeling_input([], [], facts, links, CATALOG, {"r": ["x"]})
    order: dict = {}
    cell_row: dict = {}
    values: dict = defaultdict(dict)
    totals: dict = {}
    for fact in facts:
        _absorb_facts([fact], order, cell_row, values)
        for key, amount in _abs_by_row([fact]).items():
            totals[key] = totals.get(key, Decimal(0)) + amount
    sliced = _labeling_from(
        [], [], links, CATALOG, {"r": ["x"]}, values, cell_row, order
    )
    assert sliced.order == whole.order
    assert sliced.values == whole.values
    assert sliced.precedents == whole.precedents
    assert sliced.identities == whole.identities
    assert totals == _abs_by_row(facts)


def test_unit_sign_votes_against():
    rows = [{"binding_key": "r", "row_key": "r", "label": "x", "unit": "%"}]
    votes = unit_sign(
        _input({"r": [1, 1, 1, 1, 1]}, {}, [_binding("r", "cfads")], rows=rows)
    )
    assert [(v.concept, v.polarity) for v in votes] == [("cfads", "-")]


def test_lexical_relation_and_mine_decisions():
    assert lexical_relation("Debt servce", ["Debt service"]) == "hidden"
    assert lexical_relation("CADS", ["cash available debt service"]) == "hidden"
    assert lexical_relation("Lender cash", ["Debt service"]) == "alt"

    def s(
        job, actor, polarity="+", kind="human.confirmed", concept="cfads", profile=None
    ):
        return {
            "job_id": job,
            "binding_key": "k",
            "label_norm": "cash for lenders",
            "label_text": "Cash for lenders",
            "lang": "en",
            "concept": concept,
            "polarity": polarity,
            "kind": kind,
            "actor": actor,
            "profile_id": profile,
        }

    strong = [s("a", "u1"), s("b", "u2"), s("c", "u1")]
    rows = mine(strong, owned={}, negatives={}, known_labels={"cfads": ["CFADS"]})
    assert (
        rows[0]["decision"] == "auto"
        and rows[0]["books"] == 3
        and rows[0]["confirmations"] == 2
    )
    conflict = mine(
        [*strong, s("d", "u3", "-", "human.rejected")],
        owned={},
        negatives={},
        known_labels={},
    )
    assert (
        conflict[0]["decision"] == "review"
        and "negative_signal" in conflict[0]["conflicts"]
    )
    same_profile = mine(
        [
            s("a", "u1", profile="p"),
            s("b", "u2", profile="p"),
            s("c", "u3", profile="p"),
        ],
        owned={},
        negatives={},
        known_labels={},
    )
    assert same_profile[0]["books"] == 1 and same_profile[0]["decision"] == "auto"
    assert same_profile[0]["scope"].startswith("profile:")
    model_only = mine(
        [s("a", None, kind="model.inferred")], owned={}, negatives={}, known_labels={}
    )
    assert model_only == []


def _learning(tmp_path, *, models=None):
    store = LocalStore(tmp_path)
    parquet = PyarrowParquet()
    settings = Settings(FAS_REDIS_URL="redis://unused", PROPOSE_MIN_BOOKS=2)
    glossary = GlossaryStore(
        store, model_type_max_labels=settings.model_type_max_labels
    )
    examples = ExampleStore(
        store, parquet, NumpyIndex(), model="fake-embed", refresh_sec=0
    )
    return Learning(
        store,
        parquet,
        glossary,
        examples,
        models or Models(),
        HdbscanCluster(),
        settings,
    ), glossary


async def test_decisions_feed_signals_examples_and_label_proposal(tmp_path):
    learning, glossary = _learning(tmp_path, models=Models(embed=FakeEmbed()))
    rows = {
        "k": {
            "binding_key": "k",
            "row_key": "k",
            "label": "Cash for lenders",
            "label_path_text": "CF › Cash for lenders",
        }
    }
    bindings = {
        "k": {
            **_binding("k", "ebitda"),
            "evidence_json": '{"candidates": [{"concept": "cfads", "recall_cos": 0.8}]}',
        }
    }
    record = {
        "seq": 3,
        "type": "concept.set",
        "binding_key": "k",
        "value": "cfads",
        "actor": {"user_id": "u1"},
    }
    done = await learning.record_decisions(
        "job",
        [record],
        rows=rows,
        bindings=bindings,
        events=[record],
        profile=None,
        glossary_version="g",
        package=CATALOG,
    )
    assert done == {"signals": 2, "examples": 1}
    kinds = sorted(
        (row["kind"], row["polarity"], row["concept"])
        for row in await learning.signals.rows()
    )
    assert kinds == [
        ("human.corrected", "+", "cfads"),
        ("human.rejected", "-", "ebitda"),
    ]
    active = await learning.examples.active()
    assert active[0]["concept"] == "cfads" and active[0]["embedding_f32"]
    hits = await learning.examples.search([text_vector("CF › Cash for lenders")], 1)
    assert hits[0][0][1]["concept"] == "cfads"
    proposals = (await glossary.proposals(status="open"))["proposals"]
    assert (
        proposals[0]["origin"] == "decision"
        and proposals[0]["text"] == "Cash for lenders"
    )


async def test_unmapped_percent_and_two_concept_rows_are_proposed(tmp_path):
    learning, glossary = _learning(tmp_path)
    labels = ("Interest, %", "Проценты, %", "EBIT (CFADS)")
    for index, label in enumerate(labels):
        row = {
            "binding_key": f"k{index}",
            "row_key": f"k{index}",
            "label": label,
            "label_path_text": f"Sheet › {label}",
            "unit": "money",
        }
        await learning.after_derive(
            "job",
            prepared=[row],
            bindings=[
                {
                    **_binding(row["binding_key"], None, status="unknown"),
                    "importance": "critical",
                }
            ],
            facts=[],
            links=[],
            embeddings={},
            nearest={},
            package=CATALOG,
            glossary_version="g",
            profile=None,
            identities={},
        )
    await learning.cluster_unmapped(CATALOG)
    texts = {
        item["text"] for item in (await glossary.proposals(status="open"))["proposals"]
    }
    assert set(labels) <= texts


async def test_cluster_unmapped_proposes_once_per_cluster(tmp_path):
    learning, glossary = _learning(
        tmp_path,
        models=Models(
            embed=FakeEmbed(), clm=FakeClm("synonym_of:debt_service"), llm=FakeLlm()
        ),
    )
    rows = []
    for job in ("a", "b", "c"):
        rows.append(
            {
                "binding_key": f"{job}1",
                "row_key": f"{job}1",
                "label": "Agency fee",
                "label_path_text": "Debt › Agency fee",
                "unit": "money",
            }
        )
    for job, row in zip(("a", "b", "c"), rows, strict=True):
        await learning.after_derive(
            job,
            prepared=[row],
            bindings=[
                {
                    **_binding(row["binding_key"], None, status="unknown"),
                    "importance": "critical",
                }
            ],
            facts=[],
            links=[],
            embeddings={row["binding_key"]: text_vector(row["label_path_text"])},
            nearest={row["binding_key"]: "debt_service"},
            package=CATALOG,
            glossary_version="g",
            profile=None,
            identities={},
        )
    first = await learning.cluster_unmapped(CATALOG)
    second = await learning.cluster_unmapped(CATALOG)
    assert first["proposals"] >= 1 and second["proposals"] == first["proposals"]
    proposals = (await glossary.proposals(status="open", order_by="impact"))[
        "proposals"
    ]
    clustered = [item for item in proposals if item["origin"] == "cluster"]
    assert len(clustered) == 1
    assert clustered[0]["draft"]["pref"]["en"] == "Agency fee"
    assert clustered[0]["books"] == 3
    assert (
        clustered[0]["type"] == "synonym_of"
        and clustered[0]["concept"] == "debt_service"
    )
    compacted = await learning.compact()
    assert compacted["unmapped"]["merged"] == 3
    assert len(await learning.unmapped.rows()) == 3


async def test_mine_writes_candidates_and_only_proposes(tmp_path):
    learning, glossary = _learning(tmp_path)
    await glossary.bootstrap()
    for job, actor in (("a", "u1"), ("b", "u2"), ("c", "u3")):
        rows = {
            "k": {
                "binding_key": "k",
                "row_key": "k",
                "label": "Lender cash",
                "label_path_text": "Lender cash",
            }
        }
        record = {
            "seq": 1,
            "type": "concept.confirmed",
            "binding_key": "k",
            "value": "cfads",
            "actor": {"user_id": actor},
        }
        await learning.record_decisions(
            job,
            [record],
            rows=rows,
            bindings={},
            events=[record],
            profile=None,
            glossary_version="g",
            package=CATALOG,
        )
    before = (await glossary.bootstrap())["seq"]
    result = await learning.mine(CATALOG, load_git_document())
    assert result["mode"] == "proposals" and result["candidates"] == 1
    assert (await glossary.bootstrap())["seq"] == before
    origins = {item["origin"] for item in (await glossary.proposals())["proposals"]}
    assert "auto" in origins


# Подпись из знаков даёт пустой normalize_label. Обычная подпись со знаками — нет.
_PUNCTUATION = ("…", "...", "-", "—", "*", "№")
_PLAIN = "Revenue"
_SIGNED = "Costs, %"


def _label_batches() -> tuple[list[str], list[str], list[str]]:
    labels = [_PLAIN, _SIGNED, *_PUNCTUATION]
    kept = [label for label in labels if normalize_label(label).strip()]
    blank = [label for label in labels if not normalize_label(label).strip()]
    return labels, kept, blank


def _kept_norms(kept: list[str]) -> set[str]:
    return {normalize_label(label).strip() for label in kept}


def test_punctuation_and_signed_label_follow_normalize_label():
    _labels, kept, blank = _label_batches()
    assert _PLAIN in kept and _SIGNED in kept
    assert blank == list(_PUNCTUATION)
    assert normalize_label(_SIGNED).strip()
    assert normalize_label(_SIGNED).strip() != _SIGNED


async def test_after_derive_keeps_rows_when_label_norm_is_empty(tmp_path):
    learning, _glossary = _learning(tmp_path)
    _labels, kept, blank = _label_batches()
    prepared = []
    bindings = []
    for index, label in enumerate((*kept, *blank)):
        key = f"k{index}"
        prepared.append(
            {
                "binding_key": key,
                "row_key": key,
                "label": label,
                "label_path_text": f"Data › {label}",
                "unit": "%",
            }
        )
        bindings.append(
            {**_binding(key, "cfads", status="unknown"), "importance": "peripheral"}
        )
    done = await learning.after_derive(
        "job",
        prepared=prepared,
        bindings=bindings,
        facts=[],
        links=[],
        embeddings={},
        nearest={},
        package=CATALOG,
        glossary_version="g",
        profile=None,
        identities={},
    )
    signals = await learning.signals.rows()
    unmapped = await learning.unmapped.rows()
    norms = _kept_norms(kept)
    assert {row["label_norm"] for row in signals} == norms
    assert {row["label_text"] for row in signals} == set(kept)
    assert {row["kind"] for row in signals} == {"lf.unit_sign"}
    assert {row["label_norm"] for row in unmapped} == norms
    assert {row["path_text"] for row in unmapped} == {
        f"Data › {label}" for label in kept
    }
    assert done == {"signals": len(kept), "unmapped": len(kept)}


async def test_record_decisions_keeps_rows_when_label_norm_is_empty(tmp_path):
    learning, _glossary = _learning(tmp_path)
    _labels, kept, blank = _label_batches()
    rows: dict[str, dict] = {}
    records = []
    bindings = {}
    for index, label in enumerate((*kept, *blank)):
        key = f"k{index}"
        rows[key] = {
            "binding_key": key,
            "row_key": key,
            "label": label,
            "label_path_text": f"Data › {label}",
        }
        kind = "concept.set" if label in {_PLAIN, *blank} else "concept.confirmed"
        records.append(
            {
                "seq": index + 1,
                "type": kind,
                "binding_key": key,
                "value": "cfads",
                "actor": {"user_id": "u1"},
            }
        )
        if label == _PLAIN:
            bindings[key] = {**_binding(key, "ebitda"), "evidence_json": "{}"}
    done = await learning.record_decisions(
        "job",
        records,
        rows=rows,
        bindings=bindings,
        events=records,
        profile=None,
        glossary_version="g",
        package=CATALOG,
    )
    signals = await learning.signals.rows()
    examples = await learning.examples.all_rows()
    plain_norm = normalize_label(_PLAIN).strip()
    signed_norm = normalize_label(_SIGNED).strip()
    plain = [row for row in signals if row["label_norm"] == plain_norm]
    assert sorted((row["kind"], row["polarity"], row["concept"]) for row in plain) == [
        ("human.corrected", "+", "cfads"),
        ("human.rejected", "-", "ebitda"),
    ]
    signed = [row for row in signals if row["label_norm"] == signed_norm]
    assert [(row["kind"], row["polarity"], row["concept"]) for row in signed] == [
        ("human.confirmed", "+", "cfads")
    ]
    assert {row["label_norm"] for row in signals} == _kept_norms(kept)
    assert {row["label_text"] for row in signals} <= set(kept)
    assert {row["label_norm"] for row in examples} == _kept_norms(kept)
    assert not any(row["label_norm"] == "" for row in (*signals, *examples))
    assert done == {"signals": len(signals), "examples": len(examples)}
    active = await learning.examples.active()
    assert {row["concept"] for row in active} == {"cfads"}
    assert {row["label_norm"] for row in active} == _kept_norms(kept)


@pytest.mark.parametrize(
    ("old_label", "saved_example"),
    [
        ("Updated CFADS", True),
        (None, True),
        ("…", True),
        (None, False),
        ("…", False),
    ],
)
async def test_superseded_decision_preserves_the_rest_of_the_batch(
    tmp_path, old_label, saved_example
):
    learning, _glossary = _learning(tmp_path, models=Models(embed=FakeEmbed()))
    old = {"seq": 1, "type": "concept.set", "binding_key": "kA", "value": "cfads"}
    old_row = {
        "binding_key": "kA",
        "label": "Previous CFADS",
        "label_path_text": "CF › Previous CFADS",
    }
    if saved_example:
        await learning.record_decisions(
            "job",
            [old],
            rows={"kA": old_row},
            bindings={},
            events=[old],
            profile=None,
            glossary_version="g",
            package=CATALOG,
        )
        assert [
            (row["binding_key"], row["concept"])
            for row in await learning.examples.active()
        ] == [("kA", "cfads")]
    transfer = {
        "seq": 2,
        "type": "concept.set",
        "binding_key": "kB",
        "value": "cfads",
        "supersedes": {"seq": 1},
    }
    ordinary = {
        "seq": 3,
        "type": "concept.confirmed",
        "binding_key": "kC",
        "value": "interest",
    }
    rows = {
        "kB": {"binding_key": "kB", "label": "Current CFADS"},
        "kC": {"binding_key": "kC", "label": "Interest"},
    }
    if old_label is not None:
        rows["kA"] = {"binding_key": "kA", "label": old_label}
    done = await learning.record_decisions(
        "job",
        [transfer, ordinary],
        rows=rows,
        bindings={},
        events=[old, transfer, ordinary],
        profile=None,
        glossary_version="g",
        package=CATALOG,
    )
    assert done == {"signals": 2, "examples": 2 + saved_example}
    old_examples = sorted(
        (
            row
            for row in await learning.examples.all_rows()
            if row["binding_key"] == "kA"
        ),
        key=lambda row: row["seq"],
    )
    if saved_example:
        assert [(row["seq"], row["kind"]) for row in old_examples] == [
            (1, "set"),
            (2, "superseded"),
        ]
        retired = old_examples[-1]
        current_norm = normalize_label(old_label or "").strip()
        assert retired["label_norm"] == (current_norm or old_examples[0]["label_norm"])
        assert retired["path_text"] == (
            old_label if current_norm else old_row["label_path_text"]
        )
        assert retired["embedding_f32"] is None
    else:
        assert old_examples == []
    active = await learning.examples.active()
    assert {(row["binding_key"], row["kind"], row["concept"]) for row in active} == {
        ("kB", "set", "cfads"),
        ("kC", "confirmed", "interest"),
    }
    assert all(row["embedding_f32"] for row in active)
    assert {
        (row["binding_key"], row["concept"], row["kind"])
        for row in await learning.signals.rows()
        if row["binding_key"] != "kA"
    } == {("kB", "cfads", "human.confirmed"), ("kC", "interest", "human.confirmed")}


async def test_mine_keeps_candidates_when_label_norm_is_empty(tmp_path):
    _labels, kept, blank = _label_batches()
    signals = []
    for index, label in enumerate((*kept, *blank)):
        signals.append(
            {
                "signal_id": f"s{index}",
                "job_id": f"j{index}",
                "binding_key": "k",
                "label_norm": normalize_label(label).strip(),
                "label_text": label,
                "lang": "en",
                "concept": "cfads",
                "polarity": "+",
                "kind": "human.confirmed",
                "actor": f"u{index}",
                "profile_id": None,
            }
        )
    rows = mine(signals, owned={}, negatives={}, known_labels={})
    for row in rows:
        row["applied"] = "none"
        row["conflicts_json"] = json.dumps(row.pop("conflicts"), ensure_ascii=False)
    parquet = PyarrowParquet()
    payload, count = await parquet.write("candidates", rows, build_key="")
    stored = await parquet.read(payload)
    norms = _kept_norms(kept)
    assert {row["label_norm"] for row in stored} == norms
    assert {row["label_text"] for row in stored} == set(kept)
    assert count == len(norms)
    assert all(normalize_label(row["label_norm"]).strip() for row in stored)
    store = LocalStore(tmp_path)
    await store.put_if_absent("glossary/candidates/run.parquet", payload)
    assert await store.get("glossary/candidates/run.parquet") == payload
