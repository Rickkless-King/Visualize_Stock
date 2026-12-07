"""Stage 03 · 时间胶囊快照持久化底座 (CanvasSnapshot · 为周末遮罩盲测时光机存证).

设计铁律（对齐 docs/ARCHITECTURE.md 第 5b 节与 docs/PRODUCT_VISION.md）：
1. 每次 AI 发起价格行为『边说边画』复盘时，自动以当前末根 K 线为 as_of_bar_time 生成一份时间胶囊快照存入本地 SQLite；
2. 当用户在画布上拖拽趋势线锚点分叉出灰色虚线 (user_fork_drawings) 并算出破位分歧日时，实时同步更新进该快照；
3. Stage 08 周末复盘时可直接读取该快照，默认遮蔽 as_of_bar_time 之后的未来 K 线，逐根揭晓检验当初 AI 陡线与自己灰虚线的真实命运！
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any
import uuid


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def init_snapshot_tables(db_path: str | Path) -> None:
    """初始化本地 SQLite 时间胶囊快照表 canvas_snapshots."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS canvas_snapshots (
                snapshot_id        TEXT PRIMARY KEY,
                sheet_id           TEXT NOT NULL,
                thread_id          TEXT NOT NULL,
                symbol             TEXT NOT NULL,
                timeframe          TEXT NOT NULL,
                as_of_bar_time     TEXT NOT NULL,
                ai_drawings_json   TEXT NOT NULL,
                user_drawings_json TEXT NOT NULL,
                divergence_json    TEXT NOT NULL,
                stop_plan_json     TEXT NOT NULL,
                trade_action_status TEXT NOT NULL,
                created_at         TEXT NOT NULL,
                updated_at         TEXT NOT NULL
            )
            """
        )
        conn.commit()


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
    init_snapshot_tables(db_path)
    sid = snapshot_id or f"snap_{uuid.uuid4().hex[:10]}"
    now = _now_iso()
    ai_raw = json.dumps(ai_drawings or [], ensure_ascii=False)
    user_raw = json.dumps(user_fork_drawings or [], ensure_ascii=False)
    div_raw = json.dumps(divergence or {}, ensure_ascii=False)
    stop_raw = json.dumps(stop_plan_3d or {}, ensure_ascii=False)

    with closing(sqlite3.connect(db_path)) as conn:
        existing = conn.execute(
            "SELECT created_at FROM canvas_snapshots WHERE snapshot_id = ?",
            (sid,),
        ).fetchone()
        created_at = existing[0] if existing else now
        conn.execute(
            """
            INSERT OR REPLACE INTO canvas_snapshots (
                snapshot_id, sheet_id, thread_id, symbol, timeframe, as_of_bar_time,
                ai_drawings_json, user_drawings_json, divergence_json,
                stop_plan_json, trade_action_status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sid,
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

    return get_canvas_snapshot(db_path, sid)  # type: ignore[return-value]


def get_canvas_snapshot(db_path: str | Path, snapshot_id: str) -> dict[str, Any] | None:
    """按 snapshot_id 读取单份时间胶囊快照详情."""
    if not snapshot_id:
        return None
    init_snapshot_tables(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        row = conn.execute(
            """
            SELECT snapshot_id, sheet_id, thread_id, symbol, timeframe, as_of_bar_time,
                   ai_drawings_json, user_drawings_json, divergence_json,
                   stop_plan_json, trade_action_status, created_at, updated_at
            FROM canvas_snapshots
            WHERE snapshot_id = ?
            """,
            (snapshot_id,),
        ).fetchone()
    if not row:
        return None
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


def list_canvas_snapshots(
    db_path: str | Path,
    symbol: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """按更新时间倒序查询时间胶囊快照列表（供画布恢复与周末盲测回放调用）."""
    init_snapshot_tables(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        if symbol:
            rows = conn.execute(
                """
                SELECT snapshot_id FROM canvas_snapshots
                WHERE symbol = ?
                ORDER BY updated_at DESC LIMIT ?
                """,
                (symbol, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT snapshot_id FROM canvas_snapshots ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()

    out: list[dict[str, Any]] = []
    for (sid,) in rows:
        item = get_canvas_snapshot(db_path, sid)
        if item:
            out.append(item)
    return out


def get_latest_snapshot_for_thread(db_path: str | Path, thread_id: str) -> dict[str, Any] | None:
    """读取指定会话最近保存的一份时间胶囊快照."""
    if not thread_id:
        return None
    init_snapshot_tables(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        row = conn.execute(
            "SELECT snapshot_id FROM canvas_snapshots WHERE thread_id = ? ORDER BY updated_at DESC LIMIT 1",
            (thread_id,),
        ).fetchone()
    return get_canvas_snapshot(db_path, row[0]) if row else None


def delete_snapshots_for_thread(db_path: str | Path, thread_id: str) -> int:
    """级联清理指定会话下的全部画布快照."""
    if not thread_id:
        return 0
    init_snapshot_tables(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        cur = conn.execute("DELETE FROM canvas_snapshots WHERE thread_id = ?", (thread_id,))
        conn.commit()
        return int(cur.rowcount)


def delete_snapshots_for_sheet(db_path: str | Path, sheet_id: str) -> int:
    """级联清理指定工作表下的全部画布快照."""
    if not sheet_id:
        return 0
    init_snapshot_tables(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        cur = conn.execute("DELETE FROM canvas_snapshots WHERE sheet_id = ?", (sheet_id,))
        conn.commit()
        return int(cur.rowcount)
