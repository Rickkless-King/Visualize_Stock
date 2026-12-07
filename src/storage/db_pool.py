"""SQLite WAL connection pool, per-DB write serialization, and idempotent multi-tenant schema migration."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import threading
import time

_TLS = threading.local()
_GLOBAL_LOCK = threading.Lock()
_WRITE_LOCKS: dict[str, threading.RLock] = {}
_INITIALIZED: dict[str, tuple[int, int]] = {}
_ALL_CONNS: dict[str, list[sqlite3.Connection]] = {}


def _norm_key(db_path: str | Path) -> tuple[str, Path]:
    path = Path(db_path)
    try:
        resolved = str(path.resolve())
    except OSError:
        resolved = str(path)
    return resolved, path


def write_lock_for(db_path: str | Path) -> threading.RLock:
    key, _ = _norm_key(db_path)
    with _GLOBAL_LOCK:
        lk = _WRITE_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _WRITE_LOCKS[key] = lk
        return lk


def _apply_pragmas(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-16000")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")


def _file_sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return (int(getattr(st, "st_ino", 0)), int(getattr(st, "st_ctime_ns", 0)))
    except OSError:
        return None


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl_suffix: str) -> None:
    cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl_suffix}")


def ensure_oltp_schema(conn: sqlite3.Connection, key: str, path: Path) -> None:
    sig = _file_sig(path)
    with _GLOBAL_LOCK:
        prev = _INITIALIZED.get(key)
        if sig is not None and prev == sig:
            return

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id       TEXT PRIMARY KEY,
            email         TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            display_name  TEXT NOT NULL,
            created_at    TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS daily_bars (
            symbol TEXT NOT NULL,
            time   TEXT NOT NULL,
            open   REAL NOT NULL,
            high   REAL NOT NULL,
            low    REAL NOT NULL,
            close  REAL NOT NULL,
            volume INTEGER NOT NULL,
            PRIMARY KEY (symbol, time)
        );

        CREATE TABLE IF NOT EXISTS intraday_ticks (
            symbol     TEXT    NOT NULL,
            minute     INTEGER NOT NULL,
            price      REAL    NOT NULL,
            updated_at INTEGER NOT NULL,
            PRIMARY KEY (symbol, minute)
        );
        CREATE INDEX IF NOT EXISTS idx_intraday_ticks_minute ON intraday_ticks (minute);

        CREATE TABLE IF NOT EXISTS workspace_sheets (
            sheet_id         TEXT PRIMARY KEY,
            user_id          TEXT NOT NULL DEFAULT 'local',
            name             TEXT NOT NULL,
            symbol           TEXT NOT NULL,
            timeframe        TEXT NOT NULL,
            state_json       TEXT NOT NULL,
            active_thread_id TEXT NOT NULL,
            sort_order       INTEGER NOT NULL,
            updated_at       TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS chat_threads (
            thread_id   TEXT PRIMARY KEY,
            user_id     TEXT NOT NULL DEFAULT 'local',
            sheet_id    TEXT NOT NULL,
            symbol      TEXT NOT NULL,
            timeframe   TEXT NOT NULL,
            title       TEXT NOT NULL,
            anchor_json TEXT NOT NULL,
            updated_at  TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS chat_messages (
            msg_id      INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     TEXT NOT NULL DEFAULT 'local',
            thread_id   TEXT NOT NULL,
            role        TEXT NOT NULL,
            content     TEXT NOT NULL,
            anchor_json TEXT NOT NULL,
            created_at  TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS canvas_snapshots (
            snapshot_id         TEXT PRIMARY KEY,
            user_id             TEXT NOT NULL DEFAULT 'local',
            sheet_id            TEXT NOT NULL,
            thread_id           TEXT NOT NULL,
            symbol              TEXT NOT NULL,
            timeframe           TEXT NOT NULL,
            as_of_bar_time      TEXT NOT NULL,
            ai_drawings_json    TEXT NOT NULL,
            user_drawings_json  TEXT NOT NULL,
            divergence_json     TEXT NOT NULL,
            stop_plan_json      TEXT NOT NULL,
            trade_action_status TEXT NOT NULL,
            created_at          TEXT NOT NULL,
            updated_at          TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS llm_vault (
            slot_id  TEXT PRIMARY KEY,
            user_id  TEXT NOT NULL DEFAULT 'local',
            provider TEXT NOT NULL,
            base_url TEXT NOT NULL,
            model    TEXT NOT NULL,
            api_key  TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS symbol_catalysts (
            symbol      TEXT PRIMARY KEY,
            anchor_date TEXT NOT NULL,
            events_json TEXT NOT NULL,
            source_mode TEXT NOT NULL,
            model_used  TEXT NOT NULL,
            updated_at  REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS paper_accounts (
            user_id        TEXT PRIMARY KEY,
            cash           REAL NOT NULL,
            positions_json TEXT NOT NULL,
            orders_json    TEXT NOT NULL DEFAULT '[]',
            updated_at     TEXT NOT NULL
        );
        """
    )

    for tbl in ("workspace_sheets", "chat_threads", "chat_messages", "canvas_snapshots", "llm_vault"):
        _ensure_column(conn, tbl, "user_id", "TEXT NOT NULL DEFAULT 'local'")
    _ensure_column(conn, "paper_accounts", "orders_json", "TEXT NOT NULL DEFAULT '[]'")

    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_sheets_user_order ON workspace_sheets (user_id, sort_order, updated_at);
        CREATE INDEX IF NOT EXISTS idx_threads_user_sym ON chat_threads (user_id, symbol, updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_threads_sheet ON chat_threads (sheet_id, updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_messages_thread ON chat_messages (thread_id, msg_id);
        CREATE INDEX IF NOT EXISTS idx_snapshots_user_sym ON canvas_snapshots (user_id, symbol, updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_snapshots_thread ON canvas_snapshots (thread_id, updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_vault_user ON llm_vault (user_id, slot_id);
        """
    )
    conn.commit()
    new_sig = _file_sig(path)
    if new_sig is not None:
        with _GLOBAL_LOCK:
            _INITIALIZED[key] = new_sig


def _open_new_conn(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10.0, check_same_thread=False)
    _apply_pragmas(conn)
    return conn


def get_connection(db_path: str | Path) -> sqlite3.Connection:
    """Return a thread-local pooled SQLite WAL connection with schema ensured."""
    key, path = _norm_key(db_path)
    pool: dict[str, tuple[sqlite3.Connection, tuple[int, int] | None]] | None = getattr(_TLS, "conns", None)
    if pool is None:
        pool = {}
        _TLS.conns = pool

    cur_sig = _file_sig(path)
    entry = pool.get(key)
    if entry is not None:
        conn, cached_sig = entry
        if cur_sig is not None and cached_sig == cur_sig:
            try:
                ensure_oltp_schema(conn, key, path)
                return conn
            except sqlite3.Error:
                try:
                    conn.close()
                except Exception:
                    pass
                pool.pop(key, None)
        else:
            try:
                conn.close()
            except Exception:
                pass
            pool.pop(key, None)
            with _GLOBAL_LOCK:
                _INITIALIZED.pop(key, None)

    conn = _open_new_conn(path)
    ensure_oltp_schema(conn, key, path)
    pool[key] = (conn, _file_sig(path))
    with _GLOBAL_LOCK:
        _ALL_CONNS.setdefault(key, []).append(conn)
    return conn


@contextmanager
def db_write(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    """Serialize write transactions per db_path on top of SQLite WAL."""
    lk = write_lock_for(db_path)
    with lk:
        conn = get_connection(db_path)
        yield conn


def close_db_connections(db_path: str | Path) -> None:
    """Checkpoint WAL and close all pooled handles for db_path (safe before reading raw DB bytes or deleting tmp)."""
    key, _ = _norm_key(db_path)
    pool: dict[str, tuple[sqlite3.Connection, tuple[int, int] | None]] | None = getattr(_TLS, "conns", None)
    if pool and key in pool:
        conn, _ = pool.pop(key)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass

    with _GLOBAL_LOCK:
        conns = _ALL_CONNS.pop(key, [])
        _INITIALIZED.pop(key, None)
    for conn in conns:
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def resolve_default_db_path() -> Path:
    db_dir = os.environ.get("DB_DIR")
    if db_dir:
        return Path(db_dir) / "market_bars.sqlite3"
    return Path(__file__).resolve().parents[2] / "data" / "market_bars.sqlite3"
