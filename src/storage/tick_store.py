"""夜间/盘后分钟级价格记录器.

为什么需要它：Yahoo 的 5 分钟序列只覆盖 04:00–20:00 ET，21:00–04:00 的夜盘整段没有
分钟级历史；CNBC / Yahoo fulldayPrice 只能给「此刻一个价」。所以想画出真实的夜盘曲线，
只能自己把每次轮询到的价格记下来。

存储策略（按分钟聚合，避免撑爆库）：
    - 一行 = 某个标的的某一分钟；同一分钟内多次轮询只更新最后价；
    - 只在「进入新的一分钟」或「价格变化」时写，静默时段不产生垃圾行；
    - 默认保留 7 天，写入时顺手清理。
    45 只 × 每只每分钟约 2 行 ≈ 13 万行/天，一周不到百万行，SQLite 完全扛得住。
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

_LOCK = threading.Lock()
_READY: set[str] = set()

_DDL = """
CREATE TABLE IF NOT EXISTS intraday_ticks (
    symbol     TEXT    NOT NULL,
    minute     INTEGER NOT NULL,
    price      REAL    NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (symbol, minute)
);
CREATE INDEX IF NOT EXISTS idx_intraday_ticks_minute ON intraday_ticks (minute);
"""


def resolve_db_path() -> Path:
    """与 app.server 保持一致的库路径解析（DB_DIR 优先）."""
    name = "market_bars.sqlite3"
    db_dir = os.environ.get("DB_DIR")
    if db_dir:
        return Path(db_dir) / name
    return Path(__file__).resolve().parents[2] / "data" / name


def _ensure(db_path: Path) -> None:
    key = str(db_path)
    if key in _READY:
        return
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as con:
        con.executescript(_DDL)
        con.commit()
    _READY.add(key)


def record_prices(prices: dict[str, float], *, db_path: Path | None = None, now: float | None = None) -> int:
    """批量写入一分钟价格。prices 形如 {"NVDA": 136.87, ...}，返回实际写入行数."""
    if not prices:
        return 0
    path = db_path or resolve_db_path()
    _ensure(path)
    ts = int(now if now is not None else time.time())
    minute = ts - (ts % 60)
    rows = [(sym.upper(), minute, float(px), ts) for sym, px in prices.items() if px and px > 0]
    if not rows:
        return 0
    cutoff = minute - 7 * 24 * 3600
    with _LOCK, sqlite3.connect(path, timeout=10) as con:
        con.executemany(
            "INSERT INTO intraday_ticks (symbol, minute, price, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(symbol, minute) DO UPDATE SET price=excluded.price, updated_at=excluded.updated_at",
            rows,
        )
        con.execute("DELETE FROM intraday_ticks WHERE minute < ?", (cutoff,))
        con.commit()
    return len(rows)


def load_series(
    symbol: str,
    *,
    since: int,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """读取某标的从 since（epoch 秒）起的分钟价格序列."""
    path = db_path or resolve_db_path()
    try:
        _ensure(path)
        with sqlite3.connect(path, timeout=10) as con:
            cur = con.execute(
                "SELECT minute, price FROM intraday_ticks WHERE symbol=? AND minute>=? ORDER BY minute",
                (symbol.upper().removeprefix("US:"), int(since)),
            )
            return [{"ts": int(m), "price": float(p)} for m, p in cur.fetchall()]
    except Exception:
        return []


def prune(days: int = 7, *, db_path: Path | None = None) -> int:
    path = db_path or resolve_db_path()
    cutoff = int(time.time()) - days * 24 * 3600
    try:
        _ensure(path)
        with _LOCK, sqlite3.connect(path, timeout=10) as con:
            cur = con.execute("DELETE FROM intraday_ticks WHERE minute < ?", (cutoff,))
            con.commit()
            return cur.rowcount or 0
    except Exception:
        return 0


def stats(*, db_path: Path | None = None) -> dict[str, Any]:
    path = db_path or resolve_db_path()
    try:
        _ensure(path)
        with sqlite3.connect(path, timeout=10) as con:
            total = con.execute("SELECT COUNT(*) FROM intraday_ticks").fetchone()[0]
            syms = con.execute("SELECT COUNT(DISTINCT symbol) FROM intraday_ticks").fetchone()[0]
            span = con.execute("SELECT MIN(minute), MAX(minute) FROM intraday_ticks").fetchone()
            return {"rows": total, "symbols": syms, "from": span[0], "to": span[1]}
    except Exception as exc:
        return {"error": str(exc)}
