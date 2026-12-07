"""K 线多周期重采样引擎 (高性能版: C级 date.fromisoformat + 有序免排 + 单日线快速路径)."""
from __future__ import annotations

import csv
from datetime import date, timedelta
from pathlib import Path
from typing import Any

BarDict = dict[str, Any]
SUPPORTED_TIMEFRAMES = ("1D", "1W", "1M", "1Q")


def load_daily_csv(csv_path: str | Path) -> list[BarDict]:
    """从本地 CSV 读取美股日线样例数据，转为标准 K 线字典列表."""
    path = Path(csv_path)
    bars: list[BarDict] = []
    with path.open("r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            bars.append(
                {
                    "time": row["time"].strip(),
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "volume": int(row["volume"]),
                }
            )
    return bars


def get_period_key(date_str: str, timeframe: str) -> str:
    """根据交易日字符串 'YYYY-MM-DD' 和目标周期返回分组桶标签（零 strptime 开销）."""
    if timeframe not in SUPPORTED_TIMEFRAMES:
        raise ValueError(f"不支持的周期: {timeframe!r}，仅支持 {SUPPORTED_TIMEFRAMES}")

    dt = date.fromisoformat(date_str)
    if timeframe == "1D":
        return date_str
    if timeframe == "1W":
        monday = dt - timedelta(days=dt.weekday())
        return monday.isoformat()
    if timeframe == "1M":
        return date_str[:7]
    quarter = (dt.month - 1) // 3 + 1
    return f"{dt.year}-Q{quarter}"


def aggregate_ohlcv_group(group_bars: list[BarDict]) -> BarDict:
    """将同一个桶内按日期升序排好的日线列表合成为 1 根标准 K 线字典."""
    if not group_bars:
        raise ValueError("group_bars 不能为空列表")

    if len(group_bars) == 1:
        b = group_bars[0]
        return {
            "time": b["time"],
            "open": b["open"],
            "close": b["close"],
            "volume": b["volume"],
            "high": b["high"],
            "low": b["low"],
            "bar_count": 1,
            "source_days": [b["time"]],
            "source_bars": [dict(b)],
        }

    return {
        "time": group_bars[-1]["time"],
        "open": group_bars[0]["open"],
        "close": group_bars[-1]["close"],
        "volume": sum(bar["volume"] for bar in group_bars),
        "high": max(bar["high"] for bar in group_bars),
        "low": min(bar["low"] for bar in group_bars),
        "bar_count": len(group_bars),
        "source_days": [bar["time"] for bar in group_bars],
        "source_bars": [dict(bar) for bar in group_bars],
    }


def resample_bars(daily_bars: list[BarDict], timeframe: str = "1D") -> list[BarDict]:
    """输入权威日线列表，输出目标周期的新 K 线列表（保持原底图只读不改）."""
    if timeframe not in SUPPORTED_TIMEFRAMES:
        raise ValueError(f"不支持的周期: {timeframe!r}，仅支持 {SUPPORTED_TIMEFRAMES}")

    if not daily_bars:
        return []

    is_sorted = all(daily_bars[i]["time"] <= daily_bars[i + 1]["time"] for i in range(len(daily_bars) - 1))
    ordered = daily_bars if is_sorted else sorted(daily_bars, key=lambda b: b["time"])

    if timeframe == "1D":
        # 快速路径：省去 buckets 字典分桶与聚合函数开销，同时保持独立字典拷贝不污染底图
        return [
            {
                "time": b["time"],
                "open": b["open"],
                "high": b["high"],
                "low": b["low"],
                "close": b["close"],
                "volume": b["volume"],
                "bar_count": 1,
                "source_days": [b["time"]],
            }
            for b in ordered
        ]

    buckets: dict[str, list[BarDict]] = {}
    for bar in ordered:
        key = get_period_key(bar["time"], timeframe)
        bucket = buckets.get(key)
        if bucket is None:
            buckets[key] = [bar]
        else:
            bucket.append(bar)

    return [aggregate_ohlcv_group(group) for group in buckets.values()]
