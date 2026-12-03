from engine.replay_window import visible_bars_as_of


def test_replay_cutoff_is_inclusive_and_isolated():
    bars = [{"time": "2025-11-26", "close": 2}, {"time": "2025-11-28", "close": 4}]
    assert visible_bars_as_of(bars, "2025-11-25") == []
    assert visible_bars_as_of([], "2025-11-27") == []
    assert visible_bars_as_of(bars, "2025-11-27") == bars[:1]
    visible = visible_bars_as_of(bars, "2025-11-28")
    assert visible == bars
    visible[0]["close"] = 0
    assert bars[0]["close"] == 2
