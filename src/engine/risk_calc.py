"""买前机械风控算术引擎：仓位反推、盈亏比硬门禁、盘外试探分类与交互式三线实时评估."""
from __future__ import annotations

import math
from typing import Any

from engine.structure_detector import detect_swing_points

VALID_BAR_SESSIONS = {
    "regular",
    "premarket",
    "afterhours",
    "overnight",
    "pre_market",
    "after_hours",
    "night",
}


def _is_finite_pos(val: Any) -> bool:
    try:
        num = float(val)
        return math.isfinite(num) and num > 0
    except (TypeError, ValueError):
        return False


def calc_position_size_and_rr(
    account_equity: float,
    entry_price: float,
    stop_price: float,
    target_price: float,
    max_risk_pct: float = 0.02,
    min_rr: float = 2.0,
) -> dict[str, Any]:
    """多头纸上情境：严格校验有效输入、反推整股数，并执行盈亏比硬门禁."""
    if not (
        _is_finite_pos(account_equity)
        and _is_finite_pos(entry_price)
        and _is_finite_pos(stop_price)
        and _is_finite_pos(target_price)
        and _is_finite_pos(max_risk_pct)
        and _is_finite_pos(min_rr)
    ):
        return {"approved": False, "shares": 0, "rr": 0.0, "reason": "存在非正数或非法数值输入"}

    eq = float(account_equity)
    entry = float(entry_price)
    stop = float(stop_price)
    target = float(target_price)
    risk_pct = float(max_risk_pct)
    rr_floor = float(min_rr)

    if risk_pct > 1.0:
        return {"approved": False, "shares": 0, "rr": 0.0, "reason": "单笔风险比例不得超过 100%"}
    if stop >= entry or abs(entry - stop) < 1e-6:
        return {"approved": False, "shares": 0, "rr": 0.0, "reason": "多头止损价必须严格低于入场价（避免零风险除零）"}
    if target <= entry:
        return {"approved": False, "shares": 0, "rr": 0.0, "reason": "多头止盈目标价必须严格高于入场价"}

    risk_per_share = entry - stop
    reward_per_share = target - entry
    rr = round(reward_per_share / risk_per_share, 4)
    if rr + 1e-9 < rr_floor:
        return {
            "approved": False,
            "shares": 0,
            "rr": round(rr, 2),
            "reason": f"盈亏比 {rr:.2f}R 低于最低门禁 {rr_floor:.2f}R",
        }

    risk_budget = eq * risk_pct
    max_shares_by_risk = int(risk_budget // risk_per_share)
    max_shares_by_cash = int(eq // entry)
    shares = min(max_shares_by_risk, max_shares_by_cash)
    if shares < 1:
        return {
            "approved": False,
            "shares": 0,
            "rr": round(rr, 2),
            "reason": "风控预算或账户净值不足以买入 1 股",
        }

    return {
        "approved": True,
        "shares": shares,
        "rr": round(rr, 2),
        "risk_budget": round(risk_budget, 2),
        "planned_loss": round(shares * risk_per_share, 2),
        "reason": "ok",
    }


def is_extended_session_probe(bar_session: str, close_price: float, channel_low: float) -> dict[str, Any]:
    """对已结束 K 线的收盘价做下轨状态分类：盘外试探为 dashed，常规盘跌破才 solid 确认."""
    sess = (bar_session or "").strip().lower()
    if sess not in VALID_BAR_SESSIONS:
        raise ValueError(f"无法识别的交易时段: {bar_session}")
    close_val = float(close_price)
    low_val = float(channel_low)
    if close_val >= low_val:
        return {"probe": False, "confirmed": False, "line_style": "none"}
    if sess == "regular":
        return {"probe": False, "confirmed": True, "line_style": "solid"}
    return {"probe": True, "confirmed": False, "line_style": "dashed"}


def compute_atr(bars: list[dict[str, Any]], period: int = 14) -> float:
    """计算经典 Wilder/SMA 口径的 ATR 真实波幅."""
    if len(bars) < 2:
        if bars:
            return round(max(0.01, float(bars[0]["high"]) - float(bars[0]["low"])), 4)
        return 0.0
    trs: list[float] = []
    for idx in range(1, len(bars)):
        cur_h = float(bars[idx]["high"])
        cur_l = float(bars[idx]["low"])
        prev_c = float(bars[idx - 1]["close"])
        tr = max(cur_h - cur_l, abs(cur_h - prev_c), abs(cur_l - prev_c))
        trs.append(tr)
    tail = trs[-period:] if len(trs) >= period else trs
    return round(sum(tail) / len(tail), 4) if tail else 0.0


def evaluate_interactive_risk_lines(
    bars: list[dict[str, Any]],
    entry_price: float,
    stop_price: float,
    target_price: float,
    account_equity: float = 100000.0,
    max_risk_pct: float = 0.02,
    min_rr: float = 2.0,
) -> dict[str, Any]:
    """为画布交互式『入场/止损/止盈』三线提供 0ms 机械评估（多空自适应 + ATR 倍数 + 结构保护提示）."""
    entry = float(entry_price)
    stop = float(stop_price)
    target = float(target_price)
    atr = compute_atr(bars, period=14)

    if not (
        _is_finite_pos(entry)
        and _is_finite_pos(stop)
        and _is_finite_pos(target)
        and _is_finite_pos(account_equity)
        and _is_finite_pos(max_risk_pct)
        and float(max_risk_pct) <= 1.0
        and _is_finite_pos(min_rr)
    ):
        return {
            "ok": False,
            "approved": False,
            "direction": "invalid",
            "rr": 0.0,
            "shares": 0,
            "atr14": atr,
            "stop_atr_multiple": 0.0,
            "stop_pct": 0.0,
            "target_pct": 0.0,
            "structure_note": "请设定有效正数价位与风控比例",
            "reason": "非法价格或风控参数",
        }

    is_long = stop < entry
    if abs(entry - stop) < 1e-6:
        return {
            "ok": False,
            "approved": False,
            "direction": "invalid",
            "rr": 0.0,
            "shares": 0,
            "atr14": atr,
            "stop_atr_multiple": 0.0,
            "stop_pct": 0.0,
            "target_pct": 0.0,
            "structure_note": "止损与入场价格重合，风险分母为零",
            "reason": "止损与入场重合",
        }

    direction = "long" if is_long else "short"
    risk_per_share = abs(entry - stop)
    reward_per_share = (target - entry) if is_long else (entry - target)
    invalid_target = reward_per_share <= 0
    rr = round(max(0.0, reward_per_share) / risk_per_share, 2)
    stop_pct = round(risk_per_share / entry * 100, 2)
    target_pct = round(reward_per_share / entry * 100, 2)
    stop_atr = round(risk_per_share / atr, 2) if atr > 1e-6 else 0.0

    if is_long and not invalid_target:
        sized = calc_position_size_and_rr(account_equity, entry, stop, target, max_risk_pct, min_rr)
        approved = bool(sized["approved"])
        shares = int(sized["shares"])
        reason = str(sized["reason"])
    elif not is_long and not invalid_target:
        risk_budget = float(account_equity) * float(max_risk_pct)
        shares = min(int(risk_budget // risk_per_share), int(float(account_equity) // entry))
        approved = rr >= min_rr and shares >= 1
        reason = "ok" if approved else f"空头盈亏比 {rr:.2f}R 不足或资金不足 1 股"
    else:
        approved = False
        shares = 0
        reason = "止盈目标价与交易方向矛盾"

    structure_note = "暂无足够结构锚点对比"
    swings = detect_swing_points(bars[-68:], left_span=3, right_span=3) if len(bars) >= 7 else {"swing_highs": [], "swing_lows": []}
    if is_long and swings["swing_lows"]:
        nearest_low = min(swings["swing_lows"], key=lambda pt: abs(float(pt["price"]) - stop))
        ref_p = float(nearest_low["price"])
        diff_pct = round((stop - ref_p) / ref_p * 100, 2) if ref_p > 0 else 0.0
        if stop < ref_p:
            structure_note = f"止损设在近期波谷 {nearest_low['id']} (${ref_p:.2f}, {nearest_low['time']}) 下方 {abs(diff_pct):.2f}% 缓冲处"
        else:
            structure_note = f"注意：止损高于近期波谷 {nearest_low['id']} (${ref_p:.2f}) +{diff_pct:.2f}%，存在被日常回踩扫损风险"
    elif (not is_long) and swings["swing_highs"]:
        nearest_high = min(swings["swing_highs"], key=lambda pt: abs(float(pt["price"]) - stop))
        ref_p = float(nearest_high["price"])
        structure_note = f"空头止损锚定邻近波峰 {nearest_high['id']} (${ref_p:.2f}, {nearest_high['time']})"

    if 0 < stop_atr < 0.8:
        structure_note += f"；止损宽度仅 {stop_atr:.2f}x ATR(14)，易受单日正常波动噪音触发。"
    elif stop_atr >= 0.8:
        structure_note += f"；止损宽度为 {stop_atr:.2f}x ATR(14)。"

    return {
        "ok": True,
        "approved": approved,
        "direction": direction,
        "entry_price": round(entry, 2),
        "stop_price": round(stop, 2),
        "target_price": round(target, 2),
        "rr": rr,
        "shares": shares,
        "atr14": round(atr, 2),
        "stop_atr_multiple": stop_atr,
        "stop_pct": stop_pct,
        "target_pct": target_pct,
        "risk_budget": round(float(account_equity) * float(max_risk_pct), 2),
        "structure_note": structure_note,
        "reason": reason,
    }
