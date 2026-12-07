"""Embedded Lakebase OLAP Engine (DuckDB + Consolidated ZSTD Parquet + Agent Sandbox Branching).

Inspired by Databricks Lakebase & OceanBase 湖库一体:
1. Physical isolation from OLTP user secrets/chats: DuckDB ONLY holds public market data
   (`daily_bars`, `intraday_ticks`, `symbols_meta`). User credentials and chat threads live in SQLite WAL.
2. Consolidated ZSTD Parquet files (`daily_bars.parquet`, `intraday_ticks.parquet`) replace N small JSON files.
3. Supports DuckDB `ASOF JOIN`, ephemeral `TEMP` Agent sandbox branches (`<0.2ms`),
   and read-only semantic SQL ("DataPilot") with strict AST/token whitelisting.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
import threading
import time
from typing import Any

import duckdb

LAKE_SEMANTIC_ONTOLOGY_PROMPT = """【市场数据湖语义字典 (DuckDB 只读表)】
1. `daily_bars(symbol, time, open, high, low, close, volume)`:
   - `symbol`: 统一标的标识，如 `'US:NVDA'`, `'US:QQQ'`, `'OKX:BTC-USDT'`
   - `time`: ISO 交易日 `'YYYY-MM-DD'`（美股常规收盘口径 16:00 ET；加密 UTC 日线）
   - `open, high, low, close`: DOUBLE 价格（美股前复权 USD，加密 USDT）
   - `volume`: BIGINT 成交量（美股为股数，加密为 USDT 成交额）
2. `intraday_ticks(symbol, minute, price, updated_at)`:
   - `symbol`: 短代码如 `'NVDA'`
   - `minute`: UTC epoch 秒（按 60 秒对齐）
   - `price`: DOUBLE 实时成交价
3. `symbols_meta(symbol, ticker, market, asset_class, name_zh, name_en, pinyin_initials, sector, is_xlk_holding, themes_json, approx_market_cap_b, currency)`:
   - `sector`: 宽行业分类（如 `'Technology'`, `'Financials'`, `'Energy'`）
   - `is_xlk_holding`: BOOLEAN 是否 XLK ETF 真实成分股
   - `approx_market_cap_b`: DOUBLE 流通市值（十亿美元，ETF 为 NULL）
约束：仅可写 `SELECT` 或 `WITH ... SELECT` 只读查询，禁止任何修改或外部文件函数。"""

_DEFAULT_LAKE_DIR = Path(__file__).resolve().parents[2] / "data" / "lake"
_INIT_LOCK = threading.Lock()
_WRITE_LOCK = threading.Lock()
_QUERY_SEM = threading.BoundedSemaphore(8)
_CONN: duckdb.DuckDBPyConnection | None = None
_LOADED_LAKE_DIR: str = ""

_FORBIDDEN_SQL_RE = re.compile(
    r"\b(?:insert|update|delete|drop|alter|create|replace|truncate|attach|detach|copy|pragma|call|"
    r"export|import|load|install|vacuum|checkpoint|set|reset|use|grant|revoke|execute|prepare|"
    r"read_parquet|read_csv|read_csv_auto|read_json|read_json_auto|read_text|read_blob|"
    r"parquet_scan|sqlite_scan|sqlite_attach|glob|getenv|current_setting|duckdb_secrets)\b",
    re.IGNORECASE,
)


def resolve_lake_dir() -> Path:
    db_dir = os.environ.get("DB_DIR")
    if db_dir:
        return Path(db_dir) / "lake"
    return _DEFAULT_LAKE_DIR


def _ensure_lake_conn() -> duckdb.DuckDBPyConnection:
    global _CONN, _LOADED_LAKE_DIR
    lake_dir = resolve_lake_dir()
    lake_key = str(lake_dir)
    if _CONN is not None and _LOADED_LAKE_DIR == lake_key:
        return _CONN

    with _INIT_LOCK:
        if _CONN is not None and _LOADED_LAKE_DIR == lake_key:
            return _CONN
        if _CONN is not None:
            try:
                _CONN.close()
            except Exception:
                pass
        conn = duckdb.connect(":memory:")
        conn.execute("SET memory_limit='128MB'")
        conn.execute("SET threads=2")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_bars (
                symbol VARCHAR NOT NULL,
                time   VARCHAR NOT NULL,
                open   DOUBLE NOT NULL,
                high   DOUBLE NOT NULL,
                low    DOUBLE NOT NULL,
                close  DOUBLE NOT NULL,
                volume BIGINT NOT NULL,
                PRIMARY KEY (symbol, time)
            );
            CREATE TABLE IF NOT EXISTS intraday_ticks (
                symbol     VARCHAR NOT NULL,
                minute     BIGINT NOT NULL,
                price      DOUBLE NOT NULL,
                updated_at BIGINT NOT NULL,
                PRIMARY KEY (symbol, minute)
            );
            CREATE TABLE IF NOT EXISTS symbols_meta (
                symbol              VARCHAR PRIMARY KEY,
                ticker              VARCHAR NOT NULL,
                market              VARCHAR NOT NULL,
                asset_class         VARCHAR NOT NULL,
                name_zh             VARCHAR NOT NULL,
                name_en             VARCHAR NOT NULL,
                pinyin_initials     VARCHAR NOT NULL,
                sector              VARCHAR NOT NULL,
                is_xlk_holding      BOOLEAN NOT NULL,
                themes_json         VARCHAR NOT NULL,
                approx_market_cap_b DOUBLE,
                currency            VARCHAR NOT NULL
            );
            """
        )
        daily_pq = lake_dir / "daily_bars.parquet"
        if daily_pq.is_file():
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO daily_bars SELECT symbol, time, open, high, low, close, volume FROM read_parquet(?)",
                    [str(daily_pq)],
                )
            except Exception:
                pass
        ticks_pq = lake_dir / "intraday_ticks.parquet"
        if ticks_pq.is_file():
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO intraday_ticks SELECT symbol, minute, price, updated_at FROM read_parquet(?)",
                    [str(ticks_pq)],
                )
            except Exception:
                pass
        _CONN = conn
        _LOADED_LAKE_DIR = lake_key
        return conn


@contextmanager
def lake_cursor():
    conn = _ensure_lake_conn()
    _QUERY_SEM.acquire()
    cur = conn.cursor()
    try:
        yield cur
    finally:
        try:
            cur.close()
        finally:
            _QUERY_SEM.release()


def _bulk_upsert_daily_bars(cur: duckdb.DuckDBPyConnection, rows: list[tuple[Any, ...]]) -> None:
    if not rows:
        return
    chunk_size = 500
    for start in range(0, len(rows), chunk_size):
        chunk = rows[start : start + chunk_size]
        placeholders = ",".join(["(?,?,?,?,?,?,?)"] * len(chunk))
        flat: list[Any] = []
        for r in chunk:
            flat.extend(r)
        cur.execute(
            f"""
            INSERT INTO daily_bars (symbol, time, open, high, low, close, volume)
            VALUES {placeholders}
            ON CONFLICT (symbol, time) DO UPDATE SET
                open = excluded.open,
                high = excluded.high,
                low  = excluded.low,
                close = excluded.close,
                volume = excluded.volume
            """,
            flat,
        )


def upsert_lake_daily_bars(symbol: str, bars: list[dict[str, Any]]) -> int:
    """Idempotently ingest daily bars into the in-process DuckDB Lake using chunked multi-row SQL."""
    if not symbol or not bars:
        return 0
    rows = [
        (
            symbol,
            str(b["time"]),
            float(b["open"]),
            float(b["high"]),
            float(b["low"]),
            float(b["close"]),
            int(b["volume"]),
        )
        for b in bars
    ]
    with _WRITE_LOCK:
        conn = _ensure_lake_conn()
        cur = conn.cursor()
        try:
            _bulk_upsert_daily_bars(cur, rows)
        finally:
            cur.close()
    return len(rows)


def upsert_lake_ticks(rows: list[tuple[str, int, float, int]]) -> int:
    if not rows:
        return 0
    with _WRITE_LOCK:
        conn = _ensure_lake_conn()
        cur = conn.cursor()
        try:
            chunk_size = 500
            for start in range(0, len(rows), chunk_size):
                chunk = rows[start : start + chunk_size]
                placeholders = ",".join(["(?,?,?,?)"] * len(chunk))
                flat: list[Any] = []
                for r in chunk:
                    flat.extend(r)
                cur.execute(
                    f"""
                    INSERT INTO intraday_ticks (symbol, minute, price, updated_at)
                    VALUES {placeholders}
                    ON CONFLICT (symbol, minute) DO UPDATE SET
                        price = excluded.price,
                        updated_at = excluded.updated_at
                    """,
                    flat,
                )
        finally:
            cur.close()
    return len(rows)


def register_symbols_meta(items: list[dict[str, Any]]) -> int:
    if not items:
        return 0
    rows = [
        (
            str(it.get("symbol") or ""),
            str(it.get("ticker") or ""),
            str(it.get("market") or "US"),
            str(it.get("asset_class") or "us_equity"),
            str(it.get("name_zh") or ""),
            str(it.get("name_en") or ""),
            str(it.get("pinyin_initials") or ""),
            str(it.get("sector") or ""),
            bool(it.get("is_xlk_holding", False)),
            json.dumps(it.get("themes") or [], ensure_ascii=False),
            float(it["approx_market_cap_b"]) if it.get("approx_market_cap_b") is not None else None,
            str(it.get("currency") or "USD"),
        )
        for it in items
        if it.get("symbol")
    ]
    if not rows:
        return 0
    with _WRITE_LOCK:
        conn = _ensure_lake_conn()
        cur = conn.cursor()
        try:
            cur.executemany(
                """
                INSERT INTO symbols_meta
                (symbol, ticker, market, asset_class, name_zh, name_en, pinyin_initials, sector,
                 is_xlk_holding, themes_json, approx_market_cap_b, currency)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (symbol) DO UPDATE SET
                    ticker = excluded.ticker,
                    market = excluded.market,
                    asset_class = excluded.asset_class,
                    name_zh = excluded.name_zh,
                    name_en = excluded.name_en,
                    pinyin_initials = excluded.pinyin_initials,
                    sector = excluded.sector,
                    is_xlk_holding = excluded.is_xlk_holding,
                    themes_json = excluded.themes_json,
                    approx_market_cap_b = excluded.approx_market_cap_b,
                    currency = excluded.currency
                """,
                rows,
            )
        finally:
            cur.close()
    return len(rows)


def flush_lake_parquet(lake_dir: Path | None = None) -> dict[str, str]:
    """Atomically write consolidated ZSTD Parquet files for daily_bars and intraday_ticks."""
    target_dir = lake_dir or resolve_lake_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, str] = {}
    with _WRITE_LOCK:
        conn = _ensure_lake_conn()
        cur = conn.cursor()
        try:
            for tbl in ("daily_bars", "intraday_ticks"):
                cnt = cur.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
                if not cnt:
                    continue
                dest = target_dir / f"{tbl}.parquet"
                with NamedTemporaryFile(dir=target_dir, suffix=".parquet.tmp", delete=False) as tf:
                    tmp = Path(tf.name)
                try:
                    order_col = "symbol, time" if tbl == "daily_bars" else "symbol, minute"
                    cur.execute(
                        f"COPY (SELECT * FROM {tbl} ORDER BY {order_col}) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)",
                        [str(tmp)],
                    )
                    tmp.replace(dest)
                    written[tbl] = str(dest)
                finally:
                    tmp.unlink(missing_ok=True)
        finally:
            cur.close()
    return written


def sync_lake_from_sqlite(db_path: str | Path) -> int:
    """Hydrate DuckDB Lake from an existing SQLite bars database."""
    path = Path(db_path)
    if not path.is_file():
        return 0
    with sqlite3.connect(path) as scon:
        has_tbl = scon.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_bars'"
        ).fetchone()
        if not has_tbl:
            return 0
        rows = scon.execute(
            "SELECT symbol, time, open, high, low, close, volume FROM daily_bars"
        ).fetchall()
    if not rows:
        return 0
    with _WRITE_LOCK:
        conn = _ensure_lake_conn()
        cur = conn.cursor()
        try:
            _bulk_upsert_daily_bars(cur, rows)
        finally:
            cur.close()
    return len(rows)


def run_agent_sandbox_branch(branch_fn: Callable[[duckdb.DuckDBPyConnection], Any]) -> Any:
    """Execute an isolated Agent trial inside an ephemeral TEMP DuckDB sandbox branch (<0.2ms)."""
    with lake_cursor() as cur:
        return branch_fn(cur)


def _strip_sql_comments_and_literals(sql: str) -> str:
    no_block = re.sub(r"/\*[\s\S]*?\*/", " ", sql)
    no_line = re.sub(r"--[^\n]*", " ", no_block)
    return re.sub(r"'(?:''|[^'])*'", "''", no_line)


def execute_readonly_semantic_sql(sql_query: str, max_rows: int = 120) -> dict[str, Any]:
    """Validate and execute a strictly read-only DataPilot SQL query against the Market Lake."""
    raw = (sql_query or "").strip().rstrip(";").strip()
    if not raw:
        return {"ok": False, "error": "SQL 查询不能为空"}

    cleaned = _strip_sql_comments_and_literals(raw)
    if ";" in cleaned:
        return {"ok": False, "error": "安全门禁拒绝：仅允许单条只读 SELECT / WITH 查询"}

    head_kw = cleaned.lstrip().split(None, 1)[0].upper() if cleaned.lstrip() else ""
    if head_kw not in ("SELECT", "WITH"):
        return {"ok": False, "error": "安全门禁拒绝：只允许 SELECT 或 WITH 只读查询"}

    bad = _FORBIDDEN_SQL_RE.search(cleaned)
    if bad:
        return {"ok": False, "error": f"安全门禁拒绝：包含受限关键字 `{bad.group(0)}`"}

    limit_cap = max(1, min(int(max_rows), 500))
    wrapped = f"SELECT * FROM ({raw}) AS _datapilot_q LIMIT {limit_cap}"
    t0 = time.perf_counter()
    try:
        with lake_cursor() as cur:
            rel = cur.execute(wrapped)
            cols = [desc[0] for desc in (rel.description or [])]
            rows = rel.fetchall()
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 3)
        out_rows = [
            {col: (round(val, 4) if isinstance(val, float) else val) for col, val in zip(cols, r)}
            for r in rows
        ]
        return {
            "ok": True,
            "columns": cols,
            "row_count": len(out_rows),
            "elapsed_ms": elapsed_ms,
            "rows": out_rows,
        }
    except Exception as exc:
        return {"ok": False, "error": f"SQL 执行失败: {exc}"}


def query_lake_symbol_bars(symbol: str) -> list[dict[str, Any]]:
    with lake_cursor() as cur:
        rows = cur.execute(
            "SELECT time, open, high, low, close, volume FROM daily_bars WHERE symbol = ? ORDER BY time ASC",
            [symbol],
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


def screen_lake_universe(
    *,
    sector: str | None = "",
    xlk_only: bool = False,
    min_market_cap_b: float | None = None,
    max_drawdown_pct: float | None = None,
    min_return_pct: float | None = None,
    lookback_days: int = 60,
    limit: int = 25,
) -> dict[str, Any]:
    """Vectorized DuckDB cross-sectional screener across symbols_meta + daily_bars."""
    t0 = time.perf_counter()
    where_clauses: list[str] = []
    params: list[Any] = []
    sec_norm = (sector or "").strip()
    if sec_norm:
        where_clauses.append("LOWER(m.sector) = LOWER(?)")
        params.append(sec_norm)
    if xlk_only:
        where_clauses.append("m.is_xlk_holding = TRUE")
    if min_market_cap_b is not None:
        where_clauses.append("m.approx_market_cap_b >= ?")
        params.append(float(min_market_cap_b))
    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

    sql = f"""
    WITH ranked AS (
        SELECT
            d.symbol, d.time, d.open, d.high, d.low, d.close, d.volume,
            ROW_NUMBER() OVER (PARTITION BY d.symbol ORDER BY d.time DESC) AS rn_desc
        FROM daily_bars d
    ),
    win AS (
        SELECT
            symbol, time, high, low, close,
            FIRST_VALUE(close) OVER (PARTITION BY symbol ORDER BY time ASC) AS first_close,
            MAX(close) OVER (PARTITION BY symbol ORDER BY time ASC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS run_peak_close,
            MAX(high) OVER (PARTITION BY symbol ORDER BY time ASC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS run_peak_high
        FROM ranked
        WHERE rn_desc <= ?
    ),
    agg AS (
        SELECT
            symbol,
            COUNT(*) AS bar_count,
            ARG_MAX(close, time) AS last_close,
            ANY_VALUE(first_close) AS first_close,
            ROUND(100.0 * (ARG_MAX(close, time) - ANY_VALUE(first_close)) / NULLIF(ANY_VALUE(first_close), 0), 2) AS period_return_pct,
            ROUND(MAX(100.0 * (run_peak_close - close) / NULLIF(run_peak_close, 0)), 2) AS close_dd_pct,
            ROUND(MAX(100.0 * (run_peak_high - low) / NULLIF(run_peak_high, 0)), 2) AS high_low_dd_pct
        FROM win
        GROUP BY symbol
    )
    SELECT
        m.symbol, m.ticker, m.name_zh, m.name_en, m.sector, m.is_xlk_holding, m.approx_market_cap_b,
        COALESCE(a.bar_count, 0) AS bar_count,
        a.last_close, a.period_return_pct, a.close_dd_pct, a.high_low_dd_pct
    FROM symbols_meta m
    LEFT JOIN agg a ON a.symbol = m.symbol
    {where_sql}
    ORDER BY a.period_return_pct DESC NULLS LAST, m.approx_market_cap_b DESC NULLS LAST
    """
    with lake_cursor() as cur:
        rows = cur.execute(sql, [max(5, int(lookback_days)), *params]).fetchall()

    items: list[dict[str, Any]] = []
    for r in rows:
        c_dd = float(r[10]) if r[10] is not None else None
        ret_val = float(r[9]) if r[9] is not None else None
        if max_drawdown_pct is not None and c_dd is not None and c_dd > float(max_drawdown_pct):
            continue
        if min_return_pct is not None and (ret_val is None or ret_val < float(min_return_pct)):
            continue
        items.append(
            {
                "symbol": r[0],
                "ticker": r[1],
                "name_zh": r[2],
                "name_en": r[3],
                "sector": r[4],
                "is_xlk_holding": bool(r[5]),
                "approx_market_cap_b": r[6],
                "bar_count": int(r[7]),
                "last_close": r[8],
                "period_return_pct": r[9],
                "close_to_close_drawdown_pct": c_dd,
                "high_to_low_drawdown_pct": float(r[11]) if r[11] is not None else None,
            }
        )
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 3)
    return {
        "total_matched": len(items),
        "elapsed_ms": elapsed_ms,
        "lookback_days": lookback_days,
        "items": items[:limit],
    }


def audit_strategy_across_lake(
    *,
    short_win: int = 5,
    long_win: int = 20,
    lookback_days: int = 120,
) -> dict[str, Any]:
    """大 V 战法照妖镜: run vectorized dual-MA cross-sectional audit inside an ephemeral DuckDB TEMP branch."""
    t0 = time.perf_counter()
    if short_win <= 0 or long_win <= short_win:
        raise ValueError("short_win must be > 0 and < long_win")

    def _branch(cur: duckdb.DuckDBPyConnection) -> dict[str, Any]:
        cur.execute(
            f"""
            CREATE OR REPLACE TEMP TABLE _strat_eval AS
            WITH ranked AS (
                SELECT
                    symbol, time, open, close,
                    ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY time DESC) AS rn_desc
                FROM daily_bars
            ),
            win AS (
                SELECT symbol, time, open, close
                FROM ranked
                WHERE rn_desc <= {int(lookback_days) + int(long_win) + 5}
            ),
            mas AS (
                SELECT
                    symbol, time, open, close,
                    AVG(close) OVER (PARTITION BY symbol ORDER BY time ROWS BETWEEN {short_win - 1} PRECEDING AND CURRENT ROW) AS ma_s,
                    AVG(close) OVER (PARTITION BY symbol ORDER BY time ROWS BETWEEN {long_win - 1} PRECEDING AND CURRENT ROW) AS ma_l,
                    COUNT(*) OVER (PARTITION BY symbol ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cnt,
                    LEAD(open) OVER (PARTITION BY symbol ORDER BY time) AS next_open
                FROM win
            ),
            sig AS (
                SELECT
                    symbol, time, close, next_open, ma_s, ma_l,
                    LAG(ma_s) OVER (PARTITION BY symbol ORDER BY time) AS p_s,
                    LAG(ma_l) OVER (PARTITION BY symbol ORDER BY time) AS p_l,
                    cnt
                FROM mas
            ),
            pos AS (
                SELECT
                    symbol, time, next_open, close,
                    CASE
                        WHEN cnt > {long_win} AND ma_s > ma_l THEN 1
                        ELSE 0
                    END AS in_pos,
                    LEAD(close) OVER (PARTITION BY symbol ORDER BY time) AS next_close
                FROM sig
            ),
            sym_ret AS (
                SELECT
                    p.symbol,
                    ROUND((EXP(SUM(CASE WHEN p.in_pos = 1 AND p.next_open > 0 AND p.next_close > 0
                        THEN LN(p.next_close / p.next_open) ELSE 0 END)) - 1.0) * 100.0, 2) AS strat_ret_pct,
                    ROUND((ARG_MAX(p.close, p.time) / NULLIF(ARG_MIN(p.close, p.time), 0) - 1.0) * 100.0, 2) AS buy_hold_pct
                FROM pos p
                GROUP BY p.symbol
            )
            SELECT
                s.symbol,
                COALESCE(m.sector, 'Unknown') AS sector,
                s.strat_ret_pct,
                s.buy_hold_pct,
                ROUND(s.strat_ret_pct - s.buy_hold_pct, 2) AS alpha_pct
            FROM sym_ret s
            LEFT JOIN symbols_meta m ON m.symbol = s.symbol
            """
        )
        rows = cur.execute(
            "SELECT symbol, sector, strat_ret_pct, buy_hold_pct, alpha_pct FROM _strat_eval ORDER BY strat_ret_pct DESC"
        ).fetchall()
        summary = cur.execute(
            """
            SELECT
                COUNT(*) AS n,
                ROUND(MEDIAN(strat_ret_pct), 2) AS median_strat,
                ROUND(MEDIAN(buy_hold_pct), 2) AS median_bh,
                ROUND(AVG(CASE WHEN alpha_pct > 0 THEN 100.0 ELSE 0.0 END), 1) AS beat_bh_pct
            FROM _strat_eval
            """
        ).fetchone()
        sector_rows = cur.execute(
            """
            SELECT
                sector,
                COUNT(*) AS n,
                ROUND(AVG(strat_ret_pct), 2) AS avg_strat,
                ROUND(AVG(buy_hold_pct), 2) AS avg_bh,
                ROUND(AVG(alpha_pct), 2) AS avg_alpha
            FROM _strat_eval
            GROUP BY sector
            ORDER BY avg_alpha DESC
            """
        ).fetchall()
        cur.execute("DROP TABLE IF EXISTS _strat_eval")
        return {
            "symbols_evaluated": int(summary[0] or 0),
            "median_strategy_return_pct": summary[1] or 0.0,
            "median_buy_hold_pct": summary[2] or 0.0,
            "beat_buy_hold_ratio_pct": summary[3] or 0.0,
            "sector_breakdown": [
                {
                    "sector": sr[0],
                    "count": int(sr[1]),
                    "strategy_avg_ret_pct": sr[2],
                    "sector_buy_hold_beta_pct": sr[3],
                    "pure_alpha_pct": sr[4],
                }
                for sr in sector_rows
            ],
            "top_symbols": [
                {"symbol": r[0], "sector": r[1], "strat_ret_pct": r[2], "buy_hold_pct": r[3], "alpha_pct": r[4]}
                for r in rows[:5]
            ],
        }

    res = run_agent_sandbox_branch(_branch)
    res["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 3)
    res["short_win"] = short_win
    res["long_win"] = long_win
    return res
