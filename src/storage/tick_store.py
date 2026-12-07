"""夜间/盘后分钟级价格记录器 (SQLite WAL + 小时级清理节流 + DuckDB Lake + GCS 小时增量 Sink)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
import time
from typing import Any

from storage.db_pool import db_write, get_connection, resolve_default_db_path
from storage.market_lake import upsert_lake_ticks

_PRUNE_LOCK = threading.Lock()
_LAST_PRUNE_AT: dict[str, float] = {}
_GCS_HYDRATED: set[str] = set()
_LAST_GCS_FLUSH: float = 0.0
_GCS_HOUR_BUFFER: dict[str, dict[str, list[dict[str, Any]]]] = {}
_GCS_LOCK = threading.Lock()


def resolve_db_path() -> Path:
    return resolve_default_db_path()


def _gcs_bucket():
    bucket_name = os.getenv("MARKET_BUCKET", "").strip()
    if not bucket_name:
        return None
    from storage.market_cloud import bucket
    return bucket(bucket_name)


def _sync_gcs_hourly_sink(rows: list[tuple[str, int, float, int]]) -> None:
    """Persist 1-minute night/intraday ticks to GCS hourly shards so Cloud Run redeploys keep curves."""
    bkt = _gcs_bucket()
    if bkt is None or not rows:
        return
    now = time.monotonic()
    with _GCS_LOCK:
        for sym, minute, px, _ in rows:
            dt = datetime.fromtimestamp(minute, timezone.utc)
            shard = dt.strftime("%Y-%m-%d/%H")
            by_sym = _GCS_HOUR_BUFFER.setdefault(shard, {})
            by_sym.setdefault(sym, []).append({"ts": minute, "price": px})
        global _LAST_GCS_FLUSH
        if now - _LAST_GCS_FLUSH < 120.0:
            return
        _LAST_GCS_FLUSH = now
        snapshot = dict(_GCS_HOUR_BUFFER)
        _GCS_HOUR_BUFFER.clear()

    def _upload() -> None:
        for shard, sym_map in snapshot.items():
            blob = bkt.blob(f"ticks/{shard}.json")
            existing: dict[str, dict[int, float]] = {}
            try:
                raw = json.loads(blob.download_as_bytes())
                for s, pts in (raw.get("symbols") or {}).items():
                    existing[s] = {int(p["ts"]): float(p["price"]) for p in pts}
            except Exception:
                pass
            for s, pts in sym_map.items():
                cur = existing.setdefault(s, {})
                for p in pts:
                    cur[int(p["ts"])] = float(p["price"])
            payload = {
                "shard": shard,
                "symbols": {
                    s: [{"ts": ts, "price": px} for ts, px in sorted(mp.items())]
                    for s, mp in existing.items()
                },
            }
            try:
                blob.upload_from_string(json.dumps(payload, separators=(",", ":")), content_type="application/json")
            except Exception:
                pass

    threading.Thread(target=_upload, daemon=True).start()


def _hydrate_from_gcs_if_needed(symbol: str, since: int, db_path: Path) -> None:
    bkt = _gcs_bucket()
    if bkt is None:
        return
    clean_sym = symbol.upper().removeprefix("US:")
    now_ts = int(time.time())
    shards = {
        datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d/%H")
        for t in range(max(since, now_ts - 24 * 3600), now_ts + 3600, 3600)
    }
    to_check = [s for s in sorted(shards) if s not in _GCS_HYDRATED]
    if not to_check:
        return
    rows: list[tuple[str, int, float, int]] = []
    for shard in to_check:
        _GCS_HYDRATED.add(shard)
        try:
            raw = json.loads(bkt.blob(f"ticks/{shard}.json").download_as_bytes())
            for s, pts in (raw.get("symbols") or {}).items():
                for p in pts:
                    rows.append((s.upper(), int(p["ts"]), float(p["price"]), now_ts))
        except Exception:
            continue
    if rows:
        with db_write(db_path) as con:
            con.executemany(
                "INSERT OR IGNORE INTO intraday_ticks (symbol, minute, price, updated_at) VALUES (?,?,?,?)",
                rows,
            )
            con.commit()
        try:
            upsert_lake_ticks(rows)
        except Exception:
            pass
    _ = clean_sym


def record_prices(prices: dict[str, float], *, db_path: Path | None = None, now: float | None = None) -> int:
    """批量写入一分钟价格（单连接 WAL + 每小时清理节流 + 同步 DuckDB 湖）."""
    if not prices:
        return 0
    path = db_path or resolve_db_path()
    ts = int(now if now is not None else time.time())
    minute = ts - (ts % 60)
    rows = [(sym.upper(), minute, float(px), ts) for sym, px in prices.items() if px and px > 0]
    if not rows:
        return 0

    key = str(path)
    do_prune = False
    with _PRUNE_LOCK:
        if (time.monotonic() - _LAST_PRUNE_AT.get(key, 0.0)) >= 3600.0:
            _LAST_PRUNE_AT[key] = time.monotonic()
            do_prune = True

    with db_write(path) as con:
        con.executemany(
            "INSERT INTO intraday_ticks (symbol, minute, price, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(symbol, minute) DO UPDATE SET price=excluded.price, updated_at=excluded.updated_at",
            rows,
        )
        if do_prune:
            cutoff = minute - 7 * 24 * 3600
            con.execute("DELETE FROM intraday_ticks WHERE minute < ?", (cutoff,))
        con.commit()

    try:
        upsert_lake_ticks(rows)
    except Exception:
        pass
    try:
        _sync_gcs_hourly_sink(rows)
    except Exception:
        pass
    return len(rows)


def load_series(
    symbol: str,
    *,
    since: int,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """读取某标的从 since（epoch 秒）起的分钟价格序列."""
    path = db_path or resolve_db_path()
    clean_sym = symbol.upper().removeprefix("US:")
    try:
        _hydrate_from_gcs_if_needed(clean_sym, since, path)
        con = get_connection(path)
        cur = con.execute(
            "SELECT minute, price FROM intraday_ticks WHERE symbol=? AND minute>=? ORDER BY minute",
            (clean_sym, int(since)),
        )
        return [{"ts": int(m), "price": float(p)} for m, p in cur.fetchall()]
    except Exception:
        return []


def prune(days: int = 7, *, db_path: Path | None = None) -> int:
    path = db_path or resolve_db_path()
    cutoff = int(time.time()) - days * 24 * 3600
    try:
        with db_write(path) as con:
            cur = con.execute("DELETE FROM intraday_ticks WHERE minute < ?", (cutoff,))
            con.commit()
            return cur.rowcount or 0
    except Exception:
        return 0


def stats(*, db_path: Path | None = None) -> dict[str, Any]:
    path = db_path or resolve_db_path()
    try:
        con = get_connection(path)
        total = con.execute("SELECT COUNT(*) FROM intraday_ticks").fetchone()[0]
        syms = con.execute("SELECT COUNT(DISTINCT symbol) FROM intraday_ticks").fetchone()[0]
        span = con.execute("SELECT MIN(minute), MAX(minute) FROM intraday_ticks").fetchone()
        return {"rows": total, "symbols": syms, "from": span[0], "to": span[1]}
    except Exception as exc:
        return {"error": str(exc)}
