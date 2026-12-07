"""Stage 02 · 核心计算引擎：E/S/D/! 图钉二分顺延对齐 + 单遍复用量能 P10~P90 参考带检测器."""
from __future__ import annotations

from bisect import bisect_left
from datetime import date, timedelta
from typing import Any

from storage.bars_store import US_MARKET_HOLIDAYS

BarDict = dict[str, Any]
PinDict = dict[str, Any]

PIN_COLORS = {
    "E": "#38bdf8",
    "S": "#a855f7",
    "D": "#4ade80",
    "!": "#f59e0b",
}

CATEGORY_SORT_ORDER = {"E": 0, "S": 1, "D": 2, "!": 3}


def _linear_percentile(sorted_vals: list[int], q: float) -> int:
    if not sorted_vals:
        return 0
    if len(sorted_vals) == 1:
        return int(sorted_vals[0])
    pos = (len(sorted_vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return int(round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac))


def calc_volume_reference_band(past_bars: list[BarDict]) -> dict[str, Any]:
    """根据当前 K 线【之前】的 N 根历史 K 线，计算均量与 P10 / P50 / P90 统计分位数参考区间."""
    vols = sorted(int(b["volume"]) for b in past_bars)
    if not vols:
        return {"avg_vol": 0.0, "p10_vol": 0, "p50_vol": 0, "p90_vol": 0}
    return {
        "avg_vol": sum(vols) / len(vols),
        "p10_vol": _linear_percentile(vols, 0.10),
        "p50_vol": _linear_percentile(vols, 0.50),
        "p90_vol": _linear_percentile(vols, 0.90),
    }


def compute_volume_band_series(bars: list[BarDict], vol_window: int = 20) -> dict[str, Any]:
    """单遍滚动计算前 20 周期 P10~P90 成交量参考带（并保留精确 avg_vol 供下游零重算复用）."""
    if len(bars) <= vol_window:
        return {
            "vol_window": vol_window,
            "evaluated_count": 0,
            "in_band_count": 0,
            "coverage_pct": 0.0,
            "benchmark_pct": 80.0,
            "points": [None for _ in bars],
        }

    points: list[dict[str, Any] | None] = [None] * vol_window
    in_band_count = 0
    evaluated_count = len(bars) - vol_window
    vols_all = [int(b["volume"]) for b in bars]

    for i in range(vol_window, len(bars)):
        cur_bar = bars[i]
        window_sorted = sorted(vols_all[i - vol_window : i])
        avg_v = sum(window_sorted) / vol_window
        p10 = _linear_percentile(window_sorted, 0.10)
        p50 = _linear_percentile(window_sorted, 0.50)
        p90 = _linear_percentile(window_sorted, 0.90)
        cur_vol = vols_all[i]
        in_band = p10 <= cur_vol <= p90
        if in_band:
            in_band_count += 1
        points.append(
            {
                "time": cur_bar["time"],
                "volume": cur_vol,
                "avg_vol": int(round(avg_v)),
                "avg_vol_exact": avg_v,
                "p10_vol": p10,
                "p50_vol": p50,
                "p90_vol": p90,
                "in_band": in_band,
            }
        )

    coverage_pct = round(in_band_count / evaluated_count * 100, 1) if evaluated_count else 0.0
    return {
        "vol_window": vol_window,
        "evaluated_count": evaluated_count,
        "in_band_count": in_band_count,
        "coverage_pct": coverage_pct,
        "benchmark_pct": 80.0,
        "points": points,
    }


def make_pin(
    symbol: str,
    raw_date: str,
    bar_time: str,
    category: str,
    title: str,
    summary: str = "",
    facts: dict[str, Any] | None = None,
) -> PinDict:
    clean_sym = symbol.replace(":", "_").lower()
    clean_date = bar_time.replace("-", "")
    cat_slug = "bang" if category == "!" else category.lower()
    return {
        "id": f"pin_{clean_sym}_{clean_date}_{cat_slug}",
        "symbol": symbol,
        "raw_timestamp": raw_date,
        "bar_time": bar_time,
        "category": category,
        "badge": category,
        "default_visible": category in ("E", "S"),
        "color": PIN_COLORS.get(category, "#c084fc"),
        "position": "aboveBar",
        "title": title,
        "summary": summary,
        "facts": dict(facts) if facts else {},
        "created_by": "system_detector",
    }


def format_anomaly_text(gap_pct: float, vol_ratio: float) -> tuple[str, str]:
    direction = "高开" if gap_pct >= 0 else "低开"
    title = f"异动提醒：跳空{direction} {gap_pct:+.2f}% · 量比 {vol_ratio:.2f}x"
    summary = f"开盘较前收跳空 {gap_pct:+.2f}%，成交量为前20周期均量的 {vol_ratio:.2f} 倍。"
    return title, summary


def build_anomaly_pin(
    symbol: str,
    cur_bar: BarDict,
    prev_close: float,
    gap_pct: float,
    vol_ratio: float,
    band: dict[str, Any],
    coverage_pct: float,
    news_item: dict[str, Any] | None = None,
    gap_pct_threshold: float = 3.0,
    vol_ratio_threshold: float = 2.0,
) -> PinDict:
    title, base_summary = format_anomaly_text(gap_pct, vol_ratio)
    triggers: list[str] = []
    if abs(gap_pct) >= gap_pct_threshold:
        triggers.append(f"|跳空 {gap_pct:+.2f}%| ≥ {gap_pct_threshold:.1f}%")
    if vol_ratio >= vol_ratio_threshold:
        triggers.append(f"量比 {vol_ratio:.2f}x ≥ {vol_ratio_threshold:.1f}x")

    intraday_ret = (cur_bar["close"] - prev_close) / prev_close * 100 if prev_close > 0 else 0.0
    move_start_et = (
        news_item["move_start_et"]
        if news_item and news_item.get("move_start_et")
        else f"{cur_bar['time']} 09:30 ET"
    )
    announcement_et = news_item.get("announcement_et", "") if news_item else ""
    announcement_title = news_item.get("announcement_title", "") if news_item else ""
    news_source = news_item.get("source", "") if news_item else ""

    summary = (
        f"{base_summary} 前20周期量能参考带 P10~P90："
        f"{band['p10_vol']:,} ~ {band['p90_vol']:,}（历史落带率 {coverage_pct:.1f}%）。"
    )
    facts = {
        "prev_close": round(prev_close, 2),
        "open": round(float(cur_bar["open"]), 2),
        "high": round(float(cur_bar["high"]), 2),
        "low": round(float(cur_bar["low"]), 2),
        "close": round(float(cur_bar["close"]), 2),
        "gap_pct": round(gap_pct, 2),
        "day_change_pct": round(intraday_ret, 2),
        "volume": int(cur_bar["volume"]),
        "avg_vol_20d": int(round(band["avg_vol"])),
        "vol_ratio": round(vol_ratio, 2),
        "p10_vol_20d": int(band["p10_vol"]),
        "p50_vol_20d": int(band["p50_vol"]),
        "p90_vol_20d": int(band["p90_vol"]),
        "band_coverage_pct": coverage_pct,
        "trigger_rules": triggers,
        "adj_basis": "前复权 (Forward-Adjusted)",
        "move_start_et": move_start_et,
        "announcement_et": announcement_et,
        "announcement_title": announcement_title,
        "source": news_source,
    }
    return make_pin(symbol, cur_bar["time"], cur_bar["time"], "!", title, summary, facts=facts)


def snap_pin_to_bar(
    event_date: str,
    bars: list[BarDict],
    after_close: bool = False,
    _bar_times: list[str] | None = None,
) -> str | None:
    """二分查找 O(log N) 将事件日期顺延对齐到第一个 >= target_date 的真实交易日."""
    if not bars:
        return None
    if after_close:
        target_date = (date.fromisoformat(event_date) + timedelta(days=1)).isoformat()
    else:
        target_date = event_date

    times = _bar_times if _bar_times is not None else [b["time"] for b in bars]
    pos = bisect_left(times, target_date)
    return times[pos] if pos < len(times) else None


def detect_gap_volume_pins(
    symbol: str,
    bars: list[BarDict],
    gap_pct_threshold: float = 3.0,
    vol_ratio_threshold: float = 2.0,
    vol_window: int = 20,
    news_events: list[dict[str, Any]] | None = None,
    _band_report: dict[str, Any] | None = None,
) -> list[PinDict]:
    """只读扫描跳空 >=3% 或前20日均量 >=2倍 异动日（直接复用已算好的量能带，零重复排序）."""
    if len(bars) <= vol_window:
        return []

    band_report = _band_report or compute_volume_band_series(bars, vol_window=vol_window)
    coverage_pct = band_report["coverage_pct"]
    band_points = band_report["points"]
    news_map = {item["bar_time"]: item for item in (news_events or []) if "bar_time" in item}
    pins: list[PinDict] = []

    for i in range(vol_window, len(bars)):
        prev_close = float(bars[i - 1]["close"])
        cur_bar = bars[i]
        pt = band_points[i]
        if pt is None:
            continue
        avg_vol = float(pt.get("avg_vol_exact") or pt["avg_vol"])
        if prev_close <= 0 or avg_vol <= 0:
            continue

        gap_pct = (cur_bar["open"] - prev_close) / prev_close * 100
        vol_ratio = cur_bar["volume"] / avg_vol
        if abs(gap_pct) >= gap_pct_threshold or vol_ratio >= vol_ratio_threshold:
            band = {
                "avg_vol": avg_vol,
                "p10_vol": pt["p10_vol"],
                "p50_vol": pt["p50_vol"],
                "p90_vol": pt["p90_vol"],
            }
            pin = build_anomaly_pin(
                symbol,
                cur_bar,
                prev_close,
                gap_pct,
                vol_ratio,
                band,
                coverage_pct,
                news_map.get(cur_bar["time"]),
                gap_pct_threshold=gap_pct_threshold,
                vol_ratio_threshold=vol_ratio_threshold,
            )
            pins.append(pin)

    return pins


def build_all_pins(
    symbol: str,
    bars: list[BarDict],
    corporate_events: dict[str, list[dict[str, Any]]] | None = None,
    earnings_events: list[dict[str, Any]] | None = None,
    split_events: list[dict[str, Any]] | None = None,
    dividend_events: list[dict[str, Any]] | None = None,
    news_events: list[dict[str, Any]] | None = None,
    *,
    band_report: dict[str, Any] | None = None,
) -> list[PinDict]:
    """将公司事件 (E/S/D) 经二分休市顺延吸附至当前周期 K 线，并与异动 (!) 合并排序返回."""
    if not bars:
        return []

    ev_bundle = corporate_events or {}
    e_list = earnings_events if earnings_events is not None else ev_bundle.get("earnings", [])
    s_list = split_events if split_events is not None else ev_bundle.get("splits", [])
    d_list = dividend_events if dividend_events is not None else ev_bundle.get("dividends", [])
    n_list = news_events if news_events is not None else ev_bundle.get("news", [])

    bar_times = [b["time"] for b in bars]
    bar_lookup = {b["time"]: b for b in bars}
    pins = detect_gap_volume_pins(symbol, bars, news_events=n_list, _band_report=band_report)

    for category, event_list in (("E", e_list), ("S", s_list), ("D", d_list)):
        for ev in event_list:
            bar_time = snap_pin_to_bar(ev["date"], bars, after_close=bool(ev.get("after_close", False)), _bar_times=bar_times)
            if bar_time is None:
                continue
            matched_bar = bar_lookup.get(bar_time, {})
            facts = {
                "raw_event_date": ev["date"],
                "after_close": bool(ev.get("after_close", False)),
                "snapped_bar_time": bar_time,
                "open": matched_bar.get("open"),
                "close": matched_bar.get("close"),
                "volume": matched_bar.get("volume"),
                "adj_basis": "前复权 (Forward-Adjusted)",
                "move_start_et": f"{bar_time} 09:30 ET",
                "announcement_et": ev.get("published_et", ""),
                "announcement_title": ev.get("title", ""),
                "source": "公司公告 / SEC Filing",
            }
            pins.append(
                make_pin(
                    symbol=symbol,
                    raw_date=ev["date"],
                    bar_time=bar_time,
                    category=category,
                    title=ev["title"],
                    summary=ev.get("summary", ""),
                    facts=facts,
                )
            )

    return sorted(
        pins,
        key=lambda p: (p["bar_time"], CATEGORY_SORT_ORDER.get(p["category"], 9)),
    )


ALLOWED_FUTURE_CATEGORIES = {"E", "S", "D", "C", "I", "H", "M"}
MAX_FUTURE_CATALYSTS_30D = 5


def generate_future_trading_days(
    last_bar_date: str,
    slot_count: int = 24,
    holidays: set[str] | None = None,
) -> list[str]:
    known_holidays = US_MARKET_HOLIDAYS if holidays is None else holidays
    cur = date.fromisoformat(last_bar_date)
    future_days: list[str] = []
    while len(future_days) < slot_count:
        cur += timedelta(days=1)
        d_str = cur.isoformat()
        if cur.weekday() < 5 and d_str not in known_holidays:
            future_days.append(d_str)
    return future_days


def build_future_horizon(
    symbol: str,
    bars: list[BarDict],
    corporate_events: dict[str, list[dict[str, Any]]] | None = None,
    horizon_slots: int = 24,
    visual_slots: int | None = None,
    holidays: set[str] | None = None,
) -> dict[str, Any]:
    if not bars:
        return {"anchor_price": 0.0, "future_dates": [], "events": []}

    last_bar = bars[-1]
    last_date = last_bar["time"]
    anchor_price = float(last_bar["close"])
    scan_days = generate_future_trading_days(last_date, slot_count=horizon_slots, holidays=holidays)
    eff_visual_slots = max(4, visual_slots if visual_slots is not None else horizon_slots)
    if eff_visual_slots == horizon_slots:
        future_dates = scan_days
    else:
        future_dates = [
            scan_days[min(len(scan_days) - 1, round(i * (len(scan_days) - 1) / max(1, eff_visual_slots - 1)))]
            for i in range(eff_visual_slots)
        ]
    ev_bundle = corporate_events or {}

    candidates: list[dict[str, Any]] = []
    for cat in ("earnings", "splits", "dividends"):
        cat_badge = {"earnings": "E", "splits": "S", "dividends": "D"}[cat]
        for item in ev_bundle.get(cat, []):
            if item["date"] > last_date:
                candidates.append(
                    {
                        "date": item["date"],
                        "category": cat_badge,
                        "confidence": "CONFIRMED",
                        "curation_track": "deterministic_calendar",
                        "title": item["title"],
                        "summary": item.get("summary", ""),
                        "source_url": item.get("source_url", "https://www.sec.gov/edgar"),
                        "evidence_quote": item.get("evidence_quote", "Scheduled Corporate Action Calendar"),
                    }
                )

    for item in ev_bundle.get("future_catalysts", []):
        if item.get("date", "") <= last_date:
            continue
        if item.get("category") not in ALLOWED_FUTURE_CATEGORIES:
            continue
        if not str(item.get("source_url", "")).strip():
            continue
        candidates.append(dict(item))

    candidates.sort(key=lambda x: x["date"])
    curated = candidates[:MAX_FUTURE_CATALYSTS_30D]

    projected: list[dict[str, Any]] = []
    for idx, ev in enumerate(curated):
        day_idx = next((i + 1 for i, d in enumerate(scan_days) if d >= ev["date"]), None)
        if day_idx is None:
            continue
        if eff_visual_slots == len(scan_days):
            vis_slot = day_idx
        else:
            vis_slot = max(
                1,
                min(
                    eff_visual_slots,
                    round(1 + ((day_idx - 1) / max(1, len(scan_days) - 1)) * (eff_visual_slots - 1)),
                ),
            )
        is_confirmed = ev.get("confidence", "CONFIRMED") == "CONFIRMED"
        badge = "◆" if is_confirmed else "◇"
        lane = "above" if idx % 2 == 0 else "below"
        clean_sym = symbol.replace(":", "_").lower()
        clean_dt = ev["date"].replace("-", "")
        projected.append(
            {
                "id": f"fut_{clean_sym}_{clean_dt}_{ev['category'].lower()}",
                "symbol": symbol,
                "raw_timestamp": ev["date"],
                "bar_time": scan_days[day_idx - 1],
                "future_slot_index": vis_slot,
                "trading_days_away": day_idx,
                "category": ev["category"],
                "badge": badge,
                "is_future": True,
                "confidence": "CONFIRMED" if is_confirmed else "EXPECTED",
                "curation_track": ev.get("curation_track", "deterministic_calendar"),
                "lane": lane,
                "color": "#38bdf8" if is_confirmed else "#fbbf24",
                "title": ev["title"],
                "summary": ev.get("summary", ""),
                "facts": {
                    "is_future_catalyst": True,
                    "event_date": ev["date"],
                    "trading_days_away": day_idx,
                    "anchor_price_ref": anchor_price,
                    "confidence": "CONFIRMED (官宣定档)" if is_confirmed else "EXPECTED (预期窗口)",
                    "curation_track": ev.get("curation_track", "deterministic_calendar"),
                    "source_url": ev.get("source_url", ""),
                    "evidence_quote": ev.get("evidence_quote", ""),
                    "adj_basis": "未来催化水平时间轴 · 非价格预测",
                },
            }
        )

    return {
        "anchor_price": anchor_price,
        "last_bar_time": last_date,
        "future_dates": future_dates,
        "events": projected,
    }
