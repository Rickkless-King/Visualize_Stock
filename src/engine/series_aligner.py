"""多标的同图『0.00% 相对收益率归一化』与跨日历对齐引擎（美股 5日制 vs 加密 7×24 对齐）."""
from __future__ import annotations

import math
from typing import Any

OVERLAY_COLORS = ["#f59e0b", "#a855f7", "#06b6d4", "#ec4899"]


def _pearson_corr(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 5 or len(xs) != len(ys):
        return None
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den_x = math.sqrt(sum((x - mx) ** 2 for x in xs))
    den_y = math.sqrt(sum((y - my) ** 2 for y in ys))
    if den_x <= 1e-12 or den_y <= 1e-12:
        return None
    return round(num / (den_x * den_y), 2)


def align_overlay_to_primary_dates(
    primary_dates: list[str],
    overlay_bars: list[dict[str, Any]],
) -> list[dict[str, Any] | None]:
    """按主标的交易日历对齐叠加标的：非主标的或非同日历采用前值保持 (Forward-Fill)，无前值时取首个有效点."""
    if not primary_dates or not overlay_bars:
        return [None for _ in primary_dates]

    sorted_overlay = sorted(overlay_bars, key=lambda b: str(b["time"]))
    ptr = 0
    last_bar: dict[str, Any] | None = None
    aligned: list[dict[str, Any] | None] = []

    for dt in primary_dates:
        while ptr < len(sorted_overlay) and str(sorted_overlay[ptr]["time"]) <= dt:
            last_bar = sorted_overlay[ptr]
            ptr += 1
        aligned.append(last_bar)
    return aligned


def build_normalized_overlays(
    primary_symbol: str,
    primary_bars: list[dict[str, Any]],
    overlay_bars_map: dict[str, list[dict[str, Any]]],
    anchor_time: str | None = None,
) -> dict[str, Any]:
    """将主标的与多只对比标的统一归一化为可视左端 0.00% 起点收益率序列."""
    if not primary_bars:
        return {"anchor_time": "", "primary_pct_points": [], "overlays": []}

    dates = [str(b["time"]) for b in primary_bars]
    start_idx = 0
    if anchor_time:
        for idx, dt in enumerate(dates):
            if dt >= anchor_time:
                start_idx = idx
                break

    window_bars = primary_bars[start_idx:]
    window_dates = dates[start_idx:]
    if not window_bars:
        return {"anchor_time": "", "primary_pct_points": [], "overlays": []}

    p_base = float(window_bars[0]["close"])
    p_pcts = [
        round((float(b["close"]) - p_base) / p_base * 100, 2) if p_base > 0 else 0.0
        for b in window_bars
    ]
    p_rets = [
        (float(window_bars[i]["close"]) - float(window_bars[i - 1]["close"])) / float(window_bars[i - 1]["close"])
        for i in range(1, len(window_bars))
        if float(window_bars[i - 1]["close"]) > 0
    ]

    overlays_out: list[dict[str, Any]] = []
    for idx, (sym, ov_bars) in enumerate(overlay_bars_map.items()):
        if not ov_bars or sym == primary_symbol:
            continue
        aligned = align_overlay_to_primary_dates(window_dates, ov_bars)
        first_valid = next((b for b in aligned if b is not None), None)
        if not first_valid or float(first_valid["close"]) <= 0:
            continue

        base_p = float(first_valid["close"])
        points: list[dict[str, Any]] = []
        ov_rets: list[float] = []
        paired_p_rets: list[float] = []
        prev_c: float | None = None

        for j, b in enumerate(aligned):
            if b is None:
                points.append({"time": window_dates[j], "close": None, "pct": None, "interpolated": True})
                continue
            c = float(b["close"])
            pct = round((c - base_p) / base_p * 100, 2)
            points.append(
                {
                    "time": window_dates[j],
                    "close": round(c, 4 if c < 10 else 2),
                    "pct": pct,
                    "interpolated": str(b["time"]) != window_dates[j],
                }
            )
            if j > 0 and prev_c and prev_c > 0 and (j - 1) < len(p_rets):
                ov_rets.append((c - prev_c) / prev_c)
                paired_p_rets.append(p_rets[j - 1])
            prev_c = c

        final_pct = next((pt["pct"] for pt in reversed(points) if pt["pct"] is not None), 0.0)
        primary_final = p_pcts[-1] if p_pcts else 0.0
        overlays_out.append(
            {
                "symbol": sym,
                "color": OVERLAY_COLORS[len(overlays_out) % len(OVERLAY_COLORS)],
                "base_price": round(base_p, 4 if base_p < 10 else 2),
                "last_price": points[-1]["close"],
                "period_return_pct": final_pct,
                "alpha_vs_primary_pct": round(float(final_pct) - float(primary_final), 2),
                "corr_with_primary": _pearson_corr(paired_p_rets, ov_rets),
                "points": points,
            }
        )

    return {
        "anchor_time": window_dates[0],
        "end_time": window_dates[-1],
        "primary_symbol": primary_symbol,
        "primary_return_pct": p_pcts[-1] if p_pcts else 0.0,
        "primary_pct_points": [{"time": dt, "pct": pct, "close": float(window_bars[k]["close"])} for k, (dt, pct) in enumerate(zip(window_dates, p_pcts))],
        "overlays": overlays_out,
    }
