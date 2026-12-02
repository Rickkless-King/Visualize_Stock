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
    """组装一颗紧贴 K 线真实针尖的标准局部拐点字典（已写好，直接调用即可）."""
    return {
        "id": f"{prefix}{seq}",
        "kind": "swing_high" if prefix == "H" else "swing_low",
        "bar_index": int(bar_index),
        "time": str(bar_time),
        "price": round(float(price), 2),
        "confirmed_time": str(confirmed_time),
    }


# =====================================================================
# 积木 1（Step 3.1）：局部波峰波谷拐点提取器 —— detect_swing_points
# =====================================================================
def detect_swing_points(
    bars: list[BarDict],
    left_span: int = 3,
    right_span: int = 3,
) -> dict[str, list[dict[str, Any]]]:
    """扫描 K 线序列，提取严格高于/低于左右邻居的真实针尖波峰 (H1, H2...) 与波谷 (L1, L2...).

    🔗 全链路位置：
      • 谁触发我：你在网页抽屉点击『📐 拐点几何卡尺』或对右侧 Agent 说『把近三个月走势分三步边讲边画给我』 -> build_structure_caliper() 调用我；
      • 上游传什么进来：按时间升序的 K 线列表 bars（如近 68 根 NVDA 日线），以及左右邻居观察窗 left_span=3、right_span=3；
      • 我的返回值交给谁：把算准的波峰/波谷字典喂给 Agent 2.0 的侦察工具 inspect_structure_caliper，彻底杜绝大模型凭空猜价格悬空画线！
    """
    if len(bars) < left_span + right_span + 1:
        return {"swing_highs": [], "swing_lows": []}

    swing_highs: list[dict[str, Any]] = []
    swing_lows: list[dict[str, Any]] = []

    for i in range(left_span, len(bars) - right_span):
        cur_bar = bars[i]
        cur_high = float(cur_bar["high"])
        cur_low = float(cur_bar["low"])
        confirmed_time = str(bars[i + right_span]["time"])

        # 左右两侧各取 left_span / right_span 根邻居 K 线（严格不含当前第 i 根自己）
        neighbors = bars[i - left_span : i] + bars[i + 1 : i + right_span + 1]
        max_neighbor_high = max(float(b["high"]) for b in neighbors)
        min_neighbor_low = min(float(b["low"]) for b in neighbors)

        # -------------------------------------------------------------
        # 🌱 Stage 03 · Step 3.1 温柔填空（仅需写 5 行最朴素的 if + append + return！）
        #
        # 🎬 两条真数据慢动作回放（来自真实 nvda_daily.csv 近三个月窗口）：
        # • 案例 A（普通反弹日 '2026-09-15'）：cur_high=213.94, cur_low=211.16；
        #   左右 6 根邻居里最高有 '2026-09-11' ($222.00)，最低有 '2026-09-14' ($208.93)
        #   -> cur_high > max_neighbor_high (213.94 > 222.00) 为 False；
        #   -> cur_low < min_neighbor_low (211.16 < 208.93) 也为 False！两个 if 都不进，继续下一天！
        # • 案例 B（真实波谷针尖 '2026-09-14'）：cur_low=208.93，
        #   左 3 根最低 $217.20、右 3 根最低 $211.16 -> min_neighbor_low = 211.16；
        #   -> cur_low < min_neighbor_low (208.93 < 211.16) 为 True！
        #   -> 调 make_swing_point("L", len(swing_lows) + 1, i, cur_bar["time"], cur_low, confirmed_time)
        #      生成编号 'L2'（紧贴 $208.93 针尖，右侧确认日 '2026-09-17'）并 append 进 swing_lows！
        #
        # ✍️ 温暖中文分步提示（共 5 行，删掉下方 NotImplementedError 后填入）：
        #   1) 判断当前最高价是否严格压过所有左右邻居：
        #      if cur_high > max_neighbor_high:
        #   2) 缩进组装波峰点并塞入列表（💡 防坑口诀：直接写 swing_highs.append(...)，别写 swing_highs =）：
        #          swing_highs.append(make_swing_point("H", len(swing_highs) + 1, i, cur_bar["time"], cur_high, confirmed_time))
        #   3) 退回与第 1 个 if 对齐（💡 注意用独立 if 而不是 elif，兼容极端的长上下影宽幅日）：
        #      if cur_low < min_neighbor_low:
        #   4) 缩进组装波谷点并塞入列表：
        #          swing_lows.append(make_swing_point("L", len(swing_lows) + 1, i, cur_bar["time"], cur_low, confirmed_time))
        #   5) 退回最外层（跟 for 对齐，循环外面！），返回双列表字典：
        #      return {"swing_highs": swing_highs, "swing_lows": swing_lows}
        # -------------------------------------------------------------
        raise NotImplementedError("请完成 Stage 03 · Step 3.1：补全 structure_detector.py 中的 detect_swing_points()（共 5 行）")


# =====================================================================
# 积木 2：真实影线缺口带提取与回补追踪 —— detect_price_gaps
# =====================================================================
def detect_price_gaps(
    bars: list[BarDict],
    min_gap_pct: float = 1.2,
) -> list[dict[str, Any]]:
    """扫描相邻两根 K 线上下影线完全不重叠的真实价格缺口带 (GAP_01, GAP_02...) 并检测后续是否回补."""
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
    """将首次出现破位结论分歧的 K 线打包成前端可直接跳转高亮的报告字典（已写好，直接调用即可）."""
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
    """遍历 K 线收盘价，找出 AI 原趋势线与用户手调灰虚线首次产生『跌破 vs 未跌破』分歧的那根 K 线.

    🔗 全链路位置：
      • 谁触发我：你在左图把 AI 蓝支撑线的第二个圆点锚点拖到隔壁长下影线松手时 -> POST /api/canvas/fork-trendline 调用我；
      • 上游传什么进来：当前 K 线序列 bars、AI 原始蓝线坐标 ai_line、你刚拖出的灰色虚线坐标 user_line；
      • 我的返回值交给谁：一旦算出首次分歧日，返回给前端在左图标出『⚡ 分歧日』并在右侧生成『🎯 定位分歧 K 线』按钮（0 Token）。
    """
    if not bars:
        return None

    time_to_idx = {str(b["time"]): idx for idx, b in enumerate(bars)}
    ai_p1, ai_p2 = ai_line["p1"], ai_line["p2"]
    u_p1, u_p2 = user_line["p1"], user_line["p2"]

    if (
        ai_p1["time"] not in time_to_idx
        or ai_p2["time"] not in time_to_idx
        or u_p1["time"] not in time_to_idx
        or u_p2["time"] not in time_to_idx
    ):
        return None

    ai_i1, ai_i2 = time_to_idx[ai_p1["time"]], time_to_idx[ai_p2["time"]]
    u_i1, u_i2 = time_to_idx[u_p1["time"]], time_to_idx[u_p2["time"]]
    ai_price1, ai_price2 = float(ai_p1["price"]), float(ai_p2["price"])
    u_price1, u_price2 = float(u_p1["price"]), float(u_p2["price"])

    scan_start = max(0, min(ai_i2, u_i2))

    # -----------------------------------------------------------------
    # 🌱 Stage 03 · Step 3.3 温柔填空（约 6 行：沿 K 线逐日对照两条线的理论支撑价！）
    #
    # 🎬 两条真数据慢动作回放（AI 蓝线 09-14 $208.93 → 10-23 $210.18 vs 你拖的灰虚线 09-14 $208.93 → 10-30 $200.92）：
    # • '2026-10-29'：收盘 $213.66，AI 蓝线理论价 $210.36，用户灰虚线理论价 $201.17；
    #   -> (213.66 < 210.36) 为 False，(213.66 < 201.17) 也为 False -> 两者一致（都没跌破），继续下一天！
    # • '2026-10-30'：收盘 $204.64，AI 蓝线理论价 $210.40，用户灰虚线理论价 $200.92；
    #   -> (204.64 < 210.40) 为 True（跌破 AI 陡线！），而 (204.64 < 200.92) 为 False（守住你的灰虚线！）
    #   -> True != False 成立！当场调用 build_divergence_report(bars[i], i, close_price, ai_val, user_val) 并 return！
    #
    # ✍️ 温暖中文分步提示（删掉下方 NotImplementedError 后填入）：
    #   1) for i in range(scan_start, len(bars)):
    #   2)     close_price = float(bars[i]["close"])
    #   3)     ai_val = line_price_at_index(ai_i1, ai_price1, ai_i2, ai_price2, i)
    #   4)     user_val = line_price_at_index(u_i1, u_price1, u_i2, u_price2, i)
    #   5)     if (close_price < ai_val) != (close_price < user_val):
    #   6)         return build_divergence_report(bars[i], i, close_price, ai_val, user_val)
    #   7) 循环外面顶格保留：return None
    # -----------------------------------------------------------------
    raise NotImplementedError("请完成 Stage 03 · Step 3.3：补全 structure_detector.py 中的 find_trendline_divergence() 分歧日计算（约 6 行）")

    return None
