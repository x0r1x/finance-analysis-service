"""Impact берёт кэш и не выдумывает внешнюю ячейку."""

import pytest

from finance_analysis.application.analyses.evidence import origins
from finance_analysis.application.impact import impact_view
from finance_analysis.domain.findings import AuditInput
from finance_analysis.domain.kernel import NotFound


def test_impact_uses_cached_values_and_does_not_invent_external():
    chain = {
        "source": "builder",
        "direction": "precedents",
        "depth": 2,
        "items": [
            {
                "origin": "S!A1",
                "nodes": [
                    {"node_id": "S!A1", "depth": 0, "formula": "=B1"},
                    {
                        "node_id": "S!B1",
                        "depth": 1,
                        "formula": "1",
                        "cached_value": "5",
                        "row_key": "row",
                    },
                ],
                "edges": [{"source": "S!A1", "target": "S!B1"}],
            }
        ],
    }
    bare = impact_view(chain, {}, [], "S!A1")
    assert bare["drivers"] == [
        {
            "node_id": "S!B1",
            "row_key": "row",
            "formula": "1",
            "cached_value": "5",
            "depth": 1,
        }
    ]
    assert bare["external"] == []
    assert bare["warnings"] == [{"code": "external_not_in_trace", "params": {}}]

    linked = {
        "source": "graph_links",
        "direction": "precedents",
        "depth": 1,
        "items": [
            {
                "cell_id": "S!A1",
                "precedents": [{"cell_id": "S!B1", "value": "9", "row_key": "row"}],
            }
        ],
    }
    fallback = impact_view(
        linked, {}, [{"fingerprint": "fp", "locations": [{"cell_id": "S!B1"}]}], "row"
    )
    assert fallback["drivers"][0]["cached_value"] == "9"
    assert fallback["findings"] == ["fp"]
    assert fallback["warnings"] == [{"code": "external_not_in_trace", "params": {}}]

    marked = {
        "source": "builder",
        "direction": "precedents",
        "depth": 1,
        "items": [
            {
                "edges": [
                    {
                        "kind": "external_workbook",
                        "source": "S!A1",
                        "target": "Other!A1",
                    }
                ]
            }
        ],
    }
    external = impact_view(marked, {}, [], "S!A1")
    assert external["external"][0]["kind"] == "external_workbook"
    assert external["warnings"] == []

    class Link:
        refs = ("[Other]Sheet!A1",)
        formula = None
        formula_class = None

    quoted = {
        "source": "builder",
        "items": [
            {
                "origin": "S!A1",
                "nodes": [{"node_id": "S!B1", "depth": 1, "formula": "=1"}],
                "edges": [{"kind": "ref", "source": "S!A1", "target": "S!B1"}],
            }
        ],
    }
    named = impact_view(
        quoted, {"S!A1": Link()}, [], "S!A1", {"S!B1": {"value_raw": "5"}}
    )
    assert named["drivers"][0]["cached_value"] == "5"
    assert named["external"] == [{"cell_id": "S!A1", "ref": "[Other]Sheet!A1"}]
    assert named["warnings"] == []
    unclassified = impact_view(quoted, {}, [], "S!A1")
    assert unclassified["external"] == []
    assert unclassified["warnings"] == [{"code": "external_not_in_trace", "params": {}}]


def test_unknown_cell_is_not_an_empty_impact():
    data = AuditInput(
        facts=[{"row_key": "row", "cell_id": "S!A1"}],
        links=[{"cell": "S!B1", "row_key": "row"}],
    )
    assert origins(data, {"cell_id": "S!A1"}) == ["S!A1"]
    assert origins(data, {"cell_id": "S!B1"}) == ["S!B1"]
    with pytest.raises(NotFound):
        origins(data, {"cell_id": "NotACell!A1"})
