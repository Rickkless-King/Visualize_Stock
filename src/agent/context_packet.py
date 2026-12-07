"""结构化画布语义状态包构建器 (CanvasStatePacket v1 · 参考 AI-Agent-Lens 与 OpenBB Priority Context)."""
from __future__ import annotations

import json
from typing import Any

from engine.risk_calc import compute_atr, evaluate_interactive_risk_lines
from engine.series_aligner import build_normalized_overlays
from engine.structure_detector import build_structure_caliper
from providers.us_equity import get_asset_profile, normalize_symbol


def _sma(values: list[float], period: int) -> float | None:
    if len(values) < period or period <= 0:
        return None
    return round(sum(values[-period:]) / period, 2)


def _quantize_candle(bar: dict[str, Any], prev_close: float | None, atr: float) -> dict[str, Any]:
    o = float(bar["open"])
    h = float(bar["high"])
    l = float(bar["low"])
    c = float(bar["close"])
    rng = max(h - l, 1e-6)
    body = abs(c - o)
    upper_wick = h - max(o, c)
    lower_wick = min(o, c) - l
    chg_pct = round((c - prev_close) / prev_close * 100, 2) if prev_close and prev_close > 0 else 0.0
    return {
        "t": str(bar["time"]),
        "o": round(o, 2),
        "h": round(h, 2),
        "l": round(l, 2),
        "c": round(c, 2),
        "chg_pct": chg_pct,
        "body_pct": round(body / rng * 100, 1),
        "up_wick_pct": round(upper_wick / rng * 100, 1),
        "lo_wick_pct": round(lower_wick / rng * 100, 1),
        "range_atr": round(rng / atr, 2) if atr > 1e-6 else 0.0,
    }


def build_canvas_state_packet(
    symbol: str,
    timeframe: str,
    bars: list[dict[str, Any]],
    *,
    live_session: dict[str, Any] | None = None,
    caliper: dict[str, Any] | None = None,
    workspace_context: dict[str, Any] | None = None,
    overlay_bars_map: dict[str, list[dict[str, Any]]] | None = None,
    selected_pin: dict[str, Any] | None = None,
    action_deltas: list[dict[str, Any]] | None = None,
    recent_bars_count: int = 8,
) -> dict[str, Any]:
    """将当前画布走势、叠加标的、4宫格结构、止盈止损线与用户拖线差量压缩为高信噪比语义状态包."""
    norm_sym, _ = normalize_symbol(symbol)
    profile = get_asset_profile(norm_sym)
    ws = workspace_context or {}

    if not bars:
        return {
            "schema": "visualize_stock/canvas_state_v1",
            "symbol": norm_sym,
            "timeframe": timeframe,
            "asset_profile": profile,
            "status": "empty_bars",
            "workspace": ws,
            "user_action_deltas": action_deltas or [],
        }

    closes = [float(b["close"]) for b in bars]
    atr14 = compute_atr(bars, period=14)
    ma20 = _sma(closes, 20)
    ma60 = _sma(closes, 60)
    last_close = closes[-1]
    ma20_prev = _sma(closes[:-3], 20) if len(closes) >= 23 else None

    if ma20 and ma60:
        if last_close > ma20 > ma60:
            regime = "UPTREND_ALIGNED"
        elif last_close < ma20 < ma60:
            regime = "DOWNTREND_ALIGNED"
        else:
            regime = "RANGE_OR_TRANSITION"
    else:
        regime = "SHORT_HISTORY"

    vol_tail = [int(b.get("volume") or 0) for b in bars[-21:-1]]
    avg_vol20 = sum(vol_tail) / len(vol_tail) if vol_tail else 0.0
    cur_vol = int(bars[-1].get("volume") or 0)
    vol_ratio = round(cur_vol / avg_vol20, 2) if avg_vol20 > 0 else 1.0

    start_idx = max(0, len(bars) - recent_bars_count)
    quant_bars = [
        _quantize_candle(
            bars[idx],
            float(bars[idx - 1]["close"]) if idx > 0 else None,
            atr14,
        )
        for idx in range(start_idx, len(bars))
    ]

    cal = caliper or build_structure_caliper(norm_sym, bars, lookback=min(68, len(bars)))

    compare_summary: list[dict[str, Any]] = []
    if overlay_bars_map:
        ov_data = build_normalized_overlays(norm_sym, bars[-68:], overlay_bars_map)
        for ov in ov_data.get("overlays", []):
            compare_summary.append(
                {
                    "symbol": ov["symbol"],
                    "period_return_pct": ov["period_return_pct"],
                    "alpha_vs_primary_pct": ov["alpha_vs_primary_pct"],
                    "corr": ov["corr_with_primary"],
                    "last_price": ov["last_price"],
                }
            )

    risk_eval: dict[str, Any] | None = None
    risk_plan = ws.get("riskPlan") or ws.get("risk_plan")
    if isinstance(risk_plan, dict) and risk_plan.get("enabled"):
        try:
            risk_eval = evaluate_interactive_risk_lines(
                bars=bars,
                entry_price=float(risk_plan["entry"]),
                stop_price=float(risk_plan["stop"]),
                target_price=float(risk_plan["target"]),
            )
        except Exception:
            risk_eval = None

    live_brief = None
    if live_session:
        live_brief = {
            "is_trading": bool(live_session.get("is_trading")),
            "session": live_session.get("session"),
            "last_price": live_session.get("last_price"),
            "change_pct": live_session.get("change_pct"),
            "updated_at": live_session.get("updated_at"),
        }

    packet: dict[str, Any] = {
        "schema": "visualize_stock/canvas_state_v1",
        "symbol": norm_sym,
        "timeframe": timeframe,
        "asset_class": profile["asset_class"],
        "currency": profile["currency"],
        "price_noun": profile["price_noun"],
        "bars_count": len(bars),
        "window_range": [bars[0]["time"], bars[-1]["time"]],
        "last_closed_bar": {
            "time": bars[-1]["time"],
            "close": round(last_close, 2),
            "vol_ratio_20d": vol_ratio,
        },
        "live_session": live_brief,
        "indicators": {
            "regime": regime,
            "ma20": ma20,
            "ma20_rising": (ma20 > ma20_prev) if (ma20 is not None and ma20_prev is not None) else None,
            "ma60": ma60,
            "atr14": round(atr14, 2),
            "window_high": round(max(float(b["high"]) for b in bars[-68:]), 2),
            "window_low": round(min(float(b["low"]) for b in bars[-68:]), 2),
        },
        "recent_candles": quant_bars,
        "structure": {
            "swing_highs": [
                {"id": p["id"], "t": p["time"], "p": p["price"], "conf": p.get("confirmed_time")}
                for p in (cal.get("swing_highs") or [])[-4:]
            ],
            "swing_lows": [
                {"id": p["id"], "t": p["time"], "p": p["price"], "conf": p.get("confirmed_time")}
                for p in (cal.get("swing_lows") or [])[-4:]
            ],
            "gaps": [
                {"id": g["id"], "t": g["gap_bar_time"], "lo": g["low_price"], "hi": g["high_price"], "filled": g["filled"]}
                for g in (cal.get("gaps") or [])[:2]
            ],
            "trading_range": cal.get("trading_range"),
        },
        "workspace_view": {
            "layout_mode": ws.get("layoutMode", "1x1"),
            "panes": ws.get("panes") or [],
            "compare_symbols": ws.get("compareSymbols") or [],
            "compare_metrics": compare_summary,
            "chart_style": ws.get("chartStyle", "line_only"),
            "ma_periods": ws.get("maPeriods") or [10, 20],
            "ai_layer_count": int(ws.get("aiDrawingCount") or 0),
        },
        "risk_plan": risk_eval,
        "selected_pin": (
            {
                "category": selected_pin.get("category"),
                "bar_time": selected_pin.get("bar_time"),
                "title": selected_pin.get("title"),
                "facts": selected_pin.get("facts"),
            }
            if selected_pin
            else None
        ),
        "user_action_deltas": (action_deltas or [])[-6:],
    }
    return packet


def format_packet_for_prompt(packet: dict[str, Any]) -> str:
    """将画布语义状态包编码为带标签的紧凑 JSON 块供系统或用户消息注入."""
    body = json.dumps(packet, ensure_ascii=False, separators=(",", ":"))
    return f"<canvas_state_packet>\n{body}\n</canvas_state_packet>"
