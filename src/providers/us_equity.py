"""Stage 01 · 第 1 站：美股日线行情取数器 (支持真实 Yahoo 接口解析 + 本地固定样例双模式).

全链路位置说明：
    [外部数据源 / 本地 CSV] ──▶ fetch_daily_bars() ──▶ 交给第 2 站 bars_store.py 存入 SQLite
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any
import urllib.request

from engine.resampler import load_daily_csv

BarDict = dict[str, Any]
DEFAULT_SAMPLE_DIR = Path(__file__).resolve().parents[2] / "data" / "sample"


def normalize_symbol(symbol: str) -> tuple[str, str]:
    """统一标的标识：把 'nvda' / 'NVDA' / 'US:NVDA' 规范化为 ('US:NVDA', 'NVDA')."""
    clean = symbol.strip().upper()
    if ":" in clean:
        market, ticker = clean.split(":", 1)
        return f"{market}:{ticker}", ticker
    return f"US:{clean}", clean


def parse_yahoo_chart_payload(payload: dict[str, Any]) -> list[BarDict]:
    """将 Yahoo Finance 图表接口返回的原始 JSON 字典，解析为项目标准日线字典列表."""
    result = payload["chart"]["result"][0]
    timestamps = result.get("timestamp") or []
    quote = result["indicators"]["quote"][0]

    bars: list[BarDict] = []
    ny_tz = timezone(timedelta(hours=-5))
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
        trade_date = datetime.fromtimestamp(ts, tz=ny_tz).strftime("%Y-%m-%d")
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
