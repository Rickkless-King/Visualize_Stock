"""Optional columnar storage for complete daily-bar snapshots using native DuckDB (zero pyarrow bloat)."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from hashlib import sha256
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import threading

import duckdb

INSTALL = "python -m pip install duckdb"
COLUMNS = ("symbol", "time", "open", "high", "low", "close", "volume")
_WRITER_LOCK = threading.Lock()
_WRITER_CON: duckdb.DuckDBPyConnection | None = None


def _get_writer_conn() -> duckdb.DuckDBPyConnection:
    global _WRITER_CON
    if _WRITER_CON is None:
        _WRITER_CON = duckdb.connect(":memory:")
        _WRITER_CON.execute(
            "CREATE TABLE IF NOT EXISTS _pq_bars(symbol VARCHAR, time VARCHAR, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT)"
        )
    return _WRITER_CON


def parquet_path(directory, symbol):
    if not re.fullmatch(r"(?:US:|OKX:)?[A-Z0-9][A-Z0-9.-]{0,30}", symbol):
        raise ValueError(f"Invalid symbol: {symbol!r}")
    return Path(directory) / (symbol.replace(":", "_") + ".parquet")


def write_bars_parquet(parquet_dir, symbol, bars):
    """Atomically replace this symbol's complete snapshot via DuckDB native ZSTD Parquet writer."""
    path = parquet_path(parquet_dir, symbol)
    rows = []
    seen = set()
    for bar in bars:
        day = date.fromisoformat(str(bar["time"])).isoformat()
        if day in seen:
            raise ValueError(f"Duplicate trading day: {symbol} {day}")
        seen.add(day)
        rows.append(
            (
                symbol,
                day,
                float(bar["open"]),
                float(bar["high"]),
                float(bar["low"]),
                float(bar["close"]),
                int(bar["volume"]),
            )
        )

    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        with _WRITER_LOCK:
            con = _get_writer_conn()
            con.execute("DELETE FROM _pq_bars")
            chunk_size = 500
            for start in range(0, len(rows), chunk_size):
                chunk = rows[start : start + chunk_size]
                placeholders = ",".join(["(?,?,?,?,?,?,?)"] * len(chunk))
                flat = []
                for r in chunk:
                    flat.extend(r)
                con.execute(f"INSERT INTO _pq_bars VALUES {placeholders}", flat)
            con.execute("COPY _pq_bars TO ? (FORMAT PARQUET, COMPRESSION ZSTD)", [str(temporary)])
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def query_universe_bars_duckdb(parquet_dir, symbols, start_date, end_date):
    """Return ordered daily rows in an inclusive interval. Missing symbols yield no rows."""
    start, end = (date.fromisoformat(str(v)).isoformat() for v in (start_date, end_date))
    if start > end:
        raise ValueError("start_date > end_date")
    paths = [parquet_path(parquet_dir, s) for s in dict.fromkeys(symbols)]
    files = [str(p) for p in paths if p.is_file()]
    if not files:
        return []
    with duckdb.connect() as con:
        result = con.execute(
            """
            SELECT symbol, time, open, high, low, close, volume FROM read_parquet(?)
            WHERE time BETWEEN ? AND ? ORDER BY symbol, time
            """,
            [files, start, end],
        ).fetchall()
    return [dict(zip(COLUMNS, row, strict=True)) for row in result]


def generate_synthetic_universe_sample(base_bars, symbols):
    """Return {symbol: bars} for benchmark use only. Accept one series or a map of seeds."""
    seeds = (
        [list(base_bars[k]) for k in sorted(base_bars)]
        if isinstance(base_bars, Mapping)
        else [list(base_bars)]
    )
    if not seeds or not all(seeds):
        raise ValueError("行情种子不能为空")
    sample = {}
    for symbol in symbols:
        seed = int.from_bytes(sha256(symbol.encode()).digest()[:8], "big")
        price_factor = (50 + seed % 300) / 100
        volume_factor = (40 + (seed // 300) % 200) / 100
        sample[symbol] = [
            {
                "symbol": symbol,
                "time": b["time"],
                **{k: round(float(b[k]) * price_factor, 4) for k in COLUMNS[2:6]},
                "volume": round(int(b["volume"]) * volume_factor),
            }
            for b in seeds[seed % len(seeds)]
        ]
    return sample
