"""Способ показа периода: заголовок, формула, каскад и покрытие (§5.5.2)."""

from __future__ import annotations

import inspect
import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
from openpyxl import Workbook

from finance_analysis.application.project import attach_graph_links
from finance_analysis.application.service.loads.derivation import (
    _fold_derived,
    derive_for_build,
)
from finance_analysis.domain.calculation import ratio_cells
from finance_analysis.domain.calculation.composed_ratio import composed_ratio
from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    adscr,
    dscr_reductions,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    MIXED_BASIS,
    PARTIAL_DENOMINATOR,
    SCALE_UNCONFIRMED,
    coverage_ratio,
)
from finance_analysis.domain.mapping import SCALE_ASSUMED
from finance_analysis.domain.mapping.matching.mapping import _by_basis
from finance_analysis.domain.model_types import Composed, Side
from finance_analysis.domain.periods import classify_period_basis, restate_series
from tests.unit.test_cover_metrics import _binding, _common, _quarters, _series
from tests.unit.test_row_selection import _assigned, _calendar, _row


def test_fact_row_without_ytd_or_ltm_is_period_including_period_tails():
    assert classify_period_basis(
        _row("a", "Выручка за год"), calendar=None, links=None, series=None
    ) == ("period", "default")
    assert classify_period_basis(
        _row("a", "Выручка за кв."), calendar=None, links=None, series=None
    ) == ("period", "default")
    assert classify_period_basis(
        _row("a", "Выручка за квартал"), calendar=None, links=None, series=None
    ) == ("period", "default")
    assert classify_period_basis(
        _row("a", "Выручка за период"), calendar=None, links=None, series=None
    ) == ("period", "default")


def test_ltm_comes_from_the_label_a_header_or_a_four_quarter_sum():
    assert (
        classify_period_basis(
            _row("a", "EBITDA, LTM"), calendar=None, links=None, series=None
        )[0]
        == "ltm"
    )
    assert (
        classify_period_basis(
            _row("a", "EBITDA last 12 months"), calendar=None, links=None, series=None
        )[0]
        == "ltm"
    )
    assert classify_period_basis(
        _row("a", "EBITDA за 12 месяцев"), calendar=None, links=None, series=None
    ) == ("ltm", "label")
    headed = _row("a", "EBITDA", parent_label="за 12 месяцев")
    assert classify_period_basis(headed, calendar=None, links=None, series=None) == (
        "ltm",
        "header",
    )
    label_wins = _row("a", "EBITDA, LTM", parent_label="нарастающим итогом")
    assert classify_period_basis(
        label_wins, calendar=None, links=None, series=None
    ) == ("ltm", "label")
    quarters = ["2024Q1", "2024Q2", "2024Q3", "2024Q4"]
    calendar = _quarter_calendar(quarters)
    calendar[("ax", "2024")] = {
        "grain": "year",
        "period_start": date(2024, 1, 1),
        "period_end": date(2024, 12, 31),
        "period_index": 4,
        "calendar_year": 2024,
    }
    links = []
    for index, period in enumerate(quarters):
        links.append(_formula_link(f"S!C{index}", "src", period, None, None))
    for index, _period in enumerate(quarters):
        links.append(
            _formula_link("S!Y1", "flow", "2024", "=SUM(C1:C4)", f"S!C{index}")
        )
    series = {("ax", period): 10 * (index + 1) for index, period in enumerate(quarters)}
    series[("ax", "2024")] = 100
    assert classify_period_basis(
        _row("flow", "CFADS"), calendar=calendar, links=links, series=series
    ) == ("period", "default")
    each = []
    for index, period in enumerate(quarters):
        each.append(
            _formula_link(f"S!L{index}", "ltm", period, "=SUM(C1:C4)", f"S!C{index}")
        )
        # Каждая колонка квартала ссылается на четыре квартала источника.
        for source in range(4):
            each.append(
                _formula_link(
                    f"S!L{index}", "ltm", period, "=SUM(C1:C4)", f"S!C{source}"
                )
            )
    assert classify_period_basis(
        _row("ltm", "EBITDA"),
        calendar=calendar,
        links=links + each,
        series={("ax", period): 40 for period in quarters},
    ) == ("period", "default")


def test_ytd_comes_only_from_a_header_or_a_formula_that_resets_each_year():
    headed = _row("a", "Выручка", sheet="ОПиУ нарастающим итогом")
    assert classify_period_basis(headed, calendar=None, links=None, series=None) == (
        "ytd",
        "header",
    )
    section = _row("a", "Выручка", label_path=["накопленным итогом"])
    assert classify_period_basis(section, calendar=None, links=None, series=None) == (
        "ytd",
        "header",
    )
    series = {("ax", "1"): 10}
    calendar = {("ax", "1"): {"header_text": "с начала года", "grain": "quarter"}}
    assert classify_period_basis(
        _row("a", "Выручка"), calendar=calendar, links=None, series=series
    ) == ("ytd", "header")
    periods = ["2024Q1", "2024Q2", "2024Q3", "2024Q4", "2025Q1", "2025Q2"]
    calendar = _quarter_calendar(periods)
    series = {("ax", period): 1 for period in periods}
    links = _running_links(reset=True)
    assert classify_period_basis(
        _row("r", "Выручка"), calendar=calendar, links=links, series=series
    ) == ("ytd", "formula")
    continuous = _running_links(reset=False)
    assert classify_period_basis(
        _row("r", "Выручка"), calendar=calendar, links=continuous, series=series
    ) == ("period", "default")


def test_one_formula_cell_does_not_retag_the_row_and_a_balance_stays_period():
    periods = ["2024Q1", "2024Q2", "2024Q3", "2024Q4"]
    calendar = _quarter_calendar(periods)
    series = {
        ("ax", period): value
        for period, value in zip(periods, (10, 20, 30, 40), strict=True)
    }
    links = [
        _formula_link("S!A1", "r", "2024Q1", "=B1", "S!B1"),
        _formula_link("S!A2", "r", "2024Q2", "=B2", "S!B2"),
        _formula_link("S!A3", "r", "2024Q3", "=B3", "S!B3"),
        _formula_link("S!A4", "r", "2024Q4", "=A3+B4", "S!A3"),
        _formula_link("S!A4", "r", "2024Q4", "=A3+B4", "S!B4"),
    ]
    assert classify_period_basis(
        _row("r", "Interest"), calendar=calendar, links=links, series=series
    ) == ("period", "default")
    copied = []
    for index, period in enumerate(periods):
        if index == 0:
            copied.append(
                _formula_link(f"S!C{index}", "bal", period, "=Open", "S!Open")
            )
            continue
        copied.append(
            _formula_link(
                f"S!C{index}", "bal", period, f"=C{index - 1}", f"S!C{index - 1}"
            )
        )
    balance = {
        ("ax", period): value
        for period, value in zip(periods, (100, 100, 110, 110), strict=True)
    }
    assert classify_period_basis(
        _row("bal", "Debt"), calendar=calendar, links=copied, series=balance
    ) == ("period", "default")
    headed = classify_period_basis(
        _row("bal", "Debt", parent_label="нарастающим итогом"),
        calendar=calendar,
        links=copied,
        series=balance,
    )
    assert headed == ("ytd", "header")


def test_a_typed_opening_cell_is_visible_to_the_running_total():
    periods = ["2024H1", "2024H2", "2025H1", "2025H2"]
    calendar = {}
    for index, period in enumerate(periods):
        year = 2024 + index // 2
        start = date(year, 1, 1) if index % 2 == 0 else date(year, 7, 1)
        end = date(year, 6, 30) if index % 2 == 0 else date(year, 12, 31)
        calendar[("ax", period)] = {
            "grain": "half",
            "period_start": start,
            "period_end": end,
            "period_index": index,
            "calendar_year": year,
        }
    series = {("ax", period): 1 for period in periods}
    links = [
        _formula_link("S!C1", "r", "2024H2", "=B1+5", "S!B1"),
        _formula_link("S!E1", "r", "2025H2", "=D1+5", "S!D1"),
    ]
    facts = [
        {"cell_id": "S!B1", "row_key": "r", "period_id": "2024H1"},
        {"cell_id": "S!D1", "row_key": "r", "period_id": "2025H1"},
    ]
    assert classify_period_basis(
        _row("r", "Выручка"), calendar=calendar, links=links, series=series
    ) == ("period", "default")
    assert classify_period_basis(
        _row("r", "Выручка"), calendar=calendar, links=links, series=series, facts=facts
    ) == (
        "ytd",
        "formula",
    )


def test_a_later_derive_keeps_formula_links_on_the_projection():
    periods = ["2024Q1", "2024Q2", "2024Q3", "2024Q4"]
    calendar = _quarter_calendar(periods)
    series = {("ax", period): 1 for period in periods}
    links = _running_links(reset=True)
    bare = {"dim_period": []}
    assert "graph_links" not in bare
    projected = attach_graph_links(bare, links)
    assert projected["graph_links"] == links
    assert classify_period_basis(
        _row("r", "Выручка"),
        calendar=calendar,
        links=projected["graph_links"],
        series=series,
    ) == (
        "ytd",
        "formula",
    )
    assert classify_period_basis(
        _row("r", "Выручка"),
        calendar=calendar,
        links=bare.get("graph_links"),
        series=series,
    ) == (
        "period",
        "default",
    )
    assert "attach_graph_links" in inspect.getsource(derive_for_build)
    assert "attach_graph_links" in inspect.getsource(_fold_derived)


def test_ltm_formula_slides_across_years_and_a_reset_or_cross_row_does_not():
    periods = [f"{year}Q{quarter}" for year in (2024, 2025) for quarter in range(1, 5)]
    calendar = _quarter_calendar(periods)
    cells = {period: f"S!C{index}" for index, period in enumerate(periods)}
    source = [
        _formula_link(cells[period], "src", period, None, None) for period in periods
    ]
    sliding = []
    shown = periods[3:]
    for index, period in enumerate(periods):
        if index < 3:
            continue
        for offset in range(index - 3, index + 1):
            sliding.append(
                _formula_link(
                    f"S!L{index}", "ltm", period, "=SUM(window)", cells[periods[offset]]
                )
            )
    series = {("ax", period): 40 for period in shown}
    assert classify_period_basis(
        _row("ltm", "EBITDA"), calendar=calendar, links=source + sliding, series=series
    ) == (
        "ltm",
        "formula",
    )
    reset = []
    for year in (2024, 2025):
        for quarter in range(1, 5):
            reset.append(
                _formula_link(
                    f"S!Y{year}",
                    "flow",
                    f"{year}Q4",
                    "=SUM(year)",
                    cells[f"{year}Q{quarter}"],
                )
            )
    assert classify_period_basis(
        _row("flow", "Проценты"),
        calendar=calendar,
        links=source + reset,
        series={("ax", "2024Q4"): 100, ("ax", "2025Q4"): 80},
    ) == ("ytd", "formula")
    same_period = [
        _formula_link("S!E1", "ebitda", "2024Q1", "=OP+DA", "S!O1"),
        _formula_link("S!E1", "ebitda", "2024Q1", "=OP+DA", "S!D1"),
        _formula_link("S!E2", "ebitda", "2024Q2", "=OP+DA", "S!O2"),
        _formula_link("S!E2", "ebitda", "2024Q2", "=OP+DA", "S!D2"),
    ]
    located = [
        _formula_link("S!O1", "op", "2024Q1", None, None),
        _formula_link("S!D1", "da", "2024Q1", None, None),
        _formula_link("S!O2", "op", "2024Q2", None, None),
        _formula_link("S!D2", "da", "2024Q2", None, None),
    ]
    quarterly = {("ax", "2024Q1"): 10, ("ax", "2024Q2"): 12}
    assert classify_period_basis(
        _row("ebitda", "EBITDA"),
        calendar=calendar,
        links=same_period + located,
        series=quarterly,
    ) == ("period", "default")
    tailed = [
        _formula_link(
            link["cell"].replace("S!L", "S!T"),
            "tail",
            link["period_id"],
            link["formula"],
            link["ref_cell"],
        )
        for link in sliding
    ]
    assert classify_period_basis(
        _row("tail", "Расчет EBITDA за квартал"),
        calendar=calendar,
        links=source + tailed,
        series=series,
    ) == ("period", "default")


def test_the_tail_for_the_year_does_not_block_a_year_to_date_formula():
    periods = ["2024Q1", "2024Q2", "2024Q3", "2024Q4", "2025Q1", "2025Q2"]
    calendar = _quarter_calendar(periods)
    series = {("ax", period): 1 for period in periods}
    assert classify_period_basis(
        _row("r", "Проценты за год"),
        calendar=calendar,
        links=_running_links(reset=True),
        series=series,
    ) == ("ytd", "formula")
    assert classify_period_basis(
        _row("a", "Выручка за год"), calendar=None, links=None, series=None
    ) == (
        "period",
        "default",
    )


def test_a_sum_from_the_model_start_does_not_restart_in_the_next_year():
    periods = ["2024Q1", "2024Q2", "2024Q3", "2024Q4", "2025Q1", "2025Q2"]
    calendar = _quarter_calendar(periods)
    cells = {period: f"S!C{index}" for index, period in enumerate(periods)}
    source = [
        _formula_link(cells[period], "src", period, None, None) for period in periods
    ]

    def links_through(last: int) -> list[dict]:
        found = []
        for index, period in enumerate(periods[:last]):
            for offset in range(index + 1):
                found.append(
                    _formula_link(
                        f"S!Y{index}",
                        "flow",
                        period,
                        "=SUM(start)",
                        cells[periods[offset]],
                    )
                )
        return found

    through_first = {("ax", period): 1 for period in periods[:5]}
    assert classify_period_basis(
        _row("flow", "Проценты"),
        calendar=calendar,
        links=source + links_through(5),
        series=through_first,
    ) == ("period", "default")
    through_year = {("ax", period): 1 for period in periods[:4]}
    assert classify_period_basis(
        _row("flow", "Проценты"),
        calendar=calendar,
        links=source + links_through(4),
        series=through_year,
    ) == ("ytd", "formula")


def test_opening_quarters_of_a_trailing_window_do_not_keep_the_row_period():
    periods = [f"{year}Q{quarter}" for year in (2024, 2025) for quarter in range(1, 5)]
    calendar = _quarter_calendar(periods)
    cells = {period: f"S!C{index}" for index, period in enumerate(periods)}
    source = [
        _formula_link(cells[period], "src", period, None, None) for period in periods
    ]
    links = []
    for index, period in enumerate(periods):
        start = 0 if index < 3 else index - 3
        for offset in range(start, index + 1):
            links.append(
                _formula_link(
                    f"S!L{index}", "ltm", period, "=SUM(window)", cells[periods[offset]]
                )
            )
    series = {("ax", period): 40 for period in periods}
    assert classify_period_basis(
        _row("ltm", "EBITDA"), calendar=calendar, links=source + links, series=series
    ) == (
        "ltm",
        "formula",
    )
    metric_periods = _quarters(2024, 8)
    facts = _series(
        "e", metric_periods, ["10", "20", "30", "40", "40", "40", "40", "40"]
    ) + _series("i", metric_periods, ["-10"] * 8)
    got = coverage_ratio(
        metric="icr",
        **_common(
            metric_periods,
            facts,
            [
                _binding(
                    "ebitda",
                    "e",
                    evidence_json=json.dumps(
                        {"period_basis": "ltm", "period_basis_source": "formula"}
                    ),
                ),
                _binding("interest", "i"),
            ],
        ),
    )
    assert got["status"] == "succeeded"
    by_period = {row["period_id"]: row for row in got["rows"]}
    assert by_period["2024Q1"]["status"] == "partial_window"
    assert by_period["2024Q4"]["status"] == "computed"
    assert by_period["2024Q4"]["value"] == Decimal("1.0000000000")


def test_a_monthly_formula_is_ltm_only_as_a_sliding_twelve_month_window():
    periods = []
    calendar = {}
    for index in range(14):
        year = 2024 + index // 12
        month = index % 12 + 1
        period = f"{year}-{month:02d}"
        periods.append(period)
        start = date(year, month, 1)
        end = (
            date(year, 12, 31)
            if month == 12
            else date(year, month + 1, 1) - timedelta(days=1)
        )
        calendar[("ax", period)] = {
            "grain": "month",
            "period_start": start,
            "period_end": end,
            "period_index": index,
            "calendar_year": year,
        }
    cells = {period: f"S!M{index}" for index, period in enumerate(periods)}
    source = [
        _formula_link(cells[period], "src", period, None, None) for period in periods
    ]
    links = []
    for index, period in enumerate(periods):
        if index < 11:
            continue
        for offset in range(index - 11, index + 1):
            links.append(
                _formula_link(
                    f"S!L{index}", "ltm", period, "=SUM(window)", cells[periods[offset]]
                )
            )
    series = {("ax", period): 1 for period in periods[11:]}
    assert classify_period_basis(
        _row("ltm", "EBITDA"), calendar=calendar, links=source + links, series=series
    ) == (
        "ltm",
        "formula",
    )


def test_a_ytd_header_wins_over_a_formula_that_looks_like_four_quarters():
    periods = ["2024Q4", "2025Q4"]
    calendar = _quarter_calendar(
        ["2024Q1", "2024Q2", "2024Q3", "2024Q4", "2025Q1", "2025Q2", "2025Q3", "2025Q4"]
    )
    links = []
    for year in (2024, 2025):
        for quarter in range(1, 5):
            links.append(
                _formula_link(
                    f"S!S{year}{quarter}", "src", f"{year}Q{quarter}", None, None
                )
            )
        for quarter in range(1, 5):
            links.append(
                _formula_link(
                    f"S!Y{year}",
                    "flow",
                    f"{year}Q4",
                    "=SUM(S1:S4)",
                    f"S!S{year}{quarter}",
                )
            )
    series = {("ax", period): 100 for period in periods}
    row = _row("flow", "Проценты", parent_label="накопленным итогом за год")
    assert classify_period_basis(
        row, calendar=calendar, links=links, series=series
    ) == ("ytd", "header")
    for period in periods:
        calendar[("ax", period)] = {
            **calendar[("ax", period)],
            "header_text": "накопленным итогом за год",
        }
    agreed = _row("flow", "Проценты")
    assert classify_period_basis(
        agreed, calendar=calendar, links=links, series=series
    ) == ("ytd", "header")


def test_a_longer_project_title_does_not_hide_a_trailing_window():
    periods = [f"{year}Q{quarter}" for year in (2024, 2025) for quarter in range(1, 5)]
    calendar = _quarter_calendar(periods)
    cells = {period: f"S!C{index}" for index, period in enumerate(periods)}
    source = [
        _formula_link(cells[period], "src", period, None, None) for period in periods
    ]
    links = []
    shown = periods[3:]
    for index, period in enumerate(periods):
        if index < 3:
            continue
        for offset in range(index - 3, index + 1):
            links.append(
                _formula_link(
                    f"S!L{index}", "ltm", period, "=SUM(window)", cells[periods[offset]]
                )
            )
    series = {("ax", period): 40 for period in shown}
    row = _row("ltm", "EBITDA", parent_label="Итого с начала года проекта")
    assert classify_period_basis(
        row, calendar=calendar, links=source + links, series=series
    ) == ("ltm", "formula")
    for period in shown:
        calendar[("ax", period)] = {
            **calendar[("ax", period)],
            "header_text": "за 12 месяцев",
        }
    headed = _row("ltm", "EBITDA", parent_label="накопленным итогом за год")
    assert classify_period_basis(
        headed, calendar=calendar, links=source + links, series=series
    ) == ("ltm", "header")


def test_a_column_header_applies_only_when_every_numeric_column_agrees():
    periods = ["2024Q1", "2024Q2", "2024Q3", "2024Q4"]
    series = {("ax", period): 10 * (index + 1) for index, period in enumerate(periods)}
    calendar = _quarter_calendar(periods)
    calendar[("ax", "2024Q4")] = {
        **calendar[("ax", "2024Q4")],
        "header_text": "Итого с начала года проекта",
    }
    assert classify_period_basis(
        _row("a", "Interest"), calendar=calendar, links=None, series=series
    ) == ("period", "default")
    calendar[("ax", "2024Q4")] = {**calendar[("ax", "2024Q4")], "header_text": "LTM"}
    assert classify_period_basis(
        _row("a", "Interest"), calendar=calendar, links=None, series=series
    ) == ("period", "default")
    for period in periods:
        calendar[("ax", period)] = {**calendar[("ax", period)], "header_text": "LTM"}
    assert classify_period_basis(
        _row("a", "Interest"), calendar=calendar, links=None, series=series
    ) == ("ltm", "header")
    assert classify_period_basis(
        _row("a", "Interest", sheet="нарастающим итогом"),
        calendar=None,
        links=None,
        series=None,
    ) == (
        "ytd",
        "header",
    )


def test_a_series_that_only_grows_stays_period():
    growing = {("ax", str(index)): index + 1 for index in range(4)}
    assert classify_period_basis(
        _row("a", "Выручка"),
        calendar=_calendar({"a": growing}),
        links=None,
        series=growing,
    ) == (
        "period",
        "default",
    )


def test_quarterly_interest_beats_a_longer_ytd_block_and_the_block_is_decumulated():
    rows = [
        _row("flow", "Interest", sheet="Cash flow"),
        _row(
            "cum",
            "Interest",
            sheet="Отчет о финансовых результатах",
            parent_label="накопленным итогом за год",
        ),
    ]
    series = {
        "flow": {("cfs", f"q{index}"): Decimal(10) for index in range(4)},
        "cum": {("pl", f"p{index}"): Decimal(10 * (index + 1)) for index in range(8)},
    }
    got = _assigned(rows, periods=series, calendar=_calendar(series))
    assert got["flow"].is_primary
    assert got["flow"].evidence["selection"] == "period_basis"
    assert got["flow"].evidence["period_basis"] == "period"
    assert got["cum"].is_primary is False
    assert got["cum"].evidence["period_basis"] == "ytd"
    assert got["cum"].evidence["period_basis_source"] == "header"
    periods = _quarters(2025, 4)
    for period in periods:
        period["calendar_year"] = period["period_start"].year
    totals = {
        (periods[index]["axis_id"], periods[index]["period_id"]): Decimal(
            10 * (index + 1)
        )
        for index in range(4)
    }
    binding = {"evidence": {"period_basis": "ytd", "period_basis_source": "header"}}
    restated = restate_series(totals, binding, periods, {})
    assert [
        restated[(periods[index]["axis_id"], periods[index]["period_id"])]
        for index in range(4)
    ] == [
        Decimal(10),
        Decimal(10),
        Decimal(10),
        Decimal(10),
    ]


def test_period_and_unknown_beat_ytd_and_ltm_is_kept():
    rows = [
        _row("flow", "Interest"),
        _row("cum", "Interest", parent_label="нарастающим итогом"),
    ]
    got = _assigned(rows)
    assert (
        got["flow"].is_primary and got["flow"].evidence["selection"] == "period_basis"
    )
    assert got["flow"].evidence["period_basis"] == "period"
    assert (
        got["cum"].evidence["period_basis"] == "ytd"
        and got["cum"].evidence["period_basis_source"] == "header"
    )
    assert got["cum"].is_primary is False
    kept, ran = _by_basis([{"period_basis": "ltm"}, {"period_basis": "ytd"}])
    assert ran is False and len(kept) == 2
    kept, ran = _by_basis(
        [{"period_basis": "unknown"}, {"period_basis": "ytd"}, {"period_basis": "ltm"}]
    )
    assert ran is True and [row["period_basis"] for row in kept] == ["unknown", "ltm"]


def test_coverage_is_silent_when_the_month_gap_is_shorter_than_one_period():
    rows = [
        _row("full", "Interest"),
        _row("short", "Interest"),
    ]
    periods = {
        "full": {("ax", f"f{i}"): 1 for i in range(4)},
        "short": {("ax", f"s{i}"): 1 for i in range(4)},
    }
    calendar = _calendar(periods)
    start = calendar[("ax", "s3")]["period_start"]
    calendar[("ax", "s3")] = {
        **calendar[("ax", "s3")],
        "period_end": start + timedelta(days=27),
    }
    got = _assigned(rows, periods=periods, calendar=calendar)
    assert got["full"].status == "ambiguous" and got["short"].status == "ambiguous"


def test_a_missing_quarter_is_not_subtracted_into_the_next_one():
    periods = _quarters(2025, 4)
    for period in periods:
        period["calendar_year"] = period["period_start"].year
    kept = [periods[0], periods[2], periods[3]]
    facts = _series("c", kept, ["10", "60", "100"]) + _series(
        "d", periods, ["-10", "-10", "-10", "-10"]
    )
    binding = {"evidence": {"period_basis": "ytd", "period_basis_source": "header"}}
    totals = {
        (periods[0]["axis_id"], periods[0]["period_id"]): Decimal(10),
        (periods[2]["axis_id"], periods[2]["period_id"]): Decimal(60),
        (periods[3]["axis_id"], periods[3]["period_id"]): Decimal(100),
    }
    restated = restate_series(totals, binding, periods, {})
    assert (periods[2]["axis_id"], periods[2]["period_id"]) not in restated
    assert restated[(periods[0]["axis_id"], periods[0]["period_id"])] == Decimal(10)
    assert restated[(periods[3]["axis_id"], periods[3]["period_id"])] == Decimal(40)
    bindings = [
        _binding(
            "cfads",
            "c",
            evidence_json=json.dumps(
                {"period_basis": "ytd", "period_basis_source": "header"}
            ),
        ),
        _binding("debt_service", "d"),
    ]
    result = coverage_ratio(metric="dscr", **_common(periods, facts, bindings))
    by_period = {row["period_id"]: row for row in result["rows"]}
    assert periods[2]["period_id"] not in by_period
    assert by_period[periods[3]["period_id"]]["value"] == Decimal("4.0000000000")


@pytest.mark.parametrize(
    ("grain", "bounds", "expected"),
    [
        ("quarter", [((4, 1), (6, 30)), ((10, 1), (12, 31))], []),
        (
            "quarter",
            [((1, 1), (3, 31)), ((7, 1), (9, 30)), ((10, 1), (12, 31))],
            [(0, 10), (2, 10)],
        ),
        ("month", [((2, 1), (2, 29)), ((3, 1), (3, 31)), ((5, 1), (5, 31))], [(1, 10)]),
        ("half", [((1, 1), (6, 30)), ((7, 1), (12, 31))], [(0, 10), (1, 10)]),
        ("half_year", [((7, 1), (12, 31))], []),
        ("year", [((1, 1), (12, 31))], [(0, 10)]),
    ],
)
def test_ytd_requires_a_calendar_predecessor_of_the_same_grain(grain, bounds, expected):
    periods = [
        {
            "axis_id": "axis",
            "period_id": str(i),
            "period_index": i,
            "grain": grain,
            "period_start": date(2024, *start),
            "period_end": date(2024, *end),
        }
        for i, (start, end) in enumerate(bounds)
    ]
    totals = {("axis", str(i)): Decimal(10 * (i + 1)) for i in range(len(periods))}
    binding = {"evidence": {"period_basis": "ytd", "period_basis_source": "formula"}}
    journal = []
    assert restate_series(totals, binding, periods, {}, journal=journal) == {
        ("axis", str(i)): Decimal(value) for i, value in expected
    }
    excluded = set(totals) - {("axis", str(i)) for i, _ in expected}
    assert {
        note["key"] for note in journal if note["reason"] == "previous_ytd_missing"
    } == excluded


def test_ytd_does_not_use_a_contiguous_period_of_a_different_grain():
    q1, q2, *_ = _quarters(2024, 4)
    march = {**q1, "grain": "month", "period_start": date(2024, 3, 1)}
    binding = {"evidence": {"period_basis": "ytd", "period_basis_source": "header"}}
    totals = {
        (p["axis_id"], p["period_id"]): Decimal(value)
        for p, value in ((march, 10), (q2, 30))
    }
    assert restate_series(totals, binding, [march, q2], {}) == {}


def test_ytd_resolves_legacy_calendar_keys_but_respects_explicit_boundaries():
    q1, q2, *_ = _quarters(2024, 4)
    q1 = {**q1, "period_start": None, "period_end": None}
    q2 = {**q2, "period_start": None, "period_end": None, "period_index": -1}
    totals = {
        (p["axis_id"], p["period_id"]): Decimal(value)
        for p, value in ((q1, 10), (q2, 30))
    }
    binding = {"evidence": {"period_basis": "ytd", "period_basis_source": "header"}}
    q1_key, q2_key = totals
    assert restate_series(totals, binding, [q2, q1], {}) == {
        q1_key: Decimal(10),
        q2_key: Decimal(20),
    }

    may = {**q2, "period_start": date(2024, 5, 1), "period_end": date(2024, 7, 31)}
    assert restate_series(totals, binding, [q1, may], {}) == {q1_key: Decimal(10)}


def test_ytd_keeps_full_model_years_across_the_calendar_boundary():
    periods = [
        {
            "axis_id": "model",
            "period_id": str(year),
            "period_index": index,
            "grain": "model_year",
            "period_start": date(year, 7, 1),
            "period_end": date(year + 1, 6, 30),
        }
        for index, year in enumerate((2024, 2025))
    ]
    totals = {("model", "2024"): Decimal(10), ("model", "2025"): Decimal(20)}
    binding = {"evidence": {"period_basis": "ytd", "period_basis_source": "header"}}
    journal = []
    assert restate_series(totals, binding, periods, {}, journal=journal) == totals
    assert journal == []


def test_ytd_is_decumulated_for_the_metric_and_not_dropped():
    periods = _quarters(2025, 4)
    for period in periods:
        period["calendar_year"] = period["period_start"].year
    facts = _series("c", periods, ["10", "30", "60", "100"]) + _series(
        "d", periods, ["-10", "-10", "-10", "-10"]
    )
    bindings = [
        _binding(
            "cfads",
            "c",
            evidence_json=json.dumps(
                {"period_basis": "ytd", "period_basis_source": "header"}
            ),
        ),
        _binding("debt_service", "d"),
    ]
    result = coverage_ratio(metric="dscr", **_common(periods, facts, bindings))
    assert result["status"] == "succeeded"
    by_period = {row["period_id"]: row["value"] for row in result["rows"]}
    assert by_period[periods[1]["period_id"]] == Decimal("2.0000000000")
    untouched = [
        _binding(
            "cfads",
            "c",
            evidence_json=json.dumps(
                {"period_basis": "ytd", "period_basis_source": "shape"}
            ),
        ),
        _binding("debt_service", "d"),
    ]
    raw = coverage_ratio(metric="dscr", **_common(periods, facts, untouched))
    assert raw["status"] == "basis_mismatch"
    assert raw["message"] == MIXED_BASIS
    assert all(row["value"] is None for row in raw["rows"])


def test_icr_window_applies_each_row_scale_on_its_own_quarterly_axis():
    interest_axis = _quarters(2025, 4)
    ratio_axis = []
    for index, period in enumerate(interest_axis):
        copied = dict(period)
        copied["axis_id"] = "ratios"
        copied["timeline_id"] = "ratios-line"
        copied["period_id"] = f"R{index}"
        ratio_axis.append(copied)
    interest = []
    for period in interest_axis:
        interest.append(
            {
                "row_key": "i",
                "axis_id": period["axis_id"],
                "period_id": period["period_id"],
                "value_dec": Decimal(-10),
                "normalized_value": Decimal(-10),
                "scale_factor": Decimal(1000),
                "cell_id": f"Cash flow!C{period['period_index'] + 1}",
            }
        )
    ebitda = []
    for period in ratio_axis:
        ebitda.append(
            {
                "row_key": "e",
                "axis_id": "ratios",
                "period_id": period["period_id"],
                "value_dec": Decimal("0.04"),
                "normalized_value": Decimal("0.04"),
                "scale_factor": Decimal(1_000_000),
                "cell_id": f"Ratios!C{period['period_index'] + 1}",
            }
        )
    result = coverage_ratio(
        metric="icr",
        **_common(
            interest_axis + ratio_axis,
            ebitda + interest,
            [
                _binding(
                    "ebitda",
                    "e",
                    evidence_json=json.dumps(
                        {"period_basis": "ltm", "period_basis_source": "label"}
                    ),
                ),
                _binding("interest", "i"),
            ],
        ),
    )
    last = result["rows"][-1]
    assert last["status"] == "computed"
    assert last["value"] == Decimal("1.0000000000")
    assert last["window"] == [period["period_id"] for period in interest_axis]
    assert last["components"]["ebitda"] == ["Ratios!C4"]
    assert last["components"]["interest"] == [
        "Cash flow!C1",
        "Cash flow!C2",
        "Cash flow!C3",
        "Cash flow!C4",
    ]
    cited = ratio_cells(
        last,
        ebitda + interest,
        [
            _binding(
                "ebitda",
                "e",
                evidence_json=json.dumps(
                    {"period_basis": "ltm", "period_basis_source": "label"}
                ),
            ),
            _binding("interest", "i"),
        ],
        interest_axis + ratio_axis,
        frozenset(),
    )
    assert {item["cell_id"] for item in cited} == {
        "Ratios!C4",
        "Cash flow!C1",
        "Cash flow!C2",
        "Cash flow!C3",
        "Cash flow!C4",
    }


def test_mixed_basis_or_unconfirmed_scale_is_a_status_not_a_number():
    periods = _quarters(2025, 4)
    facts = _series("e", periods, ["40", "40", "40", "40"]) + _series(
        "i", periods, ["-10", "-10", "-10", "-10"]
    )
    mixed = coverage_ratio(
        metric="icr",
        **_common(
            periods,
            facts,
            [
                _binding(
                    "ebitda",
                    "e",
                    evidence_json=json.dumps(
                        {"period_basis": "ltm", "period_basis_source": "label"}
                    ),
                ),
                _binding(
                    "interest",
                    "i",
                    evidence_json=json.dumps(
                        {"period_basis": "ytd", "period_basis_source": "shape"}
                    ),
                ),
            ],
        ),
    )
    assert mixed["status"] == "basis_mismatch"
    assert mixed["message"]
    assert all(row["value"] is None for row in mixed["rows"])
    ebitda = [
        {
            "row_key": "e",
            "axis_id": period["axis_id"],
            "period_id": period["period_id"],
            "value_dec": Decimal("0.04"),
            "normalized_value": Decimal("0.04"),
            "scale_factor": Decimal(1_000_000),
        }
        for period in periods
    ]
    interest = [
        {
            "row_key": "i",
            "axis_id": period["axis_id"],
            "period_id": period["period_id"],
            "value_dec": Decimal(-10),
            "normalized_value": Decimal(-10),
        }
        for period in periods
    ]
    uneven = coverage_ratio(
        metric="icr",
        **_common(
            periods,
            ebitda + interest,
            [
                _binding(
                    "ebitda",
                    "e",
                    evidence_json=json.dumps(
                        {"period_basis": "ltm", "period_basis_source": "label"}
                    ),
                ),
                _binding("interest", "i"),
            ],
        ),
    )
    assert uneven["rows"][-1]["status"] == "computed"
    assert uneven["rows"][-1]["value"] == Decimal("0.0010000000")
    assert uneven["warnings"] == [
        {"code": "scale_assumed", "params": {"message": SCALE_ASSUMED}}
    ]
    foreign = dict(periods[0])
    foreign["axis_id"] = "foreign"
    foreign["period_id"] = "foreign-1"
    ratio_period = dict(periods[-1])
    ratio_period["axis_id"] = "ratios"
    ratio_period["period_id"] = "R4"
    contradicted = coverage_ratio(
        metric="icr",
        **_common(
            [foreign, ratio_period],
            [
                {
                    "row_key": "e",
                    "axis_id": "ratios",
                    "period_id": "R4",
                    "value_dec": Decimal(40),
                    "normalized_value": Decimal(15),
                    "scale_factor": 1000,
                    "cell_id": "Ratios!C4",
                },
                {
                    "row_key": "i",
                    "axis_id": "cf",
                    "period_id": periods[-1]["period_id"],
                    "value_dec": Decimal(-10),
                    "normalized_value": Decimal(-10),
                    "scale_factor": 1000,
                    "cell_id": "CF!D5",
                },
            ],
            [
                _binding(
                    "ebitda",
                    "e",
                    evidence_json=json.dumps(
                        {"period_basis": "ltm", "period_basis_source": "label"}
                    ),
                ),
                _binding("interest", "i"),
            ],
        ),
    )
    assert contradicted["status"] == "scale_unconfirmed"
    assert contradicted["message"] == SCALE_UNCONFIRMED
    refused = contradicted["rows"][0]
    assert refused["value"] is None
    assert refused["axis_id"] == "ratios"
    assert refused["components"]["ebitda"] == ["Ratios!C4"]
    assert refused["components"]["interest"] == ["CF!D5"]
    assert refused["scale_factor"]["ebitda"] == 1000
    assert refused["scale_factor"]["interest"] == 1000
    formula = Composed(Side(("ebitda",), ()), Side(("interest",), ()), "period")
    composed = composed_ratio(
        "icr",
        formula,
        facts=facts,
        bindings=[
            _binding(
                "ebitda",
                "e",
                evidence_json=json.dumps(
                    {"period_basis": "ltm", "period_basis_source": "label"}
                ),
            ),
            _binding(
                "interest",
                "i",
                evidence_json=json.dumps(
                    {"period_basis": "ytd", "period_basis_source": "shape"}
                ),
            ),
        ],
        periods=periods,
    )
    assert composed["status"] == "basis_mismatch"
    assert composed["message"] == MIXED_BASIS
    assert all(row["value"] is None for row in composed["rows"])


def test_dscr_with_one_scale_divides_the_sheet_figures():
    periods = _quarters(2025, 1)
    facts = [
        {
            "row_key": "c",
            "axis_id": periods[0]["axis_id"],
            "period_id": periods[0]["period_id"],
            "value_dec": Decimal(40),
            "normalized_value": Decimal(40000),
            "scale_factor": 1000,
        },
        {
            "row_key": "d",
            "axis_id": periods[0]["axis_id"],
            "period_id": periods[0]["period_id"],
            "value_dec": Decimal(-10),
            "normalized_value": Decimal(-10),
        },
    ]
    bindings = [_binding("cfads", "c"), _binding("debt_service", "d")]
    result = coverage_ratio(metric="dscr", **_common(periods, facts, bindings))
    assert result["rows"][0]["value"] == Decimal("4.0000000000")
    assert result["warnings"] == [
        {"code": "scale_assumed", "params": {"message": SCALE_ASSUMED}}
    ]
    reduced = dscr_reductions("dscr_avg", **_common(periods, facts, bindings))
    ratio = next(
        row for row in reduced["rows"] if row.get("variant") == "ratio_of_sums"
    )
    assert ratio["value"] == Decimal("4.0000000000")


def test_dscr_avg_ratio_of_sums_does_not_add_an_ltm_row():
    periods = _quarters(2025, 4)
    facts = _series("c", periods, ["40", "40", "40", "40"]) + _series(
        "d", periods, ["-10", "-10", "-10", "-10"]
    )
    bindings = [
        _binding(
            "cfads",
            "c",
            evidence_json=json.dumps(
                {"period_basis": "ltm", "period_basis_source": "label"}
            ),
        ),
        _binding("debt_service", "d"),
    ]
    result = dscr_reductions("dscr_avg", **_common(periods, facts, bindings))
    ratio = next(row for row in result["rows"] if row.get("variant") == "ratio_of_sums")
    assert ratio["value"] == Decimal("1.0000000000")


def test_icr_states_when_the_numerator_basis_or_axis_does_not_fit():
    periods = _quarters(2025, 4)
    interest = _series("i", periods, ["-10", "-10", "-10", "-10"])
    ebitda = _series("e", periods, ["40", "40", "40", "40"])
    mismatch = coverage_ratio(
        metric="icr",
        **_common(
            periods,
            ebitda + interest,
            [
                _binding(
                    "ebitda",
                    "e",
                    evidence_json=json.dumps(
                        {"period_basis": "ltm", "period_basis_source": "label"}
                    ),
                ),
                _binding("interest", "i"),
            ],
        ),
    )
    by_period = {row["period_id"]: row for row in mismatch["rows"]}
    assert by_period[periods[0]["period_id"]]["status"] == "partial_window"
    assert "двенадцати месяцев" in by_period[periods[0]["period_id"]]["message"]
    assert by_period[periods[3]["period_id"]]["status"] == "computed"
    assert by_period[periods[3]["period_id"]]["value"] == Decimal("1.0000000000")
    swapped = coverage_ratio(
        metric="icr",
        **_common(
            periods,
            ebitda + interest,
            [
                _binding("ebitda", "e"),
                _binding(
                    "interest",
                    "i",
                    evidence_json=json.dumps(
                        {"period_basis": "ltm", "period_basis_source": "label"}
                    ),
                ),
            ],
        ),
    )
    assert swapped["status"] == "basis_mismatch"
    assert "ICR по этим строкам не рассчитан." in swapped["message"]
    off_axis = _series("e", periods, ["40", "40", "40", "40"], axis="PL!r1")
    absent = coverage_ratio(
        metric="icr",
        **_common(
            periods,
            off_axis + interest,
            [_binding("ebitda", "e"), _binding("interest", "i")],
        ),
    )
    assert absent["status"] == "input_absent"
    assert (
        absent["rows"][0]["message"]
        == "Числитель ICR не содержит значений на оси процентов. Коэффициент не рассчитан."
    )
    fitted = coverage_ratio(
        metric="icr",
        **_common(
            periods,
            ebitda + interest,
            [_binding("ebitda", "e"), _binding("interest", "i")],
        ),
    )
    assert fitted["rows"][0]["status"] == "computed"
    assert fitted["rows"][0]["value"] == Decimal("4.0000000000")
    early = _quarters(2024, 4)
    late = _quarters(2025, 4)
    for index, period in enumerate(late):
        period["period_index"] = index + 4
    split = coverage_ratio(
        metric="icr",
        **_common(
            early + late,
            _series("e", early, ["40", "40", "40", "40"])
            + _series("i", late, ["-10", "-10", "-10", "-10"]),
            [_binding("ebitda", "e"), _binding("interest", "i")],
        ),
    )
    assert split["status"] == "input_absent"
    assert split["rows"]
    assert "оси процентов" in split["message"]
    span = _quarters(2024, 8)
    ends = [span[3], span[7]]
    wiped = coverage_ratio(
        metric="icr",
        **_common(
            span,
            _series("e", ends, ["40", "40"]) + _series("i", span, ["-10"] * 8),
            [
                _binding(
                    "ebitda",
                    "e",
                    evidence_json=json.dumps(
                        {"period_basis": "ytd", "period_basis_source": "header"}
                    ),
                ),
                _binding("interest", "i"),
            ],
        ),
    )
    assert wiped["status"] == "input_absent"
    assert "не удалось перевести в значение за период" in wiped["message"]
    assert "оси процентов" not in wiped["message"]


def test_ltm_row_is_taken_as_is_and_not_summed_over_four_quarters():
    periods = _quarters(2025, 4)
    for period in periods:
        period["calendar_year"] = period["period_start"].year
    facts = _series("c", periods, ["40", "40", "40", "40"]) + _series(
        "d", periods, ["-10", "-10", "-10", "-10"]
    )
    bindings = [
        _binding(
            "cfads",
            "c",
            evidence_json=json.dumps(
                {"period_basis": "ltm", "period_basis_source": "label"}
            ),
        ),
        _binding("debt_service", "d"),
    ]
    result = adscr(**_common(periods, facts, bindings))
    computed = [row for row in result["rows"] if row["status"] == "computed"]
    assert computed
    assert computed[-1]["value"] == Decimal("1.0000000000")


def test_a_parenthetical_year_to_date_title_is_a_header():
    title = "ОПиУ (указан накопленным итогом за год)"
    assert classify_period_basis(
        _row("a", "Проценты", parent_label=title),
        calendar=None,
        links=None,
        series=None,
    ) == (
        "ytd",
        "header",
    )
    stated = _row("a", "Проценты", parent_label="указаны накопленным итогом")
    assert classify_period_basis(stated, calendar=None, links=None, series=None) == (
        "ytd",
        "header",
    )
    growing = _row("a", "Проценты", label_path=["(нарастающим итогом)"])
    assert classify_period_basis(growing, calendar=None, links=None, series=None) == (
        "ytd",
        "header",
    )
    opened = _row("a", "Проценты", sheet="(с начала года)")
    assert classify_period_basis(opened, calendar=None, links=None, series=None) == (
        "ytd",
        "header",
    )
    project = _row("a", "Проценты", parent_label="Итого с начала года проекта")
    assert classify_period_basis(project, calendar=None, links=None, series=None) == (
        "period",
        "default",
    )


def test_a_merged_block_title_reaches_every_row_until_the_next_title():
    book = Workbook()
    sheet = book.active
    sheet.title = "Отчет"
    sheet.merge_cells("A1:F1")
    sheet["A1"] = "ОПиУ (указан накопленным итогом за год)"
    sheet["A3"] = "Проценты"
    sheet["C3"] = 10
    sheet["A4"] = "Выручка"
    sheet["C4"] = 5
    sheet["B6"] = "Движение денежных средств"
    sheet["A7"] = "Проценты к уплате"
    sheet["C7"] = 8
    other = book.create_sheet("Первые")
    other["B1"] = "указаны накопленным итогом"
    other["A2"] = "Выручка"
    other["C2"] = 1
    other["A4"] = "Баланс"
    other["A5"] = "Проценты"
    other["C5"] = 2
    got = _assigned(_rows_of(sheet) + _rows_of(other))
    assert got["Отчет!3"].evidence["period_basis"] == "ytd"
    assert got["Отчет!3"].evidence["period_basis_source"] == "header"
    assert got["Отчет!4"].evidence["period_basis"] == "ytd"
    assert got["Отчет!7"].evidence["period_basis"] == "period"
    assert got["Первые!2"].evidence["period_basis"] == "ytd"
    assert got["Первые!5"].evidence["period_basis"] == "period"
    book.close()


def test_ltm_numerator_uses_a_full_denominator_window():
    quarters = _quarters(2025, 4)
    facts = _series("e", quarters, ["40", "40", "40", "40"]) + _series(
        "i", quarters, ["-10", "-10", "-10", "-10"]
    )
    short = coverage_ratio(
        metric="icr",
        **_common(
            quarters[:3],
            _series("e", quarters[:3], ["40", "40", "40"])
            + _series("i", quarters[:3], ["-10", "-10", "-10"]),
            [
                _binding(
                    "ebitda",
                    "e",
                    evidence_json=json.dumps(
                        {"period_basis": "ltm", "period_basis_source": "header"}
                    ),
                ),
                _binding("interest", "i"),
            ],
        ),
    )
    assert short["status"] == "partial_window"
    assert short["message"] == PARTIAL_DENOMINATOR
    annual = {
        "axis_id": "Ratios!r1",
        "timeline_id": "Ratios!r1",
        "period_id": "2025",
        "period_index": 0,
        "period_key_base": "2025",
        "grain": "year",
        "period_start": date(2025, 1, 1),
        "period_end": date(2025, 12, 31),
    }
    separate = coverage_ratio(
        metric="icr",
        **_common(
            [annual, *quarters],
            [
                {
                    "row_key": "e",
                    "axis_id": "Ratios!r1",
                    "period_id": "2025",
                    "normalized_value": Decimal(40),
                }
            ]
            + _series("i", quarters, ["-8", "-8", "-8", "-8"]),
            [
                _binding(
                    "ebitda",
                    "e",
                    evidence_json=json.dumps(
                        {"period_basis": "ltm", "period_basis_source": "header"}
                    ),
                ),
                _binding("interest", "i"),
            ],
        ),
    )
    assert separate["status"] == "succeeded"
    assert separate["rows"][0]["value"] == Decimal("1.2500000000")
    months = []
    for index in range(12):
        start = date(2025, index + 1, 1)
        end = (
            date(2025, 12, 31)
            if index == 11
            else date(2025, index + 2, 1) - timedelta(days=1)
        )
        months.append(
            {
                "axis_id": "Debt!r3",
                "timeline_id": "Debt!r3",
                "period_id": f"2025-{index + 1:02d}",
                "period_index": index,
                "grain": "month",
                "period_start": start,
                "period_end": end,
            }
        )
    monthly = coverage_ratio(
        metric="icr",
        **_common(
            months,
            _series("e", months, ["12"] * 12) + _series("i", months, ["-1"] * 12),
            [
                _binding(
                    "ebitda",
                    "e",
                    evidence_json=json.dumps(
                        {"period_basis": "ltm", "period_basis_source": "label"}
                    ),
                ),
                _binding("interest", "i"),
            ],
        ),
    )
    last = monthly["rows"][-1]
    assert last["status"] == "computed"
    assert last["value"] == Decimal("1.0000000000")
    formula = Composed(Side(("ebitda",), ()), Side(("interest",), ()), "period")
    rolled = composed_ratio(
        "icr",
        formula,
        facts=facts,
        bindings=[
            _binding(
                "ebitda",
                "e",
                evidence_json=json.dumps(
                    {"period_basis": "ltm", "period_basis_source": "label"}
                ),
            ),
            _binding("interest", "i"),
        ],
        periods=quarters,
        outflows=frozenset({"interest"}),
    )
    assert rolled["rows"][-1]["status"] == "computed"
    assert rolled["rows"][-1]["value"] == Decimal("1.0000000000")
    assert rolled["rows"][0]["reason"] == "partial_window"


def test_ltm_cfads_adds_interest_and_principal_across_the_same_window():
    from finance_analysis.application.model_types import load_model_types

    quarters = _quarters(2024, 4)
    last = quarters[-1]
    facts = (
        [
            {
                "row_key": "c",
                "axis_id": last["axis_id"],
                "period_id": last["period_id"],
                "normalized_value": Decimal(80),
            }
        ]
        + _series("i", quarters, ["-10", "-10", "-10", "-10"])
        + _series("p", quarters, ["-40", "-40", "-40", "-40"])
    )
    catalog = load_model_types()
    got = coverage_ratio(
        metric="dscr",
        interest_order=catalog.interest_order,
        row_fallbacks=catalog.row_fallbacks,
        **_common(
            quarters,
            facts,
            [
                _binding(
                    "cfads",
                    "c",
                    evidence_json=json.dumps(
                        {"period_basis": "ltm", "period_basis_source": "header"}
                    ),
                ),
                _binding("interest", "i"),
                _binding("principal", "p"),
            ],
        ),
    )
    row = next(item for item in got["rows"] if item["period_id"] == last["period_id"])
    assert row["status"] == "computed"
    assert row["value"] == Decimal("0.4000000000")
    assert set(row["components"]) == {"cfads", "interest", "principal"}


def test_parenthetical_finance_costs_stay_exact_and_do_not_replace_the_period_row():
    rows = [
        _row("flow", "Interest", sheet="Cash flow"),
        _row(
            "stem",
            "Финансовые расходы (процентные расходы), укажите с '+'",
            sheet="Отчет о финансовых результатах",
            parent_label="накопленным итогом за год",
        ),
    ]
    got = _assigned(rows)
    assert got["stem"].concept == "finance_costs"
    assert got["stem"].evidence["match_strength"] == "exact"
    assert got["flow"].concept == "interest"
    assert got["flow"].is_primary


def test_finance_costs_alias_does_not_replace_the_cascade_primary():
    rows = [
        _row("flow", "Interest", sheet="Cash flow"),
        _row(
            "alias",
            "Финансовые расходы",
            sheet="Отчет о финансовых результатах",
            parent_label="накопленным итогом за год",
        ),
    ]
    got = _assigned(rows)
    assert got["alias"].concept == "finance_costs"
    assert got["alias"].evidence["period_basis"] == "ytd"
    assert got["flow"].concept == "interest"
    assert got["flow"].is_primary


def test_quarterly_component_interest_beats_the_cumulative_income_statement():
    periods = ["2024Q1", "2024Q2", "2024Q3", "2024Q4", "2025Q1"]
    calendar = _quarter_calendar(periods)
    cells = {period: f"CF!C{index}" for index, period in enumerate(periods, start=38)}
    # Номер строки 38 совпадает с адресом CF!C38, чтобы формула итога увидела часть.
    source = [
        _formula_link(cell, "flow", period, None, None)
        for period, cell in cells.items()
    ]
    links = source + _prefix_links(periods, cells, choice="IF")
    links.append(
        _formula_link("PL!Z1", "cum", periods[0], "=SUM('Cash flow'!C38:G38)", None)
    )
    rows = [
        _row("flow", "Interest", sheet="Cash flow", row_num=38),
        _row(
            "cum",
            "Interest",
            sheet="Отчет о финансовых результатах",
            row_num=10,
            formula="=SUM('Cash flow'!C38:G38)",
        ),
    ]
    series = {
        "flow": {("ax", period): Decimal(10) for period in periods},
        "cum": {
            ("ax", period): Decimal(10 * (index + 1))
            for index, period in enumerate(periods)
        },
    }
    got = _assigned(rows, periods=series, calendar=calendar, links=links)
    assert got["flow"].evidence.get("role") != "component"
    assert got["cum"].evidence["period_basis"] == "ytd"
    assert got["cum"].evidence["period_basis_source"] == "formula"
    assert got["flow"].is_primary
    assert got["flow"].evidence["selection"] == "period_basis"
    assert got["cum"].is_primary is False


def test_intermediate_heading_keeps_the_block_title_on_every_row():
    rows = [
        _row(
            "title",
            "ОПиУ (указан накопленным итогом за год)",
            sheet="ОПиУ",
            row_num=1,
            kind="abstract",
            block_id="is",
        ),
        _row("rev", "Выручка", sheet="ОПиУ", row_num=3, kind="fact", block_id="is"),
        _row(
            "sub",
            "Прибыль (убыток) от реализации",
            sheet="ОПиУ",
            row_num=8,
            kind="abstract",
            indent=1,
            block_id="is",
        ),
        _row(
            "interest",
            "Проценты",
            sheet="ОПиУ",
            row_num=12,
            kind="fact",
            block_id="is",
            label_path=["Прибыль (убыток) от реализации", "ниже"],
        ),
        _row(
            "next",
            "Движение денежных средств",
            sheet="ОПиУ",
            row_num=40,
            kind="abstract",
        ),
        _row("paid", "Проценты к уплате", sheet="ОПиУ", row_num=41, kind="fact"),
    ]
    got = _assigned(rows)
    assert got["rev"].evidence["period_basis"] == "ytd"
    assert got["rev"].evidence["period_basis_source"] == "header"
    assert got["interest"].evidence["period_basis"] == "ytd"
    assert got["interest"].evidence["period_basis_source"] == "header"
    assert "ОПиУ (указан накопленным итогом за год)" in rows[3]["label_path"]
    assert got["paid"].evidence["period_basis"] == "period"


def test_quarterly_cash_flow_interest_beats_the_cumulative_block():
    rows = [
        _row(
            "title",
            "ОПиУ (указан накопленным итогом за год)",
            sheet="ОПиУ",
            row_num=1,
            kind="abstract",
            block_id="is",
        ),
        _row(
            "sub",
            "Прибыль (убыток) от реализации",
            sheet="ОПиУ",
            row_num=8,
            kind="abstract",
            indent=1,
            block_id="is",
        ),
        _row(
            "cum",
            "Interest",
            sheet="ОПиУ",
            row_num=12,
            kind="fact",
            block_id="is",
            label_path=["Прибыль (убыток) от реализации"],
        ),
        _row("flow", "Interest", sheet="Cash flow", row_num=38, kind="fact"),
    ]
    got = _assigned(rows)
    assert got["cum"].evidence["period_basis"] == "ytd"
    assert got["flow"].evidence["period_basis"] == "period"
    assert got["flow"].is_primary
    assert got["flow"].evidence["selection"] == "period_basis"
    assert got["cum"].is_primary is False


def test_quarter_index_on_another_sheet_uses_the_header_cell():
    periods = ["2024Q1", "2024Q2", "2024Q3", "2024Q4", "2025Q1"]
    source_ids = [f"cf-{period}" for period in periods]
    calendar = _quarter_calendar(periods)
    for period, source_id in zip(periods, source_ids, strict=True):
        calendar[("cf", source_id)] = dict(calendar[("ax", period)])
        calendar[("hdr", f"h-{period}")] = dict(calendar[("ax", period)])
    cells = {
        source_id: f"Cash flow!C{index}"
        for index, source_id in enumerate(source_ids, start=38)
    }
    header_cells = {
        period: f"Календарь!{column}4"
        for period, column in zip(periods, "CDEFG", strict=True)
    }
    links = [
        _formula_link(cell, "flow", source_id, None, None)
        for source_id, cell in cells.items()
    ]
    links.extend(
        _formula_link(header_cells[period], "quarter", f"h-{period}", None, None)
        for period in periods
    )
    grouped: dict[str, list[str]] = {}
    for period, source_id in zip(periods, source_ids, strict=True):
        grouped.setdefault(period[:4], []).append((period, source_id))
    offset = 0
    for year_rows in grouped.values():
        for quarter, (period, _source_id) in enumerate(year_rows, start=1):
            prefix = [cells[source_id] for _period, source_id in year_rows[:quarter]]
            added = "+".join(
                f"'{cell.split('!')[0]}'!{cell.split('!')[1]}" for cell in prefix
            )
            if offset == len(periods) - 1:
                text = f"=IF(Календарь!R4C7={quarter},{added},0)"
            else:
                text = f"=ЕСЛИ({header_cells[period]}={quarter},{added},0)"
            for ref in prefix:
                links.append(
                    _formula_link(f"ОПиУ!G{offset + 10}", "cum", period, text, ref)
                )
            links.append(
                _formula_link(
                    f"ОПиУ!G{offset + 10}", "cum", period, text, header_cells[period]
                )
            )
            offset += 1
    series = {("ax", period): 1 for period in periods}
    assert classify_period_basis(
        _row("cum", "Проценты"), calendar=calendar, links=links, series=series
    ) == (
        "ytd",
        "formula",
    )


def test_quarter_index_prefix_is_ytd_and_a_sum_that_does_not_restart_is_not():
    periods = ["2024Q1", "2024Q2", "2024Q3", "2024Q4", "2025Q1", "2025Q2"]
    calendar = _quarter_calendar(periods)
    cells = {period: f"CF!C{index}" for index, period in enumerate(periods, start=1)}
    source = [
        _formula_link(cell, "flow", period, None, None)
        for period, cell in cells.items()
    ]
    series = {("ax", period): 1 for period in periods}
    growing = _prefix_links(periods, cells, choice=None)
    assert classify_period_basis(
        _row("cum", "Проценты"),
        calendar=calendar,
        links=source + growing,
        series=series,
    ) == (
        "ytd",
        "formula",
    )
    chosen = _prefix_links(periods, cells, choice="IF")
    assert classify_period_basis(
        _row("cum", "Проценты"), calendar=calendar, links=source + chosen, series=series
    ) == (
        "ytd",
        "formula",
    )
    quoted = _prefix_links(periods, cells, choice="QUOTED")
    assert classify_period_basis(
        _row("cum", "Проценты"), calendar=calendar, links=source + quoted, series=series
    ) == (
        "ytd",
        "formula",
    )
    picked = _prefix_links(periods, cells, choice="CHOOSE")
    assert classify_period_basis(
        _row("cum", "Проценты"), calendar=calendar, links=source + picked, series=series
    ) == (
        "ytd",
        "formula",
    )
    carried = []
    for index, period in enumerate(periods):
        for offset in range(index + 1):
            carried.append(
                _formula_link(
                    f"PL!Y{index}", "cum", period, "=SUM(start)", cells[periods[offset]]
                )
            )
    assert classify_period_basis(
        _row("cum", "Проценты"),
        calendar=calendar,
        links=source + carried,
        series=series,
    ) == (
        "period",
        "default",
    )


def _prefix_links(
    periods: list[str], cells: dict[str, str], *, choice: str | None
) -> list[dict]:
    """Первые k периодов года одной строки. Следующий год начинается заново."""

    links = []
    by_year: dict[str, list[str]] = {}
    for period in periods:
        by_year.setdefault(period[:4], []).append(period)
    index = 0
    for year_periods in by_year.values():
        for quarter, period in enumerate(year_periods, start=1):
            prefix = [cells[item] for item in year_periods[:quarter]]
            if choice == "IF":
                added = "+".join(prefix)
                text = f"=IF(Q!H{index + 1}={quarter},{added},0)"
            elif choice == "QUOTED":
                added = "+".join(prefix)
                text = f'=IF(LEFT(Q!H{index + 1},1)="{quarter}",{added},0)'
            elif choice == "CHOOSE":
                branches = []
                for size in range(1, len(year_periods) + 1):
                    branches.append(
                        "+".join(cells[item] for item in year_periods[:size])
                    )
                text = f"=CHOOSE(Q!H{index + 1},{','.join(branches)})"
            elif len(prefix) == 1:
                text = f"={prefix[0]}"
            else:
                text = f"=SUM({prefix[0]}:{prefix[-1]})"
            for ref in prefix:
                links.append(_formula_link(f"PL!Y{index}", "cum", period, text, ref))
            index += 1
    return links


def _rows_of(sheet) -> list[dict]:
    """Строки листа: заголовок в A/B или в объединённой ячейке, числа правее."""

    merged: dict[tuple[int, int], object] = {}
    for block in sheet.merged_cells.ranges:
        value = sheet.cell(block.min_row, block.min_col).value
        for row in range(block.min_row, block.max_row + 1):
            for col in range(block.min_col, block.max_col + 1):
                merged[(row, col)] = value
    found = []
    for index in range(1, sheet.max_row + 1):
        texts = []
        for col in (1, 2):
            value = merged.get((index, col), sheet.cell(index, col).value)
            if isinstance(value, str) and value.strip():
                texts.append(value.strip())
        numbers = [
            sheet.cell(index, col).value
            for col in range(3, sheet.max_column + 1)
            if isinstance(sheet.cell(index, col).value, (int, float))
        ]
        if not texts:
            continue
        key = f"{sheet.title}!{index}"
        if numbers:
            found.append(
                _row(key, texts[0], sheet=sheet.title, row_num=index, kind="fact")
            )
            continue
        found.append(
            _row(key, texts[0], sheet=sheet.title, row_num=index, kind="abstract")
        )
    return found


def _quarter_calendar(periods: list[str]) -> dict:
    found = {}
    for index, period in enumerate(periods):
        year = int(period[:4])
        quarter = int(period[-1])
        start = date(year, 3 * (quarter - 1) + 1, 1)
        end_month = 3 * quarter
        if end_month == 12:
            end = date(year, 12, 31)
        else:
            end = date(year, end_month + 1, 1) - timedelta(days=1)
        found[("ax", period)] = {
            "grain": "quarter",
            "period_start": start,
            "period_end": end,
            "period_index": index,
            "calendar_year": year,
        }
    return found


def _formula_link(
    cell: str, row_key: str, period: str, formula: str | None, ref: str | None
) -> dict:
    return {
        "cell": cell,
        "row_key": row_key,
        "period_id": period,
        "formula": formula,
        "formula_class": "sum" if formula and "SUM" in formula.upper() else "add",
        "ref_cell": ref,
    }


def _running_links(*, reset: bool) -> list[dict]:
    periods = ["2024Q1", "2024Q2", "2024Q3", "2024Q4", "2025Q1", "2025Q2"]
    cells = [f"S!A{index}" for index in range(1, 7)]
    links = [_formula_link(cells[0], "r", periods[0], "=B1", "S!B1")]
    for index in range(1, 6):
        if index == 4 and reset:
            links.append(
                _formula_link(cells[index], "r", periods[index], "=B5", "S!B5")
            )
            continue
        prior = cells[index - 1]
        links.append(
            _formula_link(
                cells[index], "r", periods[index], f"={prior}+B{index}", prior
            )
        )
        links.append(
            _formula_link(
                cells[index], "r", periods[index], f"={prior}+B{index}", f"S!B{index}"
            )
        )
    return links


def test_mapping_indexes_period_graph_once_for_each_snapshot(monkeypatch):
    import finance_analysis.domain.periods.period_basis as period_basis  # noqa: PLR0402
    from finance_analysis.domain.mapping import Assignment
    from finance_analysis.domain.mapping.matching.mapping import _mark_basis

    periods = ["2024Q1", "2024Q2", "2024Q3", "2024Q4", "2025Q1", "2025Q2"]
    calendar = _quarter_calendar(periods)
    values = {("ax", period): 1 for period in periods}
    labels = {"r": "Выручка", "other": "Проценты"}
    # Same cells/row keys in separate snapshots. Links still take precedence over facts.
    facts = [{"cell_id": "S!A1", "row_key": "wrong", "period_id": "2025Q1"}]
    indexed = []
    formulas_checked = []
    locate = period_basis._located
    formulas = period_basis._formulas

    def track_locations(links, facts=None):
        indexed.append(id(links))
        return locate(links, facts)

    def track_formulas(links, row_key):
        formulas_checked.append((row_key, [link["row_key"] for link in links]))
        return formulas(links, row_key)

    combos = [
        _running_links(reset=True),
        _running_links(reset=False),
        list(reversed(_running_links(reset=True))),
    ]
    combos = [
        links + [_formula_link("Лист!A1", "extra", "2024Q1", "=1", None)]
        for links in combos
    ]
    expected = [
        [
            classify_period_basis(
                _row(key, label),
                calendar=calendar,
                links=links,
                series=values,
                facts=facts,
            )
            for key, label in labels.items()
        ]
        for links in combos
    ]
    assert expected[0][0] == ("ytd", "formula")
    assert expected[1][0] == ("period", "default")
    monkeypatch.setattr(period_basis, "_located", track_locations)
    monkeypatch.setattr(period_basis, "_formulas", track_formulas)
    for links, result in zip(combos, expected, strict=True):
        draft = [
            (
                _row(key, label),
                Assignment(None, "unknown", "inferred", False, None, "normal"),
            )
            for key, label in labels.items()
        ]
        _mark_basis(draft, dict.fromkeys(labels, values), calendar, links, facts)
        assert [
            (item.evidence["period_basis"], item.evidence["period_basis_source"])
            for _, item in draft
        ] == result
    assert indexed == [id(links) for links in combos]
    assert formulas_checked
    assert all(
        all(found == expected_key for found in checked)
        for expected_key, checked in formulas_checked
    )


class _CountedRows(list):
    visits = 0

    def __iter__(self):
        for item in super().__iter__():
            self.visits += 1
            yield item


def _graph_visits(size, label):
    from finance_analysis.domain.mapping import Assignment
    from finance_analysis.domain.mapping.matching.mapping import _mark_basis

    keys = [f"r{i}" for i in range(size)]
    calendar = _quarter_calendar(["2024Q1", "2024Q2"])
    series = dict.fromkeys(calendar, 1)
    links = _CountedRows(
        _formula_link(f"S!C{i}", key, "2024Q2", "=D1", "S!D1")
        for i, key in enumerate(keys)
    )
    facts = _CountedRows(
        {"cell_id": f"S!D{i}", "row_key": key, "period_id": "2024Q1"}
        for i, key in enumerate(keys)
    )
    draft = [
        (
            _row(key, label),
            Assignment(None, "unknown", "inferred", False, None, "normal"),
        )
        for key in keys
    ]
    _mark_basis(draft, dict.fromkeys(keys, series), calendar, links, facts)
    return links.visits, facts.visits


def test_mapping_scans_global_edges_and_facts_linearly_only_for_formulas():
    assert _graph_visits(16, "EBITDA last 12 months") == (0, 0)
    assert _graph_visits(16, "Выручка за 12 месяцев") == (0, 0)
    assert _graph_visits(16, "Выручка") == (32, 16)
    assert _graph_visits(32, "Revenue") == (64, 32)


def test_period_index_keeps_first_formula_all_references_and_last_location():
    from finance_analysis.domain.periods import PeriodBasisResolver

    cell = "Отчёт!G42"
    first = _formula_link(cell, "r", "2024Q2", "=D42+E42", "Отчёт!D42")
    last = _formula_link(cell, "r", "2024Q3", "=F42", "Отчёт!F42")
    other = _formula_link("Data!B3", "other", "2024Q1", "=B2", "Data!B2")
    facts = [{"cell_id": cell, "row_key": "wrong", "period_id": "2023Q1"}]
    for left, right in ((first, last), (last, first)):
        index = PeriodBasisResolver([left, other, left, right], facts)
        assert index.located[cell] == ("r", right["period_id"])
        assert index.formulas("r") == {
            left["period_id"]: [
                {
                    "cell": cell,
                    "period_id": left["period_id"],
                    "formula": left["formula"],
                    "formula_class": left["formula_class"],
                    "refs": {"Отчёт!D42", "Отчёт!F42"},
                }
            ]
        }
