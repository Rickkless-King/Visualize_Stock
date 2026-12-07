"""Stage 01 · 第 2 站：SQLite WAL 权威日线存储 + 半日早盘休市表 + 休市缺口体检器."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

from storage.db_pool import db_write, get_connection
from storage.market_lake import upsert_lake_daily_bars

BarDict = dict[str, Any]

# 2025-11 至 2027-12 美股 NYSE/Nasdaq 法定全天休市日表（美东交易日历口径）
US_MARKET_HOLIDAYS: set[str] = {
    # 2025 年末
    "2025-11-27",  # 感恩节
    "2025-12-25",  # 圣诞节
    # 2026 全年
    "2026-01-01",  # 元旦
    "2026-01-19",  # 马丁路德金纪念日
    "2026-02-16",  # 总统日
    "2026-04-03",  # 耶稣受难日
    "2026-05-25",  # 阵亡将士纪念日
    "2026-06-19",  # 六月节
    "2026-07-03",  # 独立日补休（7/4 周六，周五闭市）
    "2026-09-07",  # 劳工节
    "2026-11-26",  # 感恩节
    "2026-12-25",  # 圣诞节
    # 2027 全年
    "2027-01-01",  # 元旦
    "2027-01-18",  # 马丁路德金纪念日
    "2027-02-15",  # 总统日
    "2027-03-26",  # 耶稣受难日
    "2027-05-31",  # 阵亡将士纪念日
    "2027-06-18",  # 六月节补休
    "2027-07-05",  # 独立日补休
    "2027-09-06",  # 劳工节
    "2027-11-25",  # 感恩节
    "2027-12-24",  # 圣诞节补休
}

# NYSE / Nasdaq 法定半日早盘提前收盘日（常规盘 13:00 ET 收盘，盘后至 17:00 ET）
US_EARLY_CLOSE_DATES: set[str] = {
    "2025-11-28",  # 感恩节次日
    "2025-12-24",  # 平安夜
    "2026-11-27",  # 感恩节次日
    "2026-12-24",  # 平安夜
    "2027-11-26",  # 感恩节次日
}


def init_db(db_path: str | Path) -> None:
    """确保本地 SQLite 日线表存在（通过 WAL 连接池仅初始化一次）."""
    get_connection(db_path)


def save_daily_bars(db_path: str | Path, symbol: str, bars: list[BarDict]) -> int:
    """将日线列表幂等批量写入 SQLite WAL 并同步进 DuckDB 市场湖."""
    if not bars:
        conn = get_connection(db_path)
        row = conn.execute("SELECT COUNT(*) FROM daily_bars WHERE symbol = ?", (symbol,)).fetchone()
        return int(row[0]) if row else 0

    rows = [
        (
            symbol,
            str(bar["time"]),
            float(bar["open"]),
            float(bar["high"]),
            float(bar["low"]),
            float(bar["close"]),
            int(bar["volume"]),
        )
        for bar in bars
    ]
    with db_write(db_path) as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO daily_bars (symbol,time,open,high,low,close,volume) VALUES(?,?,?,?,?,?,?)",
            rows,
        )
        conn.commit()
        row = conn.execute("SELECT COUNT(*) FROM daily_bars WHERE symbol = ?", (symbol,)).fetchone()
        total = int(row[0]) if row else 0

    try:
        upsert_lake_daily_bars(symbol, bars)
    except Exception:
        pass
    return total


def load_stored_daily_bars(db_path: str | Path, symbol: str) -> list[BarDict]:
    """从 SQLite 按日期升序读取指定股票的全部权威日线."""
    conn = get_connection(db_path)
    rows = conn.execute(
        """
        SELECT time, open, high, low, close, volume
        FROM daily_bars
        WHERE symbol = ?
        ORDER BY time ASC
        """,
        (symbol,),
    ).fetchall()

    return [
        {
            "time": r[0],
            "open": float(r[1]),
            "high": float(r[2]),
            "low": float(r[3]),
            "close": float(r[4]),
            "volume": int(r[5]),
        }
        for r in rows
    ]


def find_missing_weekdays(
    bars: list[BarDict],
    holidays: set[str] | None = None,
) -> list[str]:
    """检查日线起止区间内是否存在漏采交易日（自动跳过周六日与已知美股法定假日）."""
    if len(bars) < 2:
        return []

    known_holidays = US_MARKET_HOLIDAYS if holidays is None else holidays
    existing_dates = {b["time"] for b in bars}
    start_dt = date.fromisoformat(bars[0]["time"])
    end_dt = date.fromisoformat(bars[-1]["time"])

    missing: list[str] = []
    cur = start_dt
    while cur <= end_dt:
        date_str = cur.isoformat()
        if cur.weekday() < 5 and date_str not in known_holidays and date_str not in existing_dates:
            missing.append(date_str)
        cur += timedelta(days=1)
    return missing
