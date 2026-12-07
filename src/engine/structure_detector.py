"""Stage 03 · 核心几何引擎：Python 拐点几何卡尺、缺口带、MM 等距测算与锚点分歧日计算器.

设计铁律（对齐 docs/ARCHITECTURE.md 与 docs/PRODUCT_VISION.md）：
1. 固定代码管“算与量卡尺”，大模型管“读、辩与选画笔”：
   所有局部波峰 Swing High (H1..Hn)、局部波谷 Swing Low (L1..Ln)、缺口带 (GAP) 与
   0% / 50% / 100% Measured Move (MM) 价格 100% 由本模块确定性算出，彻底杜绝大模型凭空猜坐标悬空穿模。
2. 严防事后诸葛亮（右侧确认滞后透明化）：
   每个局部拐点显式记录 confirmed_time（需等待右侧 right_span 根 K 线走完才能真正确认），为周末遮罩盲测埋下伏笔。
3. 人机共编零 Token 较真：
   当用户把 AI 趋势线锚点拖到隔壁长下影线另存为灰色虚线 (is_user_fork=True) 时，
   由 find_trendline_divergence() 纯 Python 算出哪一天收盘首次出现「AI 蓝线跌破 vs 用户灰虚线未跌破」分歧。
"""

from __future__ import annotations

from typing import Any

BarDict = dict[str, Any]


def make_swing_point(
    prefix: str,
    seq: int,
    bar_index: int,
    bar_time: str,
    price: float,
    confirmed_time: str,
) -> dict[str, Any]:
    """组装一颗紧贴 K 线真实针尖的标准局部拐点字典（已写好，盲写时可直接调用）."""
    # 为什么这么写：统一封装 H1/L1 命名、价格两位小数取整与 confirmed_time 滞后字段，避免下游卡尺、画笔与评测脚本各造各的字段名。
    return {
        "id": f"{prefix}{seq}",
        "kind": "swing_high" if prefix == "H" else "swing_low",
        "bar_index": int(bar_index),
        "time": str(bar_time),
        "price": round(float(price), 2),
        "confirmed_time": str(confirmed_time),
    }


# =====================================================================
# 积木 1（Stage 03 · Step 3.1 【红区全函数盲写】）：detect_swing_points
# =====================================================================
def detect_swing_points(
    bars: list[BarDict],
    left_span: int = 3,
    right_span: int = 3,
) -> dict[str, list[dict[str, Any]]]:
    """扫描 K 线序列，提取严格高于/低于左右邻居的真实针尖波峰 (H1, H2...) 与波谷 (L1, L2...)."""
    if left_span < 1 or right_span < 1 or len(bars) < left_span + right_span + 1:
        return {"swing_highs": [], "swing_lows": []}

    swing_highs: list[dict[str, Any]] = []
    swing_lows: list[dict[str, Any]] = []

    highs = [float(b["high"]) for b in bars]
    lows = [float(b["low"]) for b in bars]
    for i in range(left_span, len(bars) - right_span):
        cur_high = highs[i]
        cur_low = lows[i]
        confirmed_time = str(bars[i + right_span]["time"])
        left_hi = max(highs[i - left_span : i])
        right_hi = max(highs[i + 1 : i + 1 + right_span])
        if cur_high > left_hi and cur_high > right_hi:
            swing_highs.append(
                make_swing_point(
                    prefix="H",
                    seq=len(swing_highs) + 1,
                    bar_index=i,
                    bar_time=str(bars[i]["time"]),
                    price=cur_high,
                    confirmed_time=confirmed_time,
                )
            )
        left_lo = min(lows[i - left_span : i])
        right_lo = min(lows[i + 1 : i + 1 + right_span])
        if cur_low < left_lo and cur_low < right_lo:
            swing_lows.append(
                make_swing_point(
                    prefix="L",
                    seq=len(swing_lows) + 1,
                    bar_index=i,
                    bar_time=str(bars[i]["time"]),
                    price=cur_low,
                    confirmed_time=confirmed_time,
                )
            )

    return {"swing_highs": swing_highs, "swing_lows": swing_lows}


# =====================================================================
# 积木 2：真实影线缺口带提取与回补追踪 —— detect_price_gaps
# =====================================================================
def detect_price_gaps(
    bars: list[BarDict],
    min_gap_pct: float = 1.2,
) -> list[dict[str, Any]]:
    """扫描相邻两根 K 线上下影线完全不重叠的真实价格缺口带 (GAP_01, GAP_02...) 并检测后续是否回补."""
    # 为什么这么写：用全影线不重叠 (cur_low > prev_high) 而非仅比较 open/prev_close，才能真正标出画布上未被回踩封死的真空缺口带。
    if len(bars) < 2:
        return []

    gaps: list[dict[str, Any]] = []
    for i in range(1, len(bars)):
        prev_bar = bars[i - 1]
        cur_bar = bars[i]
        prev_high = float(prev_bar["high"])
        prev_low = float(prev_bar["low"])
        cur_high = float(cur_bar["high"])
        cur_low = float(cur_bar["low"])

        if prev_high > 0 and cur_low > prev_high:
            gap_pct = (cur_low - prev_high) / prev_high * 100
            if gap_pct >= min_gap_pct:
                filled_bar = next(
                    (bars[j]["time"] for j in range(i + 1, len(bars)) if float(bars[j]["low"]) <= prev_high),
                    None,
                )
                gaps.append(
                    {
                        "id": f"GAP_{len(gaps) + 1:02d}",
                        "direction": "up",
                        "start_time": str(prev_bar["time"]),
                        "gap_bar_time": str(cur_bar["time"]),
                        "end_time": str(filled_bar or bars[-1]["time"]),
                        "low_price": round(prev_high, 2),
                        "high_price": round(cur_low, 2),
                        "gap_pct": round(gap_pct, 2),
                        "filled": filled_bar is not None,
                        "filled_time": filled_bar,
                    }
                )
        elif prev_low > 0 and cur_high < prev_low:
            gap_pct = (cur_high - prev_low) / prev_low * 100
            if abs(gap_pct) >= min_gap_pct:
                filled_bar = next(
                    (bars[j]["time"] for j in range(i + 1, len(bars)) if float(bars[j]["high"]) >= prev_low),
                    None,
                )
                gaps.append(
                    {
                        "id": f"GAP_{len(gaps) + 1:02d}",
                        "direction": "down",
                        "start_time": str(prev_bar["time"]),
                        "gap_bar_time": str(cur_bar["time"]),
                        "end_time": str(filled_bar or bars[-1]["time"]),
                        "low_price": round(cur_high, 2),
                        "high_price": round(prev_low, 2),
                        "gap_pct": round(gap_pct, 2),
                        "filled": filled_bar is not None,
                        "filled_time": filled_bar,
                    }
                )

    return gaps


# =====================================================================
# 积木 3：等距目标测算尺 —— calc_measured_move_levels
# =====================================================================
def calc_measured_move_levels(
    anchor_start_price: float,
    anchor_end_price: float,
) -> dict[str, float]:
    """根据等距测算起点 (0%) 与一倍目标终点 (100%)，精确计算 0% / 50% / 100% MM 三档水平位."""
    # 为什么这么写：把等距目标算术独立成无副作用纯函数，供 build_structure_caliper 与 canvas_tools 共同复用，保证前后端刻度完全一致。
    start_p = float(anchor_start_price)
    end_p = float(anchor_end_price)
    span = end_p - start_p
    return {
        "0%": round(start_p, 2),
        "50%": round(start_p + 0.5 * span, 2),
        "100%": round(end_p, 2),
        "span": round(span, 2),
    }


# =====================================================================
# 积木 4：价格行为全结构几何卡尺总装 —— build_structure_caliper
# =====================================================================
def build_structure_caliper(
    symbol: str,
    bars: list[BarDict],
    lookback: int = 68,
    left_span: int = 3,
    right_span: int = 3,
) -> dict[str, Any]:
    """在最近 lookback 根 K 线窗口内提取波峰波谷、震荡箱体、缺口带、突破柱与 MM 目标尺供 Agent 2.0 选用."""
    # 为什么这么写：把原始 OHLCV 压缩成带编号的结构化几何卡尺 JSON（并建立 anchors_by_id 索引），既大幅压缩 Token 又彻底锁死大模型坐标基准。
    if not bars:
        return {
            "symbol": symbol,
            "window_bars": 0,
            "swing_highs": [],
            "swing_lows": [],
            "gaps": [],
            "anchors_by_id": {},
            "trading_range": None,
            "support_pair": None,
            "breakout_bar": None,
            "measured_move": None,
            "context_summary": "暂无足够 K 线提取结构",
        }

    window = bars[-lookback:] if len(bars) > lookback else list(bars)
    swings = detect_swing_points(window, left_span=left_span, right_span=right_span)
    swing_highs = swings["swing_highs"]
    swing_lows = swings["swing_lows"]
    gaps = detect_price_gaps(window)

    anchors_by_id: dict[str, dict[str, Any]] = {}
    for pt in [*swing_highs, *swing_lows]:
        anchors_by_id[pt["id"]] = pt

    # 提取主震荡箱体 (spike to TR)：优先聚合前段核心波峰与波谷形成箱体上下沿
    trading_range: dict[str, Any] | None = None
    support_pair: list[dict[str, Any]] | None = None
    breakout_bar: dict[str, Any] | None = None
    measured_move: dict[str, Any] | None = None

    if swing_highs and swing_lows:
        core_lows = swing_lows[:2] if len(swing_lows) >= 2 else swing_lows
        last_core_low_time = core_lows[-1]["time"]
        core_highs = [h for h in swing_highs if h["time"] <= last_core_low_time] or swing_highs[:2]
        # 纳入紧邻第二个波谷右侧的最后一次反抽高点（如箱体末端测试高点）
        after_highs = [h for h in swing_highs if h["time"] > last_core_low_time]
        if after_highs:
            core_highs = [*core_highs, after_highs[0]]

        tr_low = round(min(float(x["price"]) for x in core_lows), 2)
        tr_high = round(max(float(x["price"]) for x in core_highs), 2)
        tr_start = min(core_lows[0]["time"], core_highs[0]["time"])
        if gaps and gaps[0]["gap_bar_time"] < tr_start:
            tr_start = gaps[0]["gap_bar_time"]
        tr_end = max(core_lows[-1]["time"], core_highs[-1]["time"])

        trading_range = {
            "id": "TR_01",
            "start_time": tr_start,
            "end_time": tr_end,
            "low_price": tr_low,
            "high_price": tr_high,
            "height": round(tr_high - tr_low, 2),
        }

        if len(swing_lows) >= 2:
            support_pair = [swing_lows[0], swing_lows[1]]
        else:
            first_bar = window[0]
            support_pair = [
                {"id": "L0", "time": first_bar["time"], "price": round(float(first_bar["low"]), 2)},
                swing_lows[0],
            ]

        # 扫描箱体结束后的有效收盘突破 / 跌破脉冲柱 (BO)
        post_bars = [b for b in window if b["time"] > tr_end]
        bo_down = next((b for b in post_bars if float(b["close"]) < tr_low), None)
        bo_up = next((b for b in post_bars if float(b["close"]) > tr_high), None)
        box_h = max(round(tr_high - tr_low, 2), 1.0)

        if bo_down is not None:
            breakout_bar = {
                "id": "BO_01",
                "direction": "down",
                "bar_time": bo_down["time"],
                "price": round(float(bo_down["high"]), 2),
                "close": round(float(bo_down["close"]), 2),
                "text": f"▼ BO 跌破箱体 (${bo_down['close']})",
            }
            target_100 = round(tr_low - box_h, 2)
            mm_levels = calc_measured_move_levels(tr_low, target_100)
            measured_move = {
                "id": "MM_01",
                "direction": "down",
                "anchor_start": {"time": tr_end, "price": tr_low},
                "anchor_end": {"time": window[-1]["time"], "price": target_100},
                "levels_detail": mm_levels,
            }
        elif bo_up is not None:
            breakout_bar = {
                "id": "BO_01",
                "direction": "up",
                "bar_time": bo_up["time"],
                "price": round(float(bo_up["low"]), 2),
                "close": round(float(bo_up["close"]), 2),
                "text": f"▲ BO 突破箱体 (${bo_up['close']})",
            }
            target_100 = round(tr_high + box_h, 2)
            mm_levels = calc_measured_move_levels(tr_high, target_100)
            measured_move = {
                "id": "MM_01",
                "direction": "up",
                "anchor_start": {"time": tr_end, "price": tr_high},
                "anchor_end": {"time": window[-1]["time"], "price": target_100},
                "levels_detail": mm_levels,
            }
        else:
            last_b = window[-1]
            breakout_bar = {
                "id": "H2_01",
                "direction": "up" if float(last_b["close"]) >= (tr_low + tr_high) / 2 else "down",
                "bar_time": swing_lows[-1]["time"],
                "price": swing_lows[-1]["price"],
                "close": round(float(last_b["close"]), 2),
                "text": f"▲ {swing_lows[-1]['id']} 支撑确认",
            }
            mm_levels = calc_measured_move_levels(tr_low, tr_high)
            measured_move = {
                "id": "MM_01",
                "direction": "range",
                "anchor_start": {"time": tr_start, "price": tr_low},
                "anchor_end": {"time": window[-1]["time"], "price": tr_high},
                "levels_detail": mm_levels,
            }

    first_close = float(window[0]["close"])
    last_close = float(window[-1]["close"])
    net_pct = round((last_close - first_close) / first_close * 100, 2) if first_close > 0 else 0.0
    if breakout_bar and breakout_bar["direction"] == "down":
        regime_zh = f"高位宽幅箱体震荡后向下破位释放（区间净变动 {net_pct:+.2f}%）"
    elif breakout_bar and breakout_bar["direction"] == "up":
        regime_zh = f"箱体蓄势后向上突破延伸（区间净变动 {net_pct:+.2f}%）"
    else:
        regime_zh = f"宽幅箱体区间拉锯博弈（区间净变动 {net_pct:+.2f}%）"

    return {
        "symbol": symbol,
        "window_start": window[0]["time"],
        "window_end": window[-1]["time"],
        "as_of_bar_time": window[-1]["time"],
        "window_bars": len(window),
        "swing_highs": swing_highs,
        "swing_lows": swing_lows,
        "gaps": gaps,
        "anchors_by_id": anchors_by_id,
        "trading_range": trading_range,
        "support_pair": support_pair,
        "breakout_bar": breakout_bar,
        "measured_move": measured_move,
        "context_summary": f"Context: {symbol.replace('US:', '')} 近{len(window)}日 · {regime_zh}",
    }


# =====================================================================
# 积木 5（Step 3.3）：AI 蓝线 vs 用户灰虚线破位分歧日计算 —— find_trendline_divergence
# =====================================================================
def line_price_at_index(
    idx1: int,
    price1: float,
    idx2: int,
    price2: float,
    target_idx: int,
) -> float:
    """直线方程 y = price1 + slope * (target_idx - idx1)：计算任意第 target_idx 根 K 线处的趋势线理论价格."""
    # 为什么这么写：K 线画布横轴按交易日槽位下标等距排布（跳过周末休市），斜率必须对 bar_index 求值而不是自然日天数，否则跨周末会算歪。
    if idx2 == idx1:
        return round(float(price2), 2)
    slope = (float(price2) - float(price1)) / (idx2 - idx1)
    return round(float(price1) + slope * (target_idx - idx1), 2)


def build_divergence_report(
    bar: BarDict,
    bar_index: int,
    close_price: float,
    ai_val: float,
    user_val: float,
) -> dict[str, Any]:
    """将首次出现破位结论分歧的 K 线打包成前端可直接跳转高亮的报告字典（已写好，盲写时可直接调用）."""
    # 为什么这么写：统一收口双态破位判定与人话结论文案，避免分歧查找函数既算数学又拼长段中文提示，保持单一职责。
    ai_broken = close_price < ai_val
    user_broken = close_price < user_val
    if ai_broken and not user_broken:
        verdict = (
            f"在 {bar['time']} 收盘 (${close_price:.2f})：已跌破 AI 陡峭原线 (${ai_val:.2f})，"
            f"但仍守在你的灰色虚线 (${user_val:.2f}) 上方！"
        )
    else:
        verdict = (
            f"在 {bar['time']} 收盘 (${close_price:.2f})：已率先跌破你的灰色虚线 (${user_val:.2f})，"
            f"而 AI 原线 (${ai_val:.2f}) 尚未跌破。"
        )
    return {
        "has_divergence": True,
        "bar_time": str(bar["time"]),
        "bar_index": int(bar_index),
        "close": round(close_price, 2),
        "ai_line_price": round(ai_val, 2),
        "user_line_price": round(user_val, 2),
        "ai_broken": ai_broken,
        "user_broken": user_broken,
        "verdict": verdict,
    }


def find_trendline_divergence(
    bars: list[BarDict],
    ai_line: dict[str, Any],
    user_line: dict[str, Any],
) -> dict[str, Any] | None:
    """遍历 K 线收盘价，找出 AI 原趋势线与用户手调灰虚线首次产生『跌破 vs 未跌破』分歧的那根 K 线."""
    if not bars:
        return None
    ai_p1 = ai_line.get("p1") or {}
    ai_p2 = ai_line.get("p2") or {}
    u_p1 = user_line.get("p1") or {}
    u_p2 = user_line.get("p2") or {}

    idx_by_time = {str(b["time"]): idx for idx, b in enumerate(bars)}
    needed_times = [ai_p1.get("time"), ai_p2.get("time"), u_p1.get("time"), u_p2.get("time")]
    if any(not t or str(t) not in idx_by_time for t in needed_times):
        return None

    ai_i1 = idx_by_time[str(ai_p1["time"])]
    ai_i2 = idx_by_time[str(ai_p2["time"])]
    u_i1 = idx_by_time[str(u_p1["time"])]
    u_i2 = idx_by_time[str(u_p2["time"])]

    ai_pr1, ai_pr2 = float(ai_p1["price"]), float(ai_p2["price"])
    u_pr1, u_pr2 = float(u_p1["price"]), float(u_p2["price"])

    if ai_i1 > ai_i2:
        ai_i1, ai_i2 = ai_i2, ai_i1
        ai_pr1, ai_pr2 = ai_pr2, ai_pr1
    if u_i1 > u_i2:
        u_i1, u_i2 = u_i2, u_i1
        u_pr1, u_pr2 = u_pr2, u_pr1

    start_idx = max(min(ai_i2, u_i2), max(ai_i1, u_i1))
    for i in range(start_idx, len(bars)):
        close_p = float(bars[i]["close"])
        ai_val = line_price_at_index(ai_i1, ai_pr1, ai_i2, ai_pr2, i)
        user_val = line_price_at_index(u_i1, u_pr1, u_i2, u_pr2, i)
        if (close_p < ai_val) != (close_p < user_val):
            return build_divergence_report(bars[i], i, close_p, ai_val, user_val)
    return None
