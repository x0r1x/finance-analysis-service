"""Скрипты очереди лежат в пакете, а не строкой в Python."""

from importlib.resources import files

from finance_analysis.adapters.queue.broker import fairness

_NAMES = (
    "admit",
    "rollback",
    "settle",
    "complete",
    "release",
    "claim",
    "park",
    "release_claim",
)


def test_queue_lua_ships_inside_the_package():
    root = files("finance_analysis.adapters.queue")
    for name in _NAMES:
        path = root.joinpath("lua", f"{name}.lua")
        assert path.is_file()
        body = path.read_text(encoding="utf-8")
        assert "redis.call" in body
        assert fairness._lua(name) == body
        assert fairness._lua(name) is fairness._lua(name)
    admit = fairness._lua("admit")
    assert "INCR" in admit
    assert "LPOP" not in admit
    assert "LPOP" in fairness._lua("release")
