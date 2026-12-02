"""Stage 02 · 核心计算引擎：E/S/D/! 关键事件图钉休市顺延与量能 P10~P90 参考带检测器.

设计铁律（对齐 docs/ARCHITECTURE.md 与 docs/PRODUCT_VISION.md）：
1. 休市自动顺延 (Snap-to-Bar)：盘后、周末或美股法定节假日的事件，统一顺延锚定到「第一个 >= 生效日期」的真实交易日 K 线；若事件发生在最后一根 K 线之后的未来，返回 None（严禁倒贴回当前 K 线制造未来函数假象）。
2. 可复算异动与统计参考带：跳空幅度、放量倍数与前 20 周期 P10~P90 成交量分位数参考带 100% 由固定 Python 代码只读计算（严格不含当日，杜绝自我稀释与前视偏差），并附历史落带覆盖率回放。
3. 默认降噪分级：财报 [E] 与拆股 [S] 默认点亮 (default_visible=True)；分红 [D] 与异动 [!] 后端照常算好但默认折叠 (default_visible=False)，供顶栏按需一键开启。
4. 跨周期天然兼容：因为周线/月线/季线的 time 锚定在桶内最后一个真实交易日，同一套 snap_pin_to_bar 零改动即可把图钉精准吸附到日线、周线、月线与季线上！
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from storage.bars_store import US_MARKET_HOLIDAYS

BarDict = dict[str, Any]
PinDict = dict[str, Any]

PIN_COLORS = {
    "E": "#38bdf8",  # 财报 Earnings（天蓝色 · 默认显示）
    "S": "#a855f7",  # 拆股 Split（紫罗兰 · 默认显示）
    "D": "#4ade80",  # 分红 Dividends（翠绿色 · 按需开启）
    "!": "#f59e0b",  # 跳空/放量异动 Anomaly（琥珀黄 · 按需开启）
}

CATEGORY_SORT_ORDER = {"E": 0, "S": 1, "D": 2, "!": 3}


def _linear_percentile(sorted_vals: list[int], q: float) -> int:
    """在已升序排列的整数序列上计算线性插值分位数（如 q=0.10 对应 P10，零外部重型库依赖）."""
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
    """逐根滚动计算前 20 周期 P10~P90 成交量参考带，并统计真实成交量落入参考带的历史覆盖率."""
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

    for i in range(vol_window, len(bars)):
        cur_bar = bars[i]
        band = calc_volume_reference_band(bars[i - vol_window : i])
        cur_vol = int(cur_bar["volume"])
        in_band = band["p10_vol"] <= cur_vol <= band["p90_vol"]
        if in_band:
            in_band_count += 1
        points.append(
            {
                "time": cur_bar["time"],
                "volume": cur_vol,
                "avg_vol": int(round(band["avg_vol"])),
                "p10_vol": band["p10_vol"],
                "p50_vol": band["p50_vol"],
                "p90_vol": band["p90_vol"],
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
    """按 ARCHITECTURE.md 的 ChartPin 契约组装一颗标准图钉字典（已写好，直接调用即可）."""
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
    """根据跳空百分比和放量倍数生成直观中文标题与摘要."""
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
    """将达标的异动指标、前20日 P10~P90 量能带事实与新闻时间戳打包成一颗完整的 [!] 图钉."""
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


# =====================================================================
# 积木 1（Step 2.1）：休市顺延对齐器 —— snap_pin_to_bar
# =====================================================================
def snap_pin_to_bar(
    event_date: str,
    bars: list[BarDict],
    after_close: bool = False,
) -> str | None:
    """将事件日期顺延对齐到 K 线序列中第一个能反映该消息的真实交易日 bar['time'].

    🔗 全链路位置：
      • 谁触发我：你在网页切换『日线 / 周线 / 月线』时 -> server.py -> build_all_pins() 逐颗调用我；
      • 上游传什么进来：event_date（如周五 '2026-01-16'）、已按时间升序排好的 bars 列表、after_close（是否盘后发布）；
      • 我的返回值交给谁：已发生事件返回对齐后的 K 线日期（如 '2026-01-20'）画上历史 K 线；未来未发生事件返回 None（绝不倒贴回历史 K 线，由右侧未来催化水平轨专门承接）！
    """
    if not bars:
        return None

    # 已帮你算好「消息真正能反映进交易的最早目标日期 target_date」：
    # 如果是盘后发布（after_close=True），当天 16:00 收盘价已定格，生效日往后推 1 天
    if after_close:
        dt = datetime.strptime(event_date, "%Y-%m-%d").date() + timedelta(days=1)
        target_date = dt.strftime("%Y-%m-%d")
    else:
        target_date = event_date

    # -----------------------------------------------------------------
    # 🌱 Step 2.1 温柔填空（仅需写 4 行最朴素的 for + if + return！）
    #
    # 🎬 两条真数据慢动作回放：
    # 假设英伟达在周五 '2026-01-16' 盘后（after_close=True）发派息公告：
    # 上面已算出 target_date = '2026-01-17'（周六）；而下周一 01-19 马丁路德金日休市，
    # 所以 bars 里紧挨着的两根真实日线依次是：
    #   第 1 根 bar: {"time": "2026-01-16", "close": 186.23, ...}
    #   第 2 根 bar: {"time": "2026-01-20", "close": 178.07, ...}
    # • 第 1 轮循环拿出 '2026-01-16'：判断 bar["time"] >= target_date -> '2026-01-16' >= '2026-01-17' 为 False，不进 if，继续下一轮；
    # • 第 2 轮循环拿出 '2026-01-20'：判断 bar["time"] >= target_date -> '2026-01-20' >= '2026-01-17' 为 True！
    #   当场执行 return bar["time"] -> 精准返回 '2026-01-20'（自动跨过周末 + 周一法定假日！）；
    # • 如果整个 for 循环全跑完了都没找到（比如 2026-12-20 的未来事件），在循环外顶格 return None。
    #
    # ✍️ 温暖中文分步提示（共 4 行，删掉下方 NotImplementedError 后填入）：
    #   1) 写 for bar in bars: 按顺序拿出每一根 K 线字典；
    #   2) 缩进一层写 if bar["time"] >= target_date:
    #   3) 再缩进一层写 return bar["time"]
    #   4) 退回到跟 for 对齐的位置（循环外面！），写 return None
    # -----------------------------------------------------------------
    for bar in bars:
        if bar["time"]>=target_date:
            return bar["time"] # 函数只要撞上return，整个函数立刻断电，后面的代码一行都不会再跑，剩下的循环也一轮都不会再转
    return None 


# =====================================================================
# 积木 2（Step 2.2）：可复算异动与 P10~P90 量能参考带扫描器
# =====================================================================
def detect_gap_volume_pins(
    symbol: str,
    bars: list[BarDict],
    gap_pct_threshold: float = 3.0,
    vol_ratio_threshold: float = 2.0,
    vol_window: int = 20,
    news_events: list[dict[str, Any]] | None = None,
) -> list[PinDict]:
    """只读遍历 K 线列表，扫描跳空 ≥3% 或前20日均量 ≥2倍 的异动日，附 P10~P90 参考带与覆盖率.

    🔗 全链路位置：
      • 谁触发我：build_all_pins() 在组装全图图钉时调用我；
      • 上游传什么进来：symbol（如 'US:NVDA'）、bars（251 根日线或 53 根周线）以及新闻时间戳表；
      • 我的返回值交给谁：返回所有琥珀色 '[!]' 异动图钉列表（自带前20周期 P10~P90 参考带与落带率事实卡）。
    """
    if len(bars) <= vol_window:
        return []

    band_report = compute_volume_band_series(bars, vol_window=vol_window)
    coverage_pct = band_report["coverage_pct"]
    news_map = {item["bar_time"]: item for item in (news_events or []) if "bar_time" in item}
    pins: list[PinDict] = []

    for i in range(vol_window, len(bars)):
        prev_close = float(bars[i - 1]["close"])
        cur_bar = bars[i]
        past_bars = bars[i - vol_window : i]
        band = calc_volume_reference_band(past_bars)
        avg_vol = band["avg_vol"]

        if prev_close <= 0 or avg_vol <= 0:
            continue

        # -------------------------------------------------------------
        # 🌱 Step 2.2 温柔填空（仅需写约 6 行代码，含循环外最后的 return pins！）
        #
        # 🎬 两条真数据慢动作回放（来自真实 nvda_daily.csv）：
        # • 第 1 天（平淡日 '2026-08-26'）：prev_close=213.05, open=212.64, vol=1.799亿, avg_vol=1.18亿
        #   -> gap_pct = -0.19%, vol_ratio = 1.52x -> 既没满 3% 也没满 2.0 倍，if 不成立，跳过！
        # • 第 2 天（财报次日 '2026-08-27'）：prev_close=209.66, open=222.86, vol=2.989亿, avg_vol=1.168亿
        #   -> gap_pct = (222.86 - 209.66) / 209.66 * 100 = +6.30
        #   -> vol_ratio = 298909800 / 116800000 = 2.56
        #   -> abs(gap_pct) >= 3.0 成立！调 build_anomaly_pin(...) 造出图钉并 pins.append(pin) 装入篮子！
        #
        # ✍️ 温暖中文分步提示（删掉下方 NotImplementedError 后填入）：
        #   1) 算跳空百分比：gap_pct = (cur_bar["open"] - prev_close) / prev_close * 100
        #   2) 算放量倍数：vol_ratio = cur_bar["volume"] / avg_vol
        #   3) 判断是否达标（别忘了给 gap_pct 套 abs() 兼顾向下跳空大跌！）：
        #      if abs(gap_pct) >= gap_pct_threshold or vol_ratio >= vol_ratio_threshold:
        #   4) 缩进调现成打包器：
        #      pin = build_anomaly_pin(symbol, cur_bar, prev_close, gap_pct, vol_ratio, band, coverage_pct, news_map.get(cur_bar["time"]))
        #   5) 把图钉放进列表：pins.append(pin)   （💡 防坑口诀：直接写 pins.append(pin)，左边千万别写 pins = ！）
        #   6) 确认最底下（for 循环外面！）保留 return pins
        # -------------------------------------------------------------
        gap_pct=(cur_bar["open"]-prev_close)/prev_close *100
        vol_ratio=cur_bar["volume"]/avg_vol
        if abs(gap_pct)>=gap_pct_threshold or vol_ratio >=vol_ratio_threshold:
            pin=build_anomaly_pin(symbol,cur_bar,prev_close,gap_pct,vol_ratio,band,coverage_pct,news_map.get(cur_bar["time"]))
            pins.append(pin)

    return pins


# =====================================================================
# 积木 3：图钉总装器 —— 合并 E / S（默认显）与 D / !（按需显）并跨周期吸附
# =====================================================================
def build_all_pins(
    symbol: str,
    bars: list[BarDict],
    corporate_events: dict[str, list[dict[str, Any]]] | None = None,
    earnings_events: list[dict[str, Any]] | None = None,
    split_events: list[dict[str, Any]] | None = None,
    dividend_events: list[dict[str, Any]] | None = None,
    news_events: list[dict[str, Any]] | None = None,
) -> list[PinDict]:
    """将公司事件 (E/S/D) 经休市顺延吸附至当前周期 K 线，并与可复算异动 (!) 合并排序返回."""
    if not bars:
        return []

    ev_bundle = corporate_events or {}
    e_list = earnings_events if earnings_events is not None else ev_bundle.get("earnings", [])
    s_list = split_events if split_events is not None else ev_bundle.get("splits", [])
    d_list = dividend_events if dividend_events is not None else ev_bundle.get("dividends", [])
    n_list = news_events if news_events is not None else ev_bundle.get("news", [])

    bar_lookup = {b["time"]: b for b in bars}
    pins = detect_gap_volume_pins(symbol, bars, news_events=n_list)

    for category, event_list in (("E", e_list), ("S", s_list), ("D", d_list)):
        for ev in event_list:
            bar_time = snap_pin_to_bar(ev["date"], bars, after_close=bool(ev.get("after_close", False)))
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


# =====================================================================
# 积木 4（v2.4 同轴前瞻扩展）：未来催化水平鱼骨轨组装器与双轨策展硬门禁
# =====================================================================
ALLOWED_FUTURE_CATEGORIES = {"E", "S", "D", "C", "I", "H", "M"}
MAX_FUTURE_CATALYSTS_30D = 5


def generate_future_trading_days(
    last_bar_date: str,
    slot_count: int = 24,
    holidays: set[str] | None = None,
) -> list[str]:
    """从最后一根真实日线往后推算未来 N 个有效美股交易日（自动跳过周末与 NYSE 法定休市日）."""
    known_holidays = US_MARKET_HOLIDAYS if holidays is None else holidays
    cur = datetime.strptime(last_bar_date, "%Y-%m-%d").date()
    future_days: list[str] = []
    while len(future_days) < slot_count:
        cur += timedelta(days=1)
        d_str = cur.strftime("%Y-%m-%d")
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
    """将尚未发生的未来重磅催化投影至右侧水平虚点参考轨（支持 1D/1W/1M/1Q 全周期等比映射不丢事件）."""
    if not bars:
        return {"anchor_price": 0.0, "future_dates": [], "events": []}

    last_bar = bars[-1]
    last_date = last_bar["time"]
    anchor_price = float(last_bar["close"])
    # 始终扫描完整 horizon_slots 个未来交易日（默认 24 个交易日 ≈ 5 周），绝不因切到周/月/季线而漏掉中远期催化！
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
    # 轨道 A：固定日历直通（snap_pin_to_bar 返回 None 的未来财报/拆股/分红自动分流至此）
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

    # 轨道 B：CatalystCurator 子代理严选事件（硬门禁：必须命中白名单类别 + 必填原文链接防日期幻觉）
    for item in ev_bundle.get("future_catalysts", []):
        if item.get("date", "") <= last_date:
            continue
        if item.get("category") not in ALLOWED_FUTURE_CATEGORIES:
            continue
        if not str(item.get("source_url", "")).strip():
            continue
        candidates.append(dict(item))

    candidates.sort(key=lambda x: x["date"])
    # 密度硬上限：未来窗口最多保留前 5 条高影响事件，杜绝公关稿刷成“牛皮癣”
    curated = candidates[:MAX_FUTURE_CATALYSTS_30D]

    projected: list[dict[str, Any]] = []
    for idx, ev in enumerate(curated):
        day_idx = next((i + 1 for i, d in enumerate(scan_days) if d >= ev["date"]), None)
        if day_idx is None:
            continue
        if eff_visual_slots == len(scan_days):
            vis_slot = day_idx
        else:
            # 在周线/月线/季线视图下，按未来时间先后与交易日跨度平滑映射至右侧视觉槽位，保持全部事件清晰可见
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
