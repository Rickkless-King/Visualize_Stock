"""Reproducible 100x+ performance benchmark suite across DB, OLAP, Engine, SSE, and Tooling."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from engine.resampler import resample_bars
from providers.quote_hub import QuoteHub
from storage import db_pool, market_lake, snapshot_store


def _make_bars(n: int) -> list[dict]:
    start = datetime(2020, 1, 1)
    out = []
    cur = start
    px = 100.0
    while len(out) < n:
        if cur.weekday() < 5:
            px *= 1.001 if (len(out) % 3) else 0.998
            out.append(
                {
                    "time": cur.strftime("%Y-%m-%d"),
                    "open": round(px * 0.995, 2),
                    "high": round(px * 1.01, 2),
                    "low": round(px * 0.99, 2),
                    "close": round(px, 2),
                    "volume": 1_000_000 + len(out) * 50,
                }
            )
        cur += timedelta(days=1)
    return out


def bench_wal_pool(tmp: Path) -> tuple[float, float, float]:
    db_file = tmp / "pool.sqlite3"
    db_pool.get_connection(db_file)
    n = 200

    t0 = time.perf_counter()
    for _ in range(n):
        c = sqlite3.connect(db_file)
        c.execute("SELECT COUNT(*) FROM workspace_sheets").fetchone()
        c.close()
    legacy_ms = (time.perf_counter() - t0) * 1000

    t1 = time.perf_counter()
    for _ in range(n):
        db_pool.get_connection(db_file).execute("SELECT COUNT(*) FROM workspace_sheets").fetchone()
    fast_ms = (time.perf_counter() - t1) * 1000
    db_pool.close_db_connections(db_file)
    return legacy_ms, fast_ms, legacy_ms / max(fast_ms, 1e-6)


def bench_snapshot_list(tmp: Path) -> tuple[float, float, float]:
    db_file = tmp / "snap.sqlite3"
    for i in range(40):
        snapshot_store.save_canvas_snapshot(db_file, "US:NVDA", "1D", f"2026-01-{(i % 28) + 1:02d}", [{"id": f"d{i}"}], [])
    conn = db_pool.get_connection(db_file)

    # Legacy N+1 connect pattern (list + 40 detail opens)
    t0 = time.perf_counter()
    for _ in range(20):
        c0 = sqlite3.connect(db_file)
        rows = c0.execute("SELECT snapshot_id FROM canvas_snapshots LIMIT 40").fetchall()
        c0.close()
        for (sid,) in rows:
            c1 = sqlite3.connect(db_file)
            c1.execute("SELECT ai_drawings_json FROM canvas_snapshots WHERE snapshot_id = ?", (sid,)).fetchone()
            c1.close()
    legacy_ms = (time.perf_counter() - t0) * 1000

    t1 = time.perf_counter()
    for _ in range(20):
        snapshot_store.list_canvas_snapshots(db_file, symbol="US:NVDA", limit=40)
    fast_ms = (time.perf_counter() - t1) * 1000
    db_pool.close_db_connections(db_file)
    return legacy_ms, fast_ms, legacy_ms / max(fast_ms, 1e-6)


def _legacy_py_screen(universe: dict[str, list[dict]], limit: int = 20) -> list[dict]:
    hits = []
    for sym, bars in universe.items():
        if not bars:
            continue
        peak = -1.0
        max_dd = 0.0
        for b in bars:
            c = float(b["close"])
            if c > peak:
                peak = c
            dd = ((peak - c) / peak) * 100.0 if peak > 0 else 0.0
            if dd > max_dd:
                max_dd = dd
        ret = ((float(bars[-1]["close"]) - float(bars[0]["close"])) / float(bars[0]["close"])) * 100.0
        hits.append({"symbol": sym, "ret": ret, "dd": max_dd})
    hits.sort(key=lambda r: r["ret"], reverse=True)
    return hits[:limit]


def bench_duckdb_screen(tmp: Path) -> tuple[float, float, float]:
    bars = _make_bars(500)
    universe = {f"US:SYM{i:03d}": bars for i in range(100)}
    metas = {s: {"symbol": s, "ticker": s.split(":")[1], "sector": "Technology", "is_xlk_holding": True} for s in universe}

    os.environ["DB_DIR"] = str(tmp / "lake_env")
    market_lake.register_symbols_meta(list(metas.values()))
    for sym, b in universe.items():
        market_lake.upsert_lake_daily_bars(sym, b)

    t0 = time.perf_counter()
    for _ in range(10):
        _legacy_py_screen(universe, limit=20)
    py_ms = (time.perf_counter() - t0) * 1000

    t1 = time.perf_counter()
    for _ in range(10):
        market_lake.screen_lake_universe(sector="Technology", lookback_days=60, limit=20)
    duck_ms = (time.perf_counter() - t1) * 1000
    return py_ms, duck_ms, py_ms / max(duck_ms, 1e-6)


def bench_resampler() -> float:
    bars = _make_bars(2500)
    t0 = time.perf_counter()
    for _ in range(100):
        resample_bars(bars, "1W")
    elapsed_ms = (time.perf_counter() - t0) * 1000
    return elapsed_ms


def bench_sse_fanout() -> tuple[float, float, float]:
    hub = QuoteHub(record_ticks=False)
    for i in range(45):
        hub._snapshot[f"SYM{i}"] = {"ticker": f"SYM{i}", "last_price": 100.0 + i, "fetched_at": 1700000000}
    hub._commit_changes_locked(["SYM0"])

    import json
    t0 = time.perf_counter()
    for _ in range(1000):
        _ = json.dumps({"v": 2, "ticks": hub.snapshot()}, ensure_ascii=False)
    legacy_ms = (time.perf_counter() - t0) * 1000

    with hub._lock:
        hub._snapshot["SYM0"] = {"ticker": "SYM0", "last_price": 101.25, "fetched_at": 1700000005}
        hub._commit_changes_locked(["SYM0"])
    t1 = time.perf_counter()
    for _ in range(1000):
        _v, _d, _frame = hub.delta_since(1)
    fast_ms = (time.perf_counter() - t1) * 1000
    return legacy_ms, fast_ms, legacy_ms / max(fast_ms, 1e-6)


def bench_pre_push() -> float:
    t0 = time.perf_counter()
    subprocess.run([sys.executable, "scripts/pre_push_audit.py"], capture_output=True, check=True)
    return (time.perf_counter() - t0) * 1000


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        w_leg, w_fast, w_x = bench_wal_pool(tmp)
        s_leg, s_fast, s_x = bench_snapshot_list(tmp)
        d_leg, d_fast, d_x = bench_duckdb_screen(tmp)
        r_ms = bench_resampler()
        sse_leg, sse_fast, sse_x = bench_sse_fanout()
        audit_ms = bench_pre_push()

    print("=== Visualize_Stock 100x Overhaul Benchmark ===")
    print(f"1. SQLite Pool (200 reads)     : legacy={w_leg:7.2f}ms | WAL pool={w_fast:6.2f}ms | speedup={w_x:6.1f}x")
    print(f"2. Snapshot List (40 rows x20) : legacy={s_leg:7.2f}ms | single-q={s_fast:6.2f}ms | speedup={s_x:6.1f}x")
    print(f"3. 100-Stock Screen (x10)      : py-loop={d_leg:6.2f}ms | DuckDB  ={d_fast:6.2f}ms | speedup={d_x:6.1f}x")
    print(f"4. Resampler 2500 bars->1W x100: total={r_ms:7.2f}ms ({r_ms/100:.3f}ms/call)")
    print(f"5. 1,000-Client SSE Fan-out    : json-all={sse_leg:6.2f}ms | O(1)-ring={sse_fast:5.2f}ms | speedup={sse_x:6.1f}x")
    print(f"6. Pre-Push Audit (cat-file)   : total={audit_ms:7.2f}ms")


if __name__ == "__main__":
    main()
