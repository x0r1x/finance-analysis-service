"""Peer rows and decision targets use different notions of identity."""

from finance_analysis.application.compare import _row_pairs
from finance_analysis.application.service.loads.ingestion import _decision_targets


def _row(key, number, code=None):
    return {
        "binding_key": key,
        "sheet": "Profit",
        "row_num": number,
        "block_id": "Profit!r3",
        "line_code": code,
        "label_path_json": '["Прочие расходы"]',
        "label": "Лизинговые платежи",
    }


def test_reordered_peers_and_ambiguous_layout():
    left = {"a": _row("a", 12), "b": _row("b", 21)}
    right = {"y": _row("y", 21), "x": _row("x", 12)}
    assert _row_pairs(left, right) == {"x": "a", "y": "b"}
    right["z"] = _row("z", 12)
    assert _row_pairs(left, right) == {"y": "b"}


def test_statement_line_conflict_is_a_real_change():
    left = {"a": _row("a", 12, "стр. 4129")}
    right = {"x": _row("x", 12, "стр. 4229")}
    assert _row_pairs(left, right) == {}
    assert _row_pairs(left, {"x": _row("x", 12, "КОД 4129")}) == {"x": "a"}


def test_only_active_phases_are_targets():
    event = {"type": "phase.set", "target": "CF!r3+2028", "binding_key": "CF!r3+2028"}
    # Defensive check on old logs. A null phase is not a valid public write.
    events = [
        {**event, "seq": 1, "value": "operation"},
        {**event, "seq": 2, "value": None},
        {"type": "unit.set", "seq": 3, "target": "row", "value": "money"},
    ]
    assert _decision_targets(events) == (frozenset({"row"}), set())
