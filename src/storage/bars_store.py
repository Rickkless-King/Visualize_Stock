"""Stage 01 · 第 2 站：SQLite 权威日线存储与休市缺口体检器.

全链路位置说明：
    上游 us_equity.py 抓回日线列表
        ──▶ save_daily_bars() 幂等防重落库（抓两遍绝不翻倍！）
        ──▶ find_missing_weekdays() 检查除周末与法定假日外有无漏采缺口
        ──▶ load_stored_daily_bars() 读出权威日线交给第 3 站 resampler.py 合成周/月线
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
from typing import Any

BarDict = dict[str, Any]

# 2025-11 至 2027-12 美股 NYSE/Nasdaq 法定全天休市日表（美东交易日历口径）
# 说明：
#   1) 用于区分“正常法定休市”与“程序漏抓缺口”；
#   2) 兼容 2026-12-06 生效的 Nasdaq / NYSE Arca 23/5 制度：美东周日晚 21:00 开出的夜盘在清算上
#      统一归属周一交易日（绝不产生周日日线）；若周一恰逢下表法定假日，则前一周日晚夜盘同步闭市。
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
    "2026-12-25",  # 圣诞节（23/5 启动后首个全天休市日）
    # 2027 全年（覆盖春招演示与实盘周期）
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


def init_db(db_path: str | Path) -> None:
    """初始化本地 SQLite 日线表，联合主键 (symbol, time) 确保同一股票同一天只有唯一一条记录."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_bars (
                symbol TEXT NOT NULL,
                time   TEXT NOT NULL,
                open   REAL NOT NULL,
                high   REAL NOT NULL,
                low    REAL NOT NULL,
                close  REAL NOT NULL,
                volume INTEGER NOT NULL,
                PRIMARY KEY (symbol, time)
            )
            """
        )
        conn.commit()


def save_daily_bars(db_path: str | Path, symbol: str, bars: list[BarDict]) -> int:
    """将日线列表幂等写入 SQLite（重复导入不会翻倍，价格更正会自动覆盖），返回当前库内该股总条数.

    🔗 全链路位置：
      • 谁调用我：点击网页『重新导入日线』按钮 -> server.py 调用我；
      • 谁给我数据：上游 us_equity.py 传进来的 bars（251 根日线字典列表）；
      • 写错会怎样：如果没用 INSERT OR REPLACE，点两次导入就会存成 502 条，周成交量直接翻倍！
    """
    init_db(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        # -----------------------------------------------------------------
        # 🌱 Step 1.2 温柔填空（仅需写约 5 行最朴素的 for 循环！）
        #
        # 🎬 两条真数据慢动作演示：
        # 假设 bars 里有 2 根日线：bar_1('2025-11-26') 和 bar_2('2025-11-28')。
        # 因为建表时设了 PRIMARY KEY (symbol, time)，只要用 SQL 语句：
        #     "INSERT OR REPLACE INTO daily_bars (symbol, time, open, high, low, close, volume) VALUES (?, ?, ?, ?, ?, ?, ?)"
        # 第 1 次跑：库里还没有 ('US:NVDA', '2025-11-26') -> 新增进去（共 2 条）；
        # 第 2 次再跑同一批数据：发现主键已存在 -> 原地替换更新，总条数依然是 2 条，绝不翻倍！
        #
        # ✍️ 分步小提示：
        # 1) 写 for bar in bars: 遍历每根日线字典；
        # 2) 在循环里调 conn.execute(上面的SQL字符串, (symbol, bar["time"], bar["open"], bar["high"], bar["low"], bar["close"], bar["volume"]))
        # 3) 循环外已帮你写好 conn.commit() 和统计总条数返回，删掉下面这行 NotImplementedError 即可！
        # -----------------------------------------------------------------
        sql="INSERT OR REPLACE INTO daily_bars (symbol,time,open,high,low,close,volume) VALUES(?,?,?,?,?,?,?)"
        for bar in bars:
            conn.execute(
                sql,
                (symbol,bar["time"],bar["open"],bar["high"],bar["low"],bar["close"],bar["volume"]),
            )

        conn.commit()
        row = conn.execute(
            "SELECT COUNT(*) FROM daily_bars WHERE symbol = ?",
            (symbol,),
        ).fetchone()
        return int(row[0]) if row else 0


def load_stored_daily_bars(db_path: str | Path, symbol: str) -> list[BarDict]:
    """从 SQLite 按日期升序读取指定股票的全部权威日线."""
    init_db(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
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
    start_dt = datetime.strptime(bars[0]["time"], "%Y-%m-%d").date()
    end_dt = datetime.strptime(bars[-1]["time"], "%Y-%m-%d").date()

    missing: list[str] = []
    cur = start_dt
    while cur <= end_dt:
        date_str = cur.strftime("%Y-%m-%d")
        if cur.weekday() < 5 and date_str not in known_holidays and date_str not in existing_dates:
            missing.append(date_str)
        cur += timedelta(days=1)
    return missing
