"""Stage 03 · 时间胶囊快照持久化底座 (SQLite WAL 连接池 + 0 N+1 查询 + 多租户隔离)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any
import uuid

from app.auth_context import get_current_user_id
from storage.db_pool import db_write, get_connection


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def init_snapshot_tables(db_path: str | Path) -> None:
    """确保本地 SQLite 时间胶囊快照表存在."""
    get_connection(db_path)


def _row_to_snapshot(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "snapshot_id": row[0],
        "sheet_id": row[1],
        "thread_id": row[2],
        "symbol": row[3],
        "timeframe": row[4],
        "as_of_bar_time": row[5],
        "ai_drawings": json.loads(row[6] or "[]"),
        "user_fork_drawings": json.loads(row[7] or "[]"),
        "divergence": json.loads(row[8] or "{}"),
        "stop_plan_3d": json.loads(row[9] or "{}"),
        "trade_action_status": row[10],
        "created_at": row[11],
        "updated_at": row[12],
    }


def save_canvas_snapshot(
    db_path: str | Path,
    symbol: str,
    timeframe: str,
    as_of_bar_time: str,
    ai_drawings: list[dict[str, Any]],
    user_fork_drawings: list[dict[str, Any]] | None = None,
    divergence: dict[str, Any] | None = None,
    sheet_id: str = "",
    thread_id: str = "",
    snapshot_id: str | None = None,
    stop_plan_3d: dict[str, Any] | None = None,
    trade_action_status: str = "PENDING_REVIEW",
) -> dict[str, Any]:
    """新建或更新一份画布研究时间胶囊快照 (CanvasSnapshot)."""
    uid = get_current_user_id()
    sid = snapshot_id or f"snap_{uuid.uuid4().hex[:10]}"
    now = _now_iso()
    ai_raw = json.dumps(ai_drawings or [], ensure_ascii=False)
    user_raw = json.dumps(user_fork_drawings or [], ensure_ascii=False)
    div_raw = json.dumps(divergence or {}, ensure_ascii=False)
    stop_raw = json.dumps(stop_plan_3d or {}, ensure_ascii=False)

    with db_write(db_path) as conn:
        existing = conn.execute(
            "SELECT created_at FROM canvas_snapshots WHERE snapshot_id = ? AND user_id = ?",
            (sid, uid),
        ).fetchone()
        created_at = existing[0] if existing else now
        conn.execute(
            """
            INSERT OR REPLACE INTO canvas_snapshots (
                snapshot_id, user_id, sheet_id, thread_id, symbol, timeframe, as_of_bar_time,
                ai_drawings_json, user_drawings_json, divergence_json,
                stop_plan_json, trade_action_status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sid,
                uid,
                sheet_id,
                thread_id,
                symbol,
                timeframe,
                as_of_bar_time,
                ai_raw,
                user_raw,
                div_raw,
                stop_raw,
                trade_action_status,
                created_at,
                now,
            ),
        )
        conn.commit()

    return {
        "snapshot_id": sid,
        "sheet_id": sheet_id,
        "thread_id": thread_id,
        "symbol": symbol,
        "timeframe": timeframe,
        "as_of_bar_time": as_of_bar_time,
        "ai_drawings": ai_drawings or [],
        "user_fork_drawings": user_fork_drawings or [],
        "divergence": divergence or {},
        "stop_plan_3d": stop_plan_3d or {},
        "trade_action_status": trade_action_status,
        "created_at": created_at,
        "updated_at": now,
    }


def get_canvas_snapshot(db_path: str | Path, snapshot_id: str) -> dict[str, Any] | None:
    """按 snapshot_id 读取当前用户的单份时间胶囊快照详情."""
    if not snapshot_id:
        return None
    uid = get_current_user_id()
    conn = get_connection(db_path)
    row = conn.execute(
        """
        SELECT snapshot_id, sheet_id, thread_id, symbol, timeframe, as_of_bar_time,
               ai_drawings_json, user_drawings_json, divergence_json,
               stop_plan_json, trade_action_status, created_at, updated_at
        FROM canvas_snapshots
        WHERE snapshot_id = ? AND user_id = ?
        """,
        (snapshot_id, uid),
    ).fetchone()
    return _row_to_snapshot(row) if row else None


def list_canvas_snapshots(
    db_path: str | Path,
    symbol: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """单次查询返回倒序时间胶囊快照列表（彻底消灭 41 次 N+1 连接开关）."""
    uid = get_current_user_id()
    conn = get_connection(db_path)
    if symbol:
        rows = conn.execute(
            """
            SELECT snapshot_id, sheet_id, thread_id, symbol, timeframe, as_of_bar_time,
                   ai_drawings_json, user_drawings_json, divergence_json,
                   stop_plan_json, trade_action_status, created_at, updated_at
            FROM canvas_snapshots
            WHERE user_id = ? AND symbol = ?
            ORDER BY updated_at DESC LIMIT ?
            """,
            (uid, symbol, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT snapshot_id, sheet_id, thread_id, symbol, timeframe, as_of_bar_time,
                   ai_drawings_json, user_drawings_json, divergence_json,
                   stop_plan_json, trade_action_status, created_at, updated_at
            FROM canvas_snapshots
            WHERE user_id = ?
            ORDER BY updated_at DESC LIMIT ?
            """,
            (uid, limit),
        ).fetchall()
    return [_row_to_snapshot(r) for r in rows]


def get_latest_snapshot_for_thread(db_path: str | Path, thread_id: str) -> dict[str, Any] | None:
    """读取指定会话最近保存的一份时间胶囊快照."""
    if not thread_id:
        return None
    uid = get_current_user_id()
    conn = get_connection(db_path)
    row = conn.execute(
        """
        SELECT snapshot_id, sheet_id, thread_id, symbol, timeframe, as_of_bar_time,
               ai_drawings_json, user_drawings_json, divergence_json,
               stop_plan_json, trade_action_status, created_at, updated_at
        FROM canvas_snapshots
        WHERE thread_id = ? AND user_id = ?
        ORDER BY updated_at DESC LIMIT 1
        """,
        (thread_id, uid),
    ).fetchone()
    return _row_to_snapshot(row) if row else None


def delete_snapshots_for_thread(db_path: str | Path, thread_id: str) -> int:
    if not thread_id:
        return 0
    uid = get_current_user_id()
    with db_write(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM canvas_snapshots WHERE thread_id = ? AND user_id = ?",
            (thread_id, uid),
        )
        conn.commit()
        return int(cur.rowcount)


def delete_snapshots_for_sheet(db_path: str | Path, sheet_id: str) -> int:
    if not sheet_id:
        return 0
    uid = get_current_user_id()
    with db_write(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM canvas_snapshots WHERE sheet_id = ? AND user_id = ?",
            (sheet_id, uid),
        )
        conn.commit()
        return int(cur.rowcount)
