"""Warm-cache exact-row benchmarks. Setup, validation and cleanup are outside timings."""
import argparse
from contextlib import ExitStack, closing
import csv
from importlib.util import find_spec
from pathlib import Path
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from storage.parquet_duckdb import COLUMNS, INSTALL, generate_synthetic_universe_sample, write_bars_parquet

QUERIES = {
    "每日聚合": """SELECT time, count(*), sum(CAST(round(close*10000) AS BIGINT)), sum(volume)
                   FROM {} GROUP BY time ORDER BY time""",
    # 两列无法确定峰谷发生顺序。相对每股固定的首日收盘基准，扫描最大涨幅与最差涨跌幅。
    "两列涨跌幅": """SELECT b.symbol, round(100.0*(min(b.close)/r.base-1),6),
                       round(100.0*(max(b.close)/r.base-1),6)
                     FROM {} b JOIN refs r ON b.symbol=r.symbol
                     GROUP BY b.symbol,r.base ORDER BY b.symbol""",
}


def benchmark(n, seeds, directory, parquet):
    daily = len(next(iter(seeds.values())))
    files = []
    refs = []
    times = {}
    with ExitStack() as stack:
        sql = stack.enter_context(closing(sqlite3.connect(directory / "bars.sqlite3")))
        sql.execute("CREATE TABLE bars(symbol TEXT,time TEXT,open REAL,high REAL,low REAL,close REAL,volume INTEGER)")
        for offset in range(0, n, daily):
            symbol = f"US:SIM{offset // daily:06}"
            bars = generate_synthetic_universe_sample(seeds, [symbol])[symbol][:n-offset]
            refs.append((symbol, bars[0]["close"]))
            sql.executemany("INSERT INTO bars VALUES(?,?,?,?,?,?,?)",
                            (tuple(b[k] for k in COLUMNS) for b in bars))
            if parquet:
                files.append(str(write_bars_parquet(directory, symbol, bars)))
        sources = [("SQLite", sql, "bars", [])]
        connections = [sql]
        if parquet:
            import duckdb
            db = stack.enter_context(duckdb.connect())
            single = str(directory / "merged.parquet")
            db.execute("COPY (SELECT * FROM read_parquet(?) ORDER BY symbol,time) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)", [files, single])
            sources.extend([("多文件", db, "read_parquet(?)", [files]), ("单文件", db, "read_parquet(?)", [single])])
            connections.append(db)
        for conn in connections:
            conn.execute("CREATE TEMP TABLE refs(symbol VARCHAR PRIMARY KEY,base DOUBLE)")
            conn.executemany("INSERT INTO refs VALUES(?,?)", refs)
        sql.commit()
        for title, template in QUERIES.items():
            control = sql.execute(template.format("bars")).fetchall()
            if title == "每日聚合":
                assert sum(row[1] for row in control) == n
            for label, conn, source, params in sources:
                query = template.format(source)
                rows = conn.execute(query, params).fetchall()
                assert rows == control, (label, title, "结果不一致")
                samples = []
                for _ in range(7):
                    start = perf_counter()
                    conn.execute(query, params).fetchall()
                    samples.append((perf_counter() - start) * 1000)
                times[title, label] = median(samples)
            cells = [f"{times[title, label]:.3f}" for label, *_ in sources]
            print(f"| {n} | {len(refs)} | {title} | " + " | ".join(cells + (["—","—"] if not parquet else [])) + " |", flush=True)
    return times


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scales", default="25000,100000", help="Comma-separated positive row counts")
    args = parser.parse_args()
    try:
        scales = sorted(set(map(int, args.scales.split(","))))
        if min(scales) < 1:
            raise ValueError
    except ValueError:
        parser.error("--scales requires positive integers")
    seeds = {}
    for symbol in ("nvda", "aapl"):
        with (ROOT / f"data/sample/{symbol}_daily.csv").open() as f:
            seeds[symbol] = list(csv.DictReader(f))
    parquet = all(find_spec(name) for name in ("duckdb", "pyarrow"))
    print("| 行数 | 标的数 | 查询 | SQLite ms | 多文件 ms | 单文件 ms |\n|---:|---:|---|---:|---:|---:|")
    results = {}
    for n in scales:
        with TemporaryDirectory() as tmp:
            results[n] = benchmark(n, seeds, Path(tmp), parquet)
    if not parquet:
        print("比较需要可选依赖：" + INSTALL)
        return
    for title in QUERIES:
        for label in ("多文件", "单文件"):
            wins = [n for n, times in results.items() if times[title,label] < times[title,"SQLite"]]
            print(f"{title} / {label}：首个实测领先档 {wins[0]} 行；领先档 {wins}" if wins
                  else f"{title} / {label}：所测规模均未领先。")


if __name__ == "__main__":
    main()
