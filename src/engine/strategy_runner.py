def run_dual_ma_strategy(bars, display_window=50, warmup_bars=60, short_win=5, long_win=20) -> dict:
    """对升序日线的收盘价计算快慢简单均线，返回 {"signals": [...]}。

    边界：只展示末 display_window 根信号，最多向前预取 warmup_bars 根；完整均线和前一日均线齐备才判交叉。
    契约：快线上穿（前值 <=、当日 >）给 buy，下穿（前值 >=、当日 <）给 sell。每项含 side、signal_idx、fill_idx、fill_price。
    数据结构：索引均为整个输入的零基索引。T 日收盘确认，T+1 日开盘模拟成交。末日信号的成交字段均为 None。
    异常：空样本返回空 signals；窗口非正、预热为负或 short_win >= long_win 时抛 ValueError。
    """
    raise NotImplementedError("Stage 04：请依据契约独立实现")


def build_action_delta(prev_signals, new_signals, window_from, window_to, object_id) -> dict:
    """生成按时间顺序列出 added 和 removed 的简短差量账本。

    契约：返回 object_id、window_from、window_to、added、removed、summary。窗口值为交易日数。
    数据结构：信号以 (signal_idx, side) 标识，相同标识不会因位置或成交字段变化而误报新增。保留差集条目的完整字典。
    边界：相同信号集给两个空列表。summary 是 1–100 字的说明，不复制整段行情。
    """
    raise NotImplementedError("Stage 04：请依据契约独立实现")
