"""Stage 02 · 多租户工作表持久化与工作表级 Agent 会话物理隔离底座 (SQLite WAL 连接池版).

设计要点：
1. 全面支持 `user_id` 多租户隔离（桌面单机默认 `local`，云端访客 `guest:<uid>`，注册用户 `usr_<id>`），
   重登录即可无缝恢复全部工作表与多轮对话历史；
2. 消灭 N+1 查询：单条 LEFT JOIN 读取所有工作表及消息计数；
3. 唯一权威默认视图：`chartMode="daily"`, `timeframe="1D"`, `chartStyle="line_only"`, `maPeriods=[]`。
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from typing import Any
import uuid

from app.auth_context import get_current_user_id
from providers.us_equity import normalize_symbol
from storage.db_pool import db_write, get_connection


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


DEFAULT_SHEET_VIEW_STATE: dict[str, Any] = {
    "uiVersion": 4,
    "chartMode": "daily",
    "customVisibleCats": None,
    "showVolBand": False,
    "viewStart": None,
    "viewEnd": None,
    "layoutMode": "1x1",
    "panes": [],
    "activePaneIdx": 0,
    "compareSymbols": [],
    "chartStyle": "line_only",
    "chartStyleExplicit": False,
    "maPeriods": [],
    "riskPlan": None,
    "theme": "dark",
}


def _normalize_sheet_state(raw_state: dict[str, Any] | None) -> dict[str, Any]:
    """统一工作表视图默认值：1D 连续折线 + 均线默认全关."""
    merged = dict(DEFAULT_SHEET_VIEW_STATE)
    if isinstance(raw_state, dict):
        merged.update(raw_state)
    if int(merged.get("uiVersion") or 0) < 4:
        merged["uiVersion"] = 4
        merged["chartMode"] = "daily"
        if not merged.get("chartStyleExplicit"):
            merged["chartStyle"] = "line_only"
        if merged.get("maPeriods") == [10, 20]:
            merged["maPeriods"] = []
    if not isinstance(merged.get("maPeriods"), list):
        merged["maPeriods"] = []
    return merged


def init_workspace_tables(db_path: str | Path) -> None:
    """确保本地 SQLite 具备多工作表、会话与用户隔离索引."""
    get_connection(db_path)


def _create_thread_row(
    conn: sqlite3.Connection,
    sheet_id: str,
    symbol: str,
    timeframe: str = "1D",
    title: str = "",
    anchor: dict[str, Any] | None = None,
    user_id: str = "local",
) -> str:
    thread_id = f"thr_{uuid.uuid4().hex[:10]}"
    norm_sym, ticker = normalize_symbol(symbol)
    label = ticker or "空白页"
    clean_title = title.strip() if title else f"{label} 新研究会话 ({timeframe})"
    now = _now_iso()
    conn.execute(
        """
        INSERT INTO chat_threads (thread_id, user_id, sheet_id, symbol, timeframe, title, anchor_json, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (thread_id, user_id, sheet_id, norm_sym, timeframe, clean_title, json.dumps(anchor or {}, ensure_ascii=False), now),
    )
    return thread_id


def _list_sheets_on_conn(conn: sqlite3.Connection, user_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT s.sheet_id, s.name, s.symbol, s.timeframe, s.state_json, s.active_thread_id,
               s.sort_order, s.updated_at, COALESCE(mc.cnt, 0) AS msg_cnt
        FROM workspace_sheets s
        LEFT JOIN (
            SELECT thread_id, COUNT(*) AS cnt
            FROM chat_messages
            GROUP BY thread_id
        ) mc ON mc.thread_id = s.active_thread_id
        WHERE s.user_id = ?
        ORDER BY s.sort_order ASC, s.updated_at ASC
        """,
        (user_id,),
    ).fetchall()
    return [
        {
            "sheet_id": r[0],
            "name": r[1],
            "symbol": r[2],
            "timeframe": r[3],
            "state": _normalize_sheet_state(json.loads(r[4] or "{}")),
            "active_thread_id": r[5],
            "sort_order": int(r[6]),
            "updated_at": r[7],
            "active_message_count": int(r[8]),
        }
        for r in rows
    ]


def _ensure_default_sheets_on_conn(conn: sqlite3.Connection, user_id: str) -> None:
    count = conn.execute(
        "SELECT COUNT(*) FROM workspace_sheets WHERE user_id = ?",
        (user_id,),
    ).fetchone()[0]
    if count > 0:
        return
    now = _now_iso()
    suffix = "" if user_id == "local" else f"_{uuid.uuid4().hex[:6]}"
    starters = [
        (f"sheet_nvda{suffix}", "NVDA分析", "US:NVDA", "1D", 1),
        (f"sheet_aapl{suffix}", "AAPL分析", "US:AAPL", "1D", 2),
    ]
    state_raw = json.dumps(DEFAULT_SHEET_VIEW_STATE)
    for sid, name, sym, tf, order in starters:
        tid = _create_thread_row(conn, sid, sym, tf, title=f"{name} · 初始会话", user_id=user_id)
        conn.execute(
            """
            INSERT INTO workspace_sheets
            (sheet_id, user_id, name, symbol, timeframe, state_json, active_thread_id, sort_order, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (sid, user_id, name, sym, tf, state_raw, tid, order, now),
        )
    conn.commit()


def ensure_default_sheets(db_path: str | Path) -> list[dict[str, Any]]:
    """首次打开工作台时为当前用户自动预置『NVDA分析』与『AAPL分析』两张隔离工作表."""
    uid = get_current_user_id()
    conn = get_connection(db_path)
    sheets = _list_sheets_on_conn(conn, uid)
    if sheets:
        return sheets
    with db_write(db_path) as wconn:
        _ensure_default_sheets_on_conn(wconn, uid)
        return _list_sheets_on_conn(wconn, uid)


def list_sheets(db_path: str | Path) -> list[dict[str, Any]]:
    """单条 LEFT JOIN 读取当前用户的全部工作表标签页及其消息计数（0 N+1 查询）."""
    uid = get_current_user_id()
    conn = get_connection(db_path)
    return _list_sheets_on_conn(conn, uid)


def save_sheet(
    db_path: str | Path,
    sheet_id: str | None = None,
    name: str | None = None,
    symbol: str = "US:NVDA",
    timeframe: str = "1D",
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """新建或更新工作表；同页切换标的时自动归档旧股会话并分配新股隔离会话."""
    uid = get_current_user_id()
    norm_sym, ticker = normalize_symbol(symbol)
    now = _now_iso()
    context_switched = False

    with db_write(db_path) as conn:
        _ensure_default_sheets_on_conn(conn, uid)
        existing = (
            conn.execute(
                """
                SELECT sheet_id, name, symbol, timeframe, state_json, active_thread_id, sort_order
                FROM workspace_sheets
                WHERE sheet_id = ? AND user_id = ?
                """,
                (sheet_id, uid),
            ).fetchone()
            if sheet_id
            else None
        )

        if existing is None:
            new_id = sheet_id or f"sheet_{uuid.uuid4().hex[:8]}"
            max_order = conn.execute(
                "SELECT COALESCE(MAX(sort_order), 0) FROM workspace_sheets WHERE user_id = ?",
                (uid,),
            ).fetchone()[0]
            clean_name = (name or "").strip() or (f"{ticker}分析" if ticker else "新标签页")
            merged_state = dict(DEFAULT_SHEET_VIEW_STATE)
            if state:
                merged_state.update(state)
            tid = _create_thread_row(conn, new_id, norm_sym, timeframe, title=f"{clean_name} · 会话", user_id=uid)
            conn.execute(
                """
                INSERT INTO workspace_sheets
                (sheet_id, user_id, name, symbol, timeframe, state_json, active_thread_id, sort_order, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (new_id, uid, clean_name, norm_sym, timeframe, json.dumps(merged_state), tid, int(max_order) + 1, now),
            )
            target_id = new_id
        else:
            old_sym = existing[2]
            existing_name = existing[1]
            if name and name.strip():
                clean_name = name.strip()
            elif not old_sym and ticker and existing_name in ("新标签页", "新建标签页"):
                clean_name = f"{ticker}分析"
            else:
                clean_name = existing_name
            cur_state = json.loads(existing[4] or "{}")
            if state:
                cur_state.update(state)
            active_tid = existing[5]

            if old_sym != norm_sym:
                context_switched = bool(old_sym and norm_sym)
                if norm_sym:
                    prev_same_sym = conn.execute(
                        """
                        SELECT thread_id FROM chat_threads
                        WHERE sheet_id = ? AND user_id = ? AND symbol = ?
                        ORDER BY updated_at DESC LIMIT 1
                        """,
                        (existing[0], uid, norm_sym),
                    ).fetchone()
                    if prev_same_sym:
                        active_tid = prev_same_sym[0]
                    else:
                        active_tid = _create_thread_row(
                            conn,
                            existing[0],
                            norm_sym,
                            timeframe,
                            title=f"{ticker} 新会话 ({timeframe})",
                            user_id=uid,
                        )
                else:
                    active_tid = _create_thread_row(conn, existing[0], "", timeframe, title="空白页会话", user_id=uid)

            conn.execute(
                """
                UPDATE workspace_sheets
                SET name = ?, symbol = ?, timeframe = ?, state_json = ?, active_thread_id = ?, updated_at = ?
                WHERE sheet_id = ? AND user_id = ?
                """,
                (clean_name, norm_sym, timeframe, json.dumps(cur_state), active_tid, now, existing[0], uid),
            )
            target_id = existing[0]

        conn.commit()
        all_sheets = _list_sheets_on_conn(conn, uid)

    updated = next(s for s in all_sheets if s["sheet_id"] == target_id)
    updated["context_switched"] = context_switched
    return updated


def delete_sheet(db_path: str | Path, sheet_id: str) -> list[dict[str, Any]]:
    """删除指定工作表并级联清理其名下线程、消息与画布快照（至少保留 1 张防空屏）."""
    uid = get_current_user_id()
    with db_write(db_path) as conn:
        _ensure_default_sheets_on_conn(conn, uid)
        total = conn.execute(
            "SELECT COUNT(*) FROM workspace_sheets WHERE user_id = ?",
            (uid,),
        ).fetchone()[0]
        if total > 1:
            t_rows = conn.execute(
                "SELECT thread_id FROM chat_threads WHERE sheet_id = ? AND user_id = ?",
                (sheet_id, uid),
            ).fetchall()
            for (tid,) in t_rows:
                conn.execute("DELETE FROM chat_messages WHERE thread_id = ?", (tid,))
                conn.execute("DELETE FROM canvas_snapshots WHERE thread_id = ?", (tid,))
            conn.execute("DELETE FROM canvas_snapshots WHERE sheet_id = ? AND user_id = ?", (sheet_id, uid))
            conn.execute("DELETE FROM chat_threads WHERE sheet_id = ? AND user_id = ?", (sheet_id, uid))
            conn.execute("DELETE FROM workspace_sheets WHERE sheet_id = ? AND user_id = ?", (sheet_id, uid))
            conn.commit()
        return _list_sheets_on_conn(conn, uid)


def create_new_thread(
    db_path: str | Path,
    sheet_id: str,
    symbol: str,
    timeframe: str = "1D",
    title: str = "",
    anchor: dict[str, Any] | None = None,
    reuse_if_empty: bool = True,
) -> dict[str, Any]:
    """在指定工作表下点击『新对话』时创建全新隔离会话；若当前激活会话为空则原地重置以防垃圾堆积."""
    uid = get_current_user_id()
    norm_sym, ticker = normalize_symbol(symbol)
    label = ticker or "空白页"
    now = _now_iso()

    with db_write(db_path) as conn:
        _ensure_default_sheets_on_conn(conn, uid)
        if reuse_if_empty and sheet_id:
            row = conn.execute(
                """
                SELECT s.active_thread_id, t.symbol,
                       (SELECT COUNT(*) FROM chat_messages m WHERE m.thread_id = s.active_thread_id) AS msg_cnt
                FROM workspace_sheets s
                JOIN chat_threads t ON t.thread_id = s.active_thread_id
                WHERE s.sheet_id = ? AND s.user_id = ?
                """,
                (sheet_id, uid),
            ).fetchone()
            if row and row[1] == norm_sym and int(row[2] or 0) == 0:
                clean_title = title.strip() if title else f"{label} 新研究会话 ({timeframe})"
                conn.execute(
                    """
                    UPDATE chat_threads
                    SET timeframe = ?, title = ?, anchor_json = ?, updated_at = ?
                    WHERE thread_id = ? AND user_id = ?
                    """,
                    (timeframe, clean_title, json.dumps(anchor or {}, ensure_ascii=False), now, row[0], uid),
                )
                conn.commit()
                return get_thread_detail(db_path, row[0])  # type: ignore[return-value]

        tid = _create_thread_row(conn, sheet_id, norm_sym, timeframe, title=title, anchor=anchor, user_id=uid)
        conn.execute(
            "UPDATE workspace_sheets SET active_thread_id = ?, updated_at = ? WHERE sheet_id = ? AND user_id = ?",
            (tid, now, sheet_id, uid),
        )
        conn.commit()
    return get_thread_detail(db_path, tid)  # type: ignore[return-value]


def delete_thread(db_path: str | Path, thread_id: str) -> dict[str, Any] | None:
    """级联删除历史会话（消息+快照+线程）；若恰为某工作表当前激活会话则自动无缝绑定新干净会话."""
    if not thread_id:
        return None
    uid = get_current_user_id()
    now = _now_iso()
    rebound_sheets: list[dict[str, str]] = []

    with db_write(db_path) as conn:
        _ensure_default_sheets_on_conn(conn, uid)
        t_row = conn.execute(
            "SELECT thread_id, sheet_id, symbol, timeframe FROM chat_threads WHERE thread_id = ? AND user_id = ?",
            (thread_id, uid),
        ).fetchone()
        if not t_row:
            return None

        affected_sheets = conn.execute(
            "SELECT sheet_id, symbol, timeframe FROM workspace_sheets WHERE active_thread_id = ? AND user_id = ?",
            (thread_id, uid),
        ).fetchall()

        conn.execute("DELETE FROM chat_messages WHERE thread_id = ?", (thread_id,))
        conn.execute("DELETE FROM canvas_snapshots WHERE thread_id = ?", (thread_id,))
        conn.execute("DELETE FROM chat_threads WHERE thread_id = ? AND user_id = ?", (thread_id, uid))

        for s_id, s_sym, s_tf in affected_sheets:
            fallback = conn.execute(
                """
                SELECT thread_id FROM chat_threads
                WHERE sheet_id = ? AND user_id = ? AND symbol = ?
                ORDER BY updated_at DESC LIMIT 1
                """,
                (s_id, uid, s_sym),
            ).fetchone()
            new_tid = fallback[0] if fallback else _create_thread_row(conn, s_id, s_sym, s_tf, user_id=uid)
            conn.execute(
                "UPDATE workspace_sheets SET active_thread_id = ?, updated_at = ? WHERE sheet_id = ? AND user_id = ?",
                (new_tid, now, s_id, uid),
            )
            rebound_sheets.append({"sheet_id": s_id, "active_thread_id": new_tid})

        conn.commit()

    return {
        "deleted": True,
        "thread_id": thread_id,
        "rebound_sheets": rebound_sheets,
    }


def prune_threads(
    db_path: str | Path,
    sheet_id: str = "",
    symbol: str = "",
    mode: str = "empty_only",
) -> dict[str, Any]:
    """清理垃圾空会话（或非激活历史会话），防止历史抽屉膨胀与云端 800KB 超限."""
    uid = get_current_user_id()
    norm_sym, _ = normalize_symbol(symbol) if symbol else ("", "")
    deleted_ids: list[str] = []

    with db_write(db_path) as conn:
        _ensure_default_sheets_on_conn(conn, uid)
        active_rows = conn.execute(
            "SELECT active_thread_id FROM workspace_sheets WHERE user_id = ?",
            (uid,),
        ).fetchall()
        active_ids = {r[0] for r in active_rows}

        clauses: list[str] = ["t.user_id = ?"]
        params: list[Any] = [uid]
        if sheet_id:
            clauses.append("t.sheet_id = ?")
            params.append(sheet_id)
        if norm_sym:
            clauses.append("t.symbol = ?")
            params.append(norm_sym)
        where_sql = f"WHERE {' AND '.join(clauses)}"
        candidates = conn.execute(
            f"""
            SELECT t.thread_id, COUNT(m.msg_id) AS msg_cnt
            FROM chat_threads t
            LEFT JOIN chat_messages m ON m.thread_id = t.thread_id
            {where_sql}
            GROUP BY t.thread_id
            """,
            tuple(params),
        ).fetchall()

        for tid, msg_cnt in candidates:
            if tid in active_ids:
                continue
            if mode == "empty_only" and int(msg_cnt or 0) > 0:
                continue
            conn.execute("DELETE FROM chat_messages WHERE thread_id = ?", (tid,))
            conn.execute("DELETE FROM canvas_snapshots WHERE thread_id = ?", (tid,))
            conn.execute("DELETE FROM chat_threads WHERE thread_id = ?", (tid,))
            deleted_ids.append(tid)
        conn.commit()

    return {"deleted_count": len(deleted_ids), "deleted_thread_ids": deleted_ids}


def rename_thread(
    db_path: str | Path,
    thread_id: str,
    new_title: str,
) -> dict[str, Any] | None:
    """支持用户在『🕘 历史会话』中重命名任意历史对话标题并落盘保存."""
    uid = get_current_user_id()
    clean = (new_title or "").strip()
    if not thread_id or not clean:
        return get_thread_detail(db_path, thread_id)
    with db_write(db_path) as conn:
        cur = conn.execute(
            "UPDATE chat_threads SET title = ?, updated_at = ? WHERE thread_id = ? AND user_id = ?",
            (clean[:60], _now_iso(), thread_id, uid),
        )
        conn.commit()
        if cur.rowcount == 0:
            return None
    return get_thread_detail(db_path, thread_id)


def append_thread_message(
    db_path: str | Path,
    thread_id: str,
    role: str,
    content: str,
    anchor: dict[str, Any] | None = None,
    suggested_title: str = "",
) -> None:
    """将用户提问或 Agent 回复持久化写入当前会话，并自动提炼会话标题与画布锚点."""
    if not thread_id or not content.strip():
        return
    uid = get_current_user_id()
    now = _now_iso()
    with db_write(db_path) as conn:
        conn.execute(
            """
            INSERT INTO chat_messages (user_id, thread_id, role, content, anchor_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (uid, thread_id, role, content, json.dumps(anchor or {}, ensure_ascii=False), now),
        )
        row = conn.execute(
            "SELECT title, anchor_json FROM chat_threads WHERE thread_id = ?",
            (thread_id,),
        ).fetchone()
        if row:
            cur_title, cur_anchor_raw = row[0], row[1]
            new_title = cur_title
            if suggested_title and ("新研究会话" in cur_title or "初始会话" in cur_title or "新会话" in cur_title or cur_title.endswith("· 会话")):
                new_title = suggested_title[:36]
            new_anchor = json.dumps(anchor, ensure_ascii=False) if anchor else cur_anchor_raw
            conn.execute(
                "UPDATE chat_threads SET title = ?, anchor_json = ?, updated_at = ? WHERE thread_id = ?",
                (new_title, new_anchor, now, thread_id),
            )
        conn.commit()


def get_thread_detail(
    db_path: str | Path,
    thread_id: str,
    activate_on_sheet: str | None = None,
) -> dict[str, Any] | None:
    """读取单条会话的完整消息记录与画布复活锚点."""
    if not thread_id:
        return None
    uid = get_current_user_id()
    conn = get_connection(db_path)
    t_row = conn.execute(
        """
        SELECT thread_id, sheet_id, symbol, timeframe, title, anchor_json, updated_at
        FROM chat_threads WHERE thread_id = ? AND user_id = ?
        """,
        (thread_id, uid),
    ).fetchone()
    if not t_row:
        return None

    if activate_on_sheet:
        with db_write(db_path) as wconn:
            wconn.execute(
                """
                UPDATE workspace_sheets
                SET active_thread_id = ?, symbol = ?, timeframe = ?, updated_at = ?
                WHERE sheet_id = ? AND user_id = ?
                """,
                (thread_id, t_row[2], t_row[3], _now_iso(), activate_on_sheet, uid),
            )
            wconn.commit()

    m_rows = conn.execute(
        """
        SELECT msg_id, role, content, anchor_json, created_at
        FROM chat_messages
        WHERE thread_id = ?
        ORDER BY msg_id ASC
        """,
        (thread_id,),
    ).fetchall()

    return {
        "thread_id": t_row[0],
        "sheet_id": t_row[1],
        "symbol": t_row[2],
        "timeframe": t_row[3],
        "title": t_row[4],
        "anchor": json.loads(t_row[5] or "{}"),
        "updated_at": t_row[6],
        "messages": [
            {
                "msg_id": int(m[0]),
                "role": m[1],
                "content": m[2],
                "anchor": json.loads(m[3] or "{}"),
                "created_at": m[4],
            }
            for m in m_rows
        ],
    }


def list_threads(
    db_path: str | Path,
    symbol: str | None = None,
    sheet_id: str | None = None,
    query: str = "",
) -> list[dict[str, Any]]:
    """查询历史会话列表（按当前用户物理隔离，支持关键词全文检索）."""
    uid = get_current_user_id()
    conn = get_connection(db_path)
    clauses: list[str] = ["t.user_id = ?"]
    params: list[Any] = [uid]
    if symbol:
        norm_sym, _ = normalize_symbol(symbol)
        clauses.append("t.symbol = ?")
        params.append(norm_sym)
    if sheet_id:
        clauses.append("t.sheet_id = ?")
        params.append(sheet_id)
    if query.strip():
        kw = f"%{query.strip()}%"
        clauses.append(
            "(t.title LIKE ? OR EXISTS (SELECT 1 FROM chat_messages cm WHERE cm.thread_id = t.thread_id AND cm.content LIKE ?))"
        )
        params.extend([kw, kw])

    where_sql = f"WHERE {' AND '.join(clauses)}"
    rows = conn.execute(
        f"""
        SELECT t.thread_id, t.sheet_id, t.symbol, t.timeframe, t.title, t.anchor_json, t.updated_at,
               COUNT(m.msg_id) AS msg_count
        FROM chat_threads t
        LEFT JOIN chat_messages m ON m.thread_id = t.thread_id
        {where_sql}
        GROUP BY t.thread_id
        ORDER BY t.updated_at DESC
        LIMIT 40
        """,
        tuple(params),
    ).fetchall()

    return [
        {
            "thread_id": r[0],
            "sheet_id": r[1],
            "symbol": r[2],
            "timeframe": r[3],
            "title": r[4],
            "anchor": json.loads(r[5] or "{}"),
            "updated_at": r[6],
            "message_count": int(r[7]),
        }
        for r in rows
    ]


def build_isolated_context_messages(
    db_path: str | Path,
    thread_id: str,
    expected_symbol: str,
    user_query: str = "",
    max_turns: int = 8,
) -> tuple[list[dict[str, str]], list[str]]:
    """构造严格隔离的多轮历史上下文（绝不混入异股或异用户消息；仅在 @表名 显式点名时注入只读跨表摘要）."""
    norm_sym, _ = normalize_symbol(expected_symbol)
    detail = get_thread_detail(db_path, thread_id)
    history: list[dict[str, str]] = []

    if detail and detail["symbol"] == norm_sym:
        recent = detail["messages"][-max_turns:]
        for msg in recent:
            history.append({"role": msg["role"], "content": msg["content"]})

    bridged_names: list[str] = []
    mentions = re.findall(r"@([\w\u4e00-\u9fa5_-]+)", user_query or "")
    if mentions:
        all_sheets = list_sheets(db_path)
        for m_name in mentions:
            matched = next((s for s in all_sheets if s["name"].lower() == m_name.lower()), None)
            if not matched:
                continue
            other_detail = get_thread_detail(db_path, matched["active_thread_id"])
            if other_detail and other_detail["messages"]:
                last_ai = next(
                    (x["content"] for x in reversed(other_detail["messages"]) if x["role"] == "assistant"),
                    other_detail["messages"][-1]["content"],
                )
                snippet = last_ai[:260].replace("\n", " ")
                bridged_names.append(matched["name"])
                history.append(
                    {
                        "role": "system",
                        "content": f"[用户显式跨表引用 @{matched['name']} ({matched['symbol']}) 摘要]：{snippet}",
                    }
                )

    return history, bridged_names
