"""Offline warm-query benchmark; the temporary databases disappear on exit."""
import csv
import importlib.util
from pathlib import Path
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from storage.parquet_duckdb import COLUMNS, INSTALL, generate_synthetic_universe_sample, write_bars_parquet

# Identical full scans: one cross-sectional result per day. Prices are fixed-point
# in this aggregate to make equality independent of floating-point reduction order.
SELECT = """SELECT time, COUNT(*), SUM(CAST(ROUND(close * 10000) AS BIGINT)), SUM(volume)
            FROM {} GROUP BY time ORDER BY time"""


def measure(con, sql, args=()):
    expected = con.execute(sql, args).fetchall()
    timings = []
    for _ in range(7):
        start = perf_counter()
        rows = con.execute(sql, args).fetchall()
        timings.append(1000 * (perf_counter() - start))
        assert rows == expected
    return expected, median(timings)


def main():
    seeds = {}
    for ticker in ("nvda", "aapl"):
        with (ROOT / f"data/sample/{ticker}_daily.csv").open() as stream:
            seeds[ticker] = list(csv.DictReader(stream))
        assert len(seeds[ticker]) == 251
    universe = generate_synthetic_universe_sample(seeds, [f"US:SIM{i:03}" for i in range(100)])
    with TemporaryDirectory() as tmp:
        sql = sqlite3.connect(Path(tmp) / "bars.sqlite3")
        try:
            sql.execute("CREATE TABLE bars(symbol TEXT,time TEXT,open REAL,high REAL,low REAL,close REAL,volume INTEGER)")
            sql.executemany("INSERT INTO bars VALUES(?,?,?,?,?,?,?)",
                            (tuple(b[k] for k in COLUMNS) for bars in universe.values() for b in bars))
            sql.commit()
            control, elapsed = measure(sql, SELECT.format("bars"))
        finally:
            sql.close()
        assert len(control) == 251 and all(row[1] == 100 for row in control)
        print("| 引擎（25,100 行，预热后 7 次） | 每日聚合结果数 | 中位耗时 ms |")
        print("|---|---:|---:|")
        print(f"| SQLite | {len(control)} | {elapsed:.3f} |")
        if any(importlib.util.find_spec(name) is None for name in ("duckdb", "pyarrow")):
            print("| DuckDB / Parquet | — | 缺少可选依赖 |")
            print(f"\n安装命令：{INSTALL}")
            return
        import duckdb
        files = [str(write_bars_parquet(tmp, s, bars)) for s, bars in universe.items()]
        with duckdb.connect() as db:
            result, elapsed = measure(db, SELECT.format("read_parquet(?)"), [files])
        assert result == control, "跨引擎聚合值不一致"
        print(f"| DuckDB / Parquet | {len(result)} | {elapsed:.3f} |")


if __name__ == "__main__":
    main()
