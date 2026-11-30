"""Stage 01 · 第 1 站：美股日线行情取数器与 23/5 交易时段归属器.

全链路位置说明：
    [外部数据源 / 本地 CSV] ──▶ fetch_daily_bars() ──▶ 交给第 2 站 bars_store.py 存入 SQLite

美股 23/5 交易制度对齐说明（自美东 2026-12-06 周日晚 21:00 / 北京 12-07 周一 10:00 正式生效）：
    • 全周运行：美东周日 21:00 ET 至周五 20:00 ET（自动按 America/New_York 切换冬/夏令时）。
    • 每日五段切分：
        1) night          : 21:00–24:00 ET 及 00:00–04:00 ET（夜盘 Night Session）
        2) pre_market     : 04:00–09:30 ET（盘前）
        3) regular        : 09:30–16:00 ET（常规盘，含官方开/收盘集合竞价，日线默认权威口径）
        4) after_hours    : 16:00–20:00 ET（盘后）
        5) clearing_pause : 周一至周四 20:00–21:00 ET（1 小时强制清算、除权与交易日切换停盘窗）与周末闭市
    • 交易日归属铁律（SEC / DTCC 规则）：
        21:00–23:59:59 ET 成交归属【下一交易日】（例如周日晚 21:30 ET 归属周一交易日，绝不生成周日 K 线）；
        00:00–19:59:59 ET 成交归属【当日交易日】。
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
from typing import Any
import urllib.request
from zoneinfo import ZoneInfo

from engine.resampler import load_daily_csv
from storage.bars_store import US_MARKET_HOLIDAYS

BarDict = dict[str, Any]
DEFAULT_SAMPLE_DIR = Path(__file__).resolve().parents[2] / "data" / "sample"
NY_TZ = ZoneInfo("America/New_York")


def normalize_symbol(symbol: str) -> tuple[str, str]:
    """统一标的标识：把 'nvda' / 'NVDA' / 'US:NVDA' 规范化为 ('US:NVDA', 'NVDA')."""
    clean = symbol.strip().upper()
    if ":" in clean:
        market, ticker = clean.split(":", 1)
        return f"{market}:{ticker}", ticker
    return f"US:{clean}", clean


def classify_us_session(
    ts: int | float,
    holidays: set[str] | None = None,
) -> str:
    """按 Nasdaq / NYSE Arca 23/5 美东挂钟与节假日日历，切分秒级时间戳所属子时段."""
    known_holidays = US_MARKET_HOLIDAYS if holidays is None else holidays
    dt_et = datetime.fromtimestamp(ts, tz=NY_TZ)
    minutes = dt_et.hour * 60 + dt_et.minute

    # 每日 20:00–21:00 ET 为全市场强制清算、除权与系统维护停盘窗
    if 20 * 60 <= minutes < 21 * 60:
        return "clearing_pause"

    # 21:00 ET 开启的夜盘在制度上隶属下一日历日；若该目标日为周末或全天法定假日，则对应时段闭市
    nominal_date = dt_et.date() + timedelta(days=1) if dt_et.hour >= 21 else dt_et.date()
    if nominal_date.weekday() >= 5 or nominal_date.strftime("%Y-%m-%d") in known_holidays:
        return "clearing_pause"

    if minutes >= 21 * 60 or minutes < 4 * 60:
        return "night"
    if minutes < 9 * 60 + 30:
        return "pre_market"
    if minutes < 16 * 60:
        return "regular"
    return "after_hours"


def resolve_us_trade_date(
    ts: int | float,
    holidays: set[str] | None = None,
) -> str:
    """将 UTC 秒级时间戳转换为美股法定交易日 (Trade Date, 'YYYY-MM-DD').

    严格遵循 Nasdaq / NYSE Arca 23/5 与 DTCC 清算归属规则：
    - 美东 21:00–23:59:59 的夜盘成交（如周日晚 21:30 或周一晚 21:30）归属下一日历交易日；
    - 美东 20:00–21:00 清算窗内或周末/法定假日的盘外事件时间戳，自动顺延至最近开市交易日。
    """
    known_holidays = US_MARKET_HOLIDAYS if holidays is None else holidays
    dt_et = datetime.fromtimestamp(ts, tz=NY_TZ)
    candidate = dt_et.date()

    # 20:00 ET 当日日间盘已彻底封账，20:00–24:00（含 21:00 开启的新一轮夜盘）归入下一日历日
    if dt_et.hour >= 20:
        candidate += timedelta(days=1)

    # 若落入周六、周日或美股全天法定休市日，顺延至下一个有效开市交易日
    while candidate.weekday() >= 5 or candidate.strftime("%Y-%m-%d") in known_holidays:
        candidate += timedelta(days=1)

    return candidate.strftime("%Y-%m-%d")


def parse_yahoo_chart_payload(payload: dict[str, Any]) -> list[BarDict]:
    """将 Yahoo Finance 图表接口返回的原始 JSON 字典，解析为项目标准日线字典列表."""
    result = payload["chart"]["result"][0]
    timestamps = result.get("timestamp") or []
    quote = result["indicators"]["quote"][0]

    bars: list[BarDict] = []
    for ts, o, h, l, c, v in zip(
        timestamps,
        quote["open"],
        quote["high"],
        quote["low"],
        quote["close"],
        quote["volume"],
    ):
        if None in (o, h, l, c, v):
            continue
        trade_date = resolve_us_trade_date(ts)
        bars.append(
            {
                "time": trade_date,
                "open": round(float(o), 2),
                "high": round(float(h), 2),
                "low": round(float(l), 2),
                "close": round(float(c), 2),
                "volume": int(v),
            }
        )
    return bars


def fetch_daily_bars(
    symbol: str,
    sample_dir: Path | None = None,
    prefer_offline: bool = True,
) -> list[BarDict]:
    """获取指定美股的日线序列（日常练习默认优先读本地真实样例，防断网或接口限流）."""
    _, ticker = normalize_symbol(symbol)
    base_dir = sample_dir or DEFAULT_SAMPLE_DIR
    csv_file = base_dir / f"{ticker.lower()}_daily.csv"

    if prefer_offline and csv_file.exists():
        return load_daily_csv(csv_file)

    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1d&range=1y"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    return parse_yahoo_chart_payload(payload)
