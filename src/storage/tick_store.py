"""夜间/盘后分钟级价格记录器（本地 SQLite + 云端小时分片持久化）.

为什么需要它：Yahoo 的 5 分钟序列只覆盖 04:00–20:00 ET，21:00–04:00 的夜盘整段没有
分钟级历史；CNBC / Yahoo fulldayPrice 只能给「此刻一个价」。所以想画出真实的夜盘曲线，
只能自己把每次轮询到的价格记下来。

存储策略（按分钟聚合，避免撑爆库）：
    - 一行 = 某个标的的某一分钟；同一分钟内多次轮询只更新最后价；
    - 只在「进入新的一分钟」或「价格变化」时写，静默时段不产生垃圾行；
    - 默认保留 7 天，写入时顺手清理。
    45 只 × 每只每分钟约 2 行 ≈ 13 万行/天，一周不到百万行，SQLite 完全扛得住。

为什么还要写云端（MARKET_BUCKET）：
    Cloud Run 的容器磁盘是临时的，每次重新部署/实例回收都会清空本地库，
    之前采到的夜盘分钟数据就全丢了（用户实测：部署一次就清零一次）。
    所以这里额外把分钟点按小时分片落到对象存储（ticks/YYYY-MM-DD/HH.json），
    容器重启后第一次读某标的时自动从云端补回来（hydrate）。
    写入失败绝不影响主流程：全部 try/except 吞掉，采集照常进行。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

_LOCK = threading.Lock()
_READY: set[str] = set()

# ---- 云端分片持久化状态 ----
_GCS_LOCK = threading.Lock()
_GCS_BUFFER: dict[str, dict[str, list[dict[str, Any]]]] = {}
_GCS_LAST_FLUSH: float = 0.0
_GCS_HYDRATED: set[str] = set()
GCS_FLUSH_INTERVAL = 120.0  # 秒：两次上传之间的最小间隔，避免频繁打对象存储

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


# =====================================================================
# 云端分片：ticks/YYYY-MM-DD/HH.json（UTC 小时）
# =====================================================================
def _gcs_bucket():
    """返回桶对象；未配置 MARKET_BUCKET 或依赖缺失时返回 None（本地开发即降级为空操作）."""
    name = (os.getenv("MARKET_BUCKET") or "").strip()
    if not name:
        return None
    try:
        from storage.market_cloud import bucket

        return bucket(name)
    except Exception:
        return None


def _shard_of(minute: int) -> str:
    return datetime.fromtimestamp(int(minute), timezone.utc).strftime("%Y-%m-%d/%H")


def _upload_shards(bkt, snapshot: dict[str, dict[str, list[dict[str, Any]]]]) -> None:
    """把缓冲区合并进对应小时分片：先读旧内容、按 (symbol, ts) 去重合并、再整体写回."""
    for shard, sym_map in snapshot.items():
        try:
            blob = bkt.blob(f"ticks/{shard}.json")
            existing: dict[str, dict[int, float]] = {}
            try:
                raw = json.loads(blob.download_as_bytes())
                for sym, pts in (raw.get("symbols") or {}).items():
                    existing[sym] = {int(p["ts"]): float(p["price"]) for p in pts}
            except Exception:
                existing = {}
            for sym, pts in sym_map.items():
                cur = existing.setdefault(sym, {})
                for p in pts:
                    cur[int(p["ts"])] = float(p["price"])
            payload = {
                "shard": shard,
                "symbols": {
                    sym: [{"ts": ts, "price": px} for ts, px in sorted(points.items())]
                    for sym, points in existing.items()
                },
            }
            blob.upload_from_string(
                json.dumps(payload, separators=(",", ":")), content_type="application/json"
            )
        except Exception:
            # 单个分片失败不影响其它分片，更不影响本地采集
            continue


def _sync_gcs_hourly_sink(rows: Iterable[tuple[str, int, float, int]]) -> None:
    """把刚写入的分钟点暂存到内存缓冲，按 GCS_FLUSH_INTERVAL 节流后异步上传."""
    bkt = _gcs_bucket()
    if bkt is None:
        return
    rows = list(rows)
    if not rows:
        return
    now = time.monotonic()
    global _GCS_LAST_FLUSH
    with _GCS_LOCK:
        for sym, minute, px, _ in rows:
            _GCS_BUFFER.setdefault(_shard_of(minute), {}).setdefault(sym, []).append(
                {"ts": int(minute), "price": float(px)}
            )
        if now - _GCS_LAST_FLUSH < GCS_FLUSH_INTERVAL:
            return
        _GCS_LAST_FLUSH = now
        snapshot = {k: v for k, v in _GCS_BUFFER.items()}
        _GCS_BUFFER.clear()
    threading.Thread(target=_upload_shards, args=(bkt, snapshot), daemon=True).start()


def _hydrate_from_gcs_if_needed(symbol: str, since: int, db_path: Path) -> int:
    """本地查不到时，从云端小时分片把最近的分钟点补回本地库（每个分片只读一次）."""
    bkt = _gcs_bucket()
    if bkt is None:
        return 0
    now_ts = int(time.time())
    # 只补最近 24 小时：足够覆盖「关站一夜」的场景，又不会首次调用就拉几十个分片。
    start = max(int(since), now_ts - 24 * 3600)
    shards = {
        _shard_of(t) for t in range(start - start % 3600, now_ts + 3600, 3600)
    }
    todo = [s for s in sorted(shards) if s not in _GCS_HYDRATED]
    if not todo:
        return 0
    rows: list[tuple[str, int, float, int]] = []
    for shard in todo:
        _GCS_HYDRATED.add(shard)
        try:
            raw = json.loads(bkt.blob(f"ticks/{shard}.json").download_as_bytes())
        except Exception:
            continue
        for sym, pts in (raw.get("symbols") or {}).items():
            for p in pts:
                try:
                    rows.append((str(sym).upper(), int(p["ts"]), float(p["price"]), now_ts))
                except Exception:
                    continue
    if not rows:
        return 0
    try:
        _ensure(db_path)
        with _LOCK, sqlite3.connect(db_path, timeout=10) as con:
            con.executemany(
                "INSERT OR IGNORE INTO intraday_ticks (symbol, minute, price, updated_at) VALUES (?,?,?,?)",
                rows,
            )
            con.commit()
    except Exception:
        return 0
    return len(rows)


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
    # 本地写完就顺手往云端缓冲一份：容器被回收后还能从云端补回来。
    _sync_gcs_hourly_sink(rows)
    return len(rows)


def load_series(
    symbol: str,
    *,
    since: int,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """读取某标的从 since（epoch 秒）起的分钟价格序列；本地为空时自动从云端补."""
    path = db_path or resolve_db_path()
    clean = symbol.upper().removeprefix("US:")

    def _query() -> list[dict[str, Any]]:
        with sqlite3.connect(path, timeout=10) as con:
            cur = con.execute(
                "SELECT minute, price FROM intraday_ticks WHERE symbol=? AND minute>=? ORDER BY minute",
                (clean, int(since)),
            )
            return [{"ts": int(m), "price": float(p)} for m, p in cur.fetchall()]

    try:
        _ensure(path)
        # 为什么无条件尝试补：容器一启动 QuoteHub 就开始记录，本地库立刻就有几条最新点，
        # 如果按「本地为空才补」判断，重启前那十几个小时的数据永远补不回来（实测踩过）。
        # 这里按「分片」去重：同一个小时分片整个进程只下载一次，代价可忽略。
        _hydrate_from_gcs_if_needed(clean, since, path)
        return _query()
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
