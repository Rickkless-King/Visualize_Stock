"""Optional columnar storage for complete daily-bar snapshots; no selection rules."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from hashlib import sha256
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

INSTALL = "python -m pip install duckdb pyarrow"
COLUMNS = ("symbol", "time", "open", "high", "low", "close", "volume")


def parquet_path(directory, symbol):
    if not re.fullmatch(r"(?:US:)?[A-Z0-9][A-Z0-9.-]{0,30}", symbol):
        raise ValueError(f"Invalid symbol: {symbol!r}")
    return Path(directory) / (symbol.replace(":", "_") + ".parquet")


def write_bars_parquet(parquet_dir, symbol, bars):
    """Atomically replace this symbol's complete snapshot. Dates are ISO trading dates."""
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise RuntimeError(f"Parquet 写入需要 pyarrow。安装命令：{INSTALL}") from exc

    path = parquet_path(parquet_dir, symbol)
    schema = pa.schema([("symbol", pa.string()), ("time", pa.string()),
                        *[(k, pa.float64()) for k in COLUMNS[2:6]], ("volume", pa.int64())])
    rows = []
    seen = set()
    for bar in bars:
        day = date.fromisoformat(str(bar["time"])).isoformat()
        if day in seen:
            raise ValueError(f"Duplicate trading day: {symbol} {day}")
        seen.add(day)
        rows.append({"symbol": symbol, "time": day, **{k: bar[k] for k in COLUMNS[2:]}})
    table = pa.Table.from_pylist(rows, schema=schema)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        pq.write_table(table, temporary, compression="zstd")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def query_universe_bars_duckdb(parquet_dir, symbols, start_date, end_date):
    """Return ordered daily rows in an inclusive interval. Missing symbols yield no rows."""
    try:
        import duckdb
    except ImportError as exc:
        raise RuntimeError(f"Parquet 查询需要 duckdb。安装命令：{INSTALL}") from exc
    start, end = (date.fromisoformat(str(v)).isoformat() for v in (start_date, end_date))
    if start > end:
        raise ValueError("start_date > end_date")
    paths = [parquet_path(parquet_dir, s) for s in dict.fromkeys(symbols)]
    files = [str(p) for p in paths if p.is_file()]
    if not files:
        return []
    with duckdb.connect() as con:
        result = con.execute("""
            SELECT symbol, time, open, high, low, close, volume FROM read_parquet(?)
            WHERE time BETWEEN ? AND ? ORDER BY symbol, time
        """, [files, start, end]).fetchall()
    return [dict(zip(COLUMNS, row, strict=True)) for row in result]


def generate_synthetic_universe_sample(base_bars, symbols):
    """Return {symbol: bars} for benchmark use only. Accept one series or a map of seeds.

    Each symbol deterministically selects a source series and fixed price/volume scales.
    Source dates and OHLC order survive; the generated values are not market observations.
    """
    seeds = ([list(base_bars[k]) for k in sorted(base_bars)] if isinstance(base_bars, Mapping)
             else [list(base_bars)])
    if not seeds or not all(seeds):
        raise ValueError("行情种子不能为空")
    sample = {}
    for symbol in symbols:
        seed = int.from_bytes(sha256(symbol.encode()).digest()[:8], "big")
        price_factor = (50 + seed % 300) / 100
        volume_factor = (40 + (seed // 300) % 200) / 100
        sample[symbol] = [
            {"symbol": symbol, "time": b["time"],
             **{k: round(float(b[k]) * price_factor, 4) for k in COLUMNS[2:6]},
             "volume": round(int(b["volume"]) * volume_factor)}
            for b in seeds[seed % len(seeds)]
        ]
    return sample
