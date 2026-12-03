import pytest
from engine.screener import calc_dual_drawdown, diff_screener_hits, resolve_symbol_aliases


def test_four_alias_routes_and_priority():
    a = dict(symbol="US:NVDA", ticker="NVDA", name_en="NVIDIA", name_zh="英伟达", pinyin_initials="ywd")
    b = dict(a, symbol="US:LAB", ticker="LAB", name_en="NVDA Lab", name_zh="实验", pinyin_initials="sy")
    for query in (" us:nvda ", "nViDia", "英伟达", "YWD"):
        assert resolve_symbol_aliases(query, [b, a]) == [a]
    assert resolve_symbol_aliases("nvda", [b, a]) == [a, b]
    assert resolve_symbol_aliases("  ", [a]) == []


def test_drawdown_units_order_and_bad_quotes():
    bars = [dict(high=125, low=105, close=110), dict(high=108, low=90, close=99)]
    d = calc_dual_drawdown(bars)
    assert d["close_to_close_drawdown_pct"] == pytest.approx(10)
    assert d["high_to_low_drawdown_pct"] == pytest.approx(28)
    # 后一根创新高，不能回头套用前一根的低价。
    rising = [dict(high=10, low=10, close=10), dict(high=20, low=20, close=20)]
    assert calc_dual_drawdown(rising)["high_to_low_drawdown_pct"] == 0
    assert calc_dual_drawdown([])["close_to_close_drawdown_pct"] == 0
    with pytest.raises(ValueError):
        calc_dual_drawdown([dict(high=2, low=0, close=1)])


def test_hit_changes_and_missing_reason():
    d = diff_screener_hits(["A", "B", "C"], ["B", "D", "D"], {"A": "回撤超限"})
    assert d == {"added": ["D"], "removed": [{"symbol": "A", "reason": "回撤超限"},
                                           {"symbol": "C", "reason": "原因未提供"}]}
    assert diff_screener_hits([], [], {}) == {"added": [], "removed": []}
