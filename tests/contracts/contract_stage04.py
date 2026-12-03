import pytest
from engine.strategy_runner import build_action_delta, run_dual_ma_strategy


def test_first_visible_signal_uses_history_and_next_open():
    closes = [10] * 59 + [9, 12, 8]
    bars = [{"time": str(i), "open": 11, "close": c} for i, c in enumerate(closes)]
    signals = run_dual_ma_strategy(bars, display_window=2, short_win=1, long_win=2)["signals"]
    assert [(s["side"], s["signal_idx"], s["fill_idx"], s["fill_price"]) for s in signals] == [
        ("buy", 60, 61, 11), ("sell", 61, None, None)]
    assert run_dual_ma_strategy(bars[:1])["signals"] == []


def test_empty_window_and_invalid_ma_lengths():
    assert run_dual_ma_strategy([])["signals"] == []
    with pytest.raises(ValueError):
        run_dual_ma_strategy([], short_win=20, long_win=5)


def test_delta_identity_and_no_churn():
    buy = {"signal_idx": 8, "side": "buy"}
    sell = {"signal_idx": 32, "side": "sell"}
    new_buy = {"signal_idx": 41, "side": "buy"}
    d = build_action_delta([buy, sell], [dict(sell, fill_idx=33), new_buy], 50, 30, "trial")
    assert (d["object_id"], d["window_from"], d["window_to"]) == ("trial", 50, 30)
    assert d["added"] == [new_buy] and d["removed"] == [buy]
    assert 0 < len(d["summary"]) <= 100
    same = build_action_delta([sell], [sell], 30, 30, "trial")
    assert same["added"] == same["removed"] == []
