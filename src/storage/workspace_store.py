"""Stage 02 · 工作表持久化与工作表级 Agent 会话物理隔离底座 (Excel Sheet Tabs + Thread History).

设计铁律（对齐 docs/ARCHITECTURE.md 第 5e 节）：
1. 类 Excel 多工作表落盘 (workspace_sheets)：每个标签页（如 'NVDA分析'、'AAPL分析'）独立保存标的、周期、图钉/量能带开关、视口区间与当前激活会话 ID，关闭浏览器重开原样恢复。
2. 铁壁防串味隔离 (Zero Context Bleeding)：
   - 不同工作表各自绑定专属 thread_id，切换至 'AAPL分析' 绝不加载 'NVDA分析' 的聊天上下文；
   - 切回 'NVDA分析' 时无缝续接刚才聊到一半的英伟达专属会话；
   - 若在同一工作表内直接切换股票代码，自动归档旧股对话并创建新股干净会话；
   - 仅当用户在提问中显式输入 '@工作表名' 时，才按需注入该表的百字只读摘要供跨表对比。
3. 图文双向复活历史 (chat_threads + anchor_json)：每条历史会话绑定当时的画布坐标（标的、周期、图钉/K线日期），点击历史记录即可让左图与右文同步回到当时的研究现场。
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from typing import Any
import uuid

from providers.us_equity import normalize_symbol
from storage.snapshot_store import init_snapshot_tables


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


DEFAULT_SHEET_VIEW_STATE: dict[str, Any] = {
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
    "maPeriods": [10, 20],
    "riskPlan": None,
    "theme": "dark",
}


def _normalize_sheet_state(raw_state: dict[str, Any] | None) -> dict[str, Any]:
    """统一工作表视图默认值，并将未显式锁定旧模式的历史工作表平滑升级为纯折线 + 默认均线."""
    merged = dict(DEFAULT_SHEET_VIEW_STATE)
    if isinstance(raw_state, dict):
        merged.update(raw_state)
    if not merged.get("chartStyleExplicit"):
        merged["chartStyle"] = "line_only"
    if not isinstance(merged.get("maPeriods"), list):
        merged["maPeriods"] = [10, 20]
    return merged


def init_workspace_tables(db_path: str | Path) -> None:
    """确保本地 SQLite 具备多工作表与隔离会话历史三张表."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS workspace_sheets (
                sheet_id         TEXT PRIMARY KEY,
                name             TEXT NOT NULL,
                symbol           TEXT NOT NULL,
                timeframe        TEXT NOT NULL,
                state_json       TEXT NOT NULL,
                active_thread_id TEXT NOT NULL,
                sort_order       INTEGER NOT NULL,
                updated_at       TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_threads (
                thread_id  TEXT PRIMARY KEY,
                sheet_id   TEXT NOT NULL,
                symbol     TEXT NOT NULL,
                timeframe  TEXT NOT NULL,
                title      TEXT NOT NULL,
                anchor_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_messages (
                msg_id      INTEGER PRIMARY KEY AUTOINCREMENT,
                thread_id   TEXT NOT NULL,
                role        TEXT NOT NULL,
                content     TEXT NOT NULL,
                anchor_json TEXT NOT NULL,
                created_at  TEXT NOT NULL
            )
            """
        )
        conn.commit()


def _create_thread_row(
    conn: sqlite3.Connection,
    sheet_id: str,
    symbol: str,
    timeframe: str = "1D",
    title: str = "",
    anchor: dict[str, Any] | None = None,
) -> str:
    thread_id = f"thr_{uuid.uuid4().hex[:10]}"
    norm_sym, ticker = normalize_symbol(symbol)
    label = ticker or "空白页"
    clean_title = title.strip() if title else f"{label} 新研究会话 ({timeframe})"
    now = _now_iso()
    conn.execute(
        """
        INSERT INTO chat_threads (thread_id, sheet_id, symbol, timeframe, title, anchor_json, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (thread_id, sheet_id, norm_sym, timeframe, clean_title, json.dumps(anchor or {}, ensure_ascii=False), now),
    )
    return thread_id


def ensure_default_sheets(db_path: str | Path) -> list[dict[str, Any]]:
    """首次打开工作台时自动预置『NVDA分析』与『AAPL分析』两张隔离工作表."""
    init_workspace_tables(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        count = conn.execute("SELECT COUNT(*) FROM workspace_sheets").fetchone()[0]
        if count == 0:
            now = _now_iso()
            starters = [
                ("sheet_nvda", "NVDA分析", "US:NVDA", "1D", 1),
                ("sheet_aapl", "AAPL分析", "US:AAPL", "1D", 2),
            ]
            for sid, name, sym, tf, order in starters:
                tid = _create_thread_row(conn, sid, sym, tf, title=f"{name} · 初始会话")
                conn.execute(
                    """
                    INSERT INTO workspace_sheets
                    (sheet_id, name, symbol, timeframe, state_json, active_thread_id, sort_order, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (sid, name, sym, tf, json.dumps(DEFAULT_SHEET_VIEW_STATE), tid, order, now),
                )
            conn.commit()
    return list_sheets(db_path)


def list_sheets(db_path: str | Path) -> list[dict[str, Any]]:
    """按排序读取所有已保存的工作表标签页及其当前激活会话摘要."""
    init_workspace_tables(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute(
            """
            SELECT sheet_id, name, symbol, timeframe, state_json, active_thread_id, sort_order, updated_at
            FROM workspace_sheets
            ORDER BY sort_order ASC, updated_at ASC
            """
        ).fetchall()
        sheets: list[dict[str, Any]] = []
        for r in rows:
            msg_cnt = conn.execute(
                "SELECT COUNT(*) FROM chat_messages WHERE thread_id = ?",
                (r[5],),
            ).fetchone()[0]
            sheets.append(
                {
                    "sheet_id": r[0],
                    "name": r[1],
                    "symbol": r[2],
                    "timeframe": r[3],
                    "state": _normalize_sheet_state(json.loads(r[4] or "{}")),
                    "active_thread_id": r[5],
                    "sort_order": int(r[6]),
                    "updated_at": r[7],
                    "active_message_count": int(msg_cnt),
                }
            )
    return sheets


def save_sheet(
    db_path: str | Path,
    sheet_id: str | None = None,
    name: str | None = None,
    symbol: str = "US:NVDA",
    timeframe: str = "1D",
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """新建或更新工作表；若同页切换了标的，自动归档旧股会话并分配新股专属隔离会话！"""
    ensure_default_sheets(db_path)
    norm_sym, ticker = normalize_symbol(symbol)
    now = _now_iso()
    context_switched = False

    with closing(sqlite3.connect(db_path)) as conn:
        existing = (
            conn.execute(
                "SELECT sheet_id, name, symbol, timeframe, state_json, active_thread_id, sort_order FROM workspace_sheets WHERE sheet_id = ?",
                (sheet_id,),
            ).fetchone()
            if sheet_id
            else None
        )

        if existing is None:
            new_id = sheet_id or f"sheet_{uuid.uuid4().hex[:8]}"
            max_order = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM workspace_sheets").fetchone()[0]
            clean_name = (name or "").strip() or (f"{ticker}分析" if ticker else "新标签页")
            merged_state = dict(DEFAULT_SHEET_VIEW_STATE)
            if state:
                merged_state.update(state)
            tid = _create_thread_row(conn, new_id, norm_sym, timeframe, title=f"{clean_name} · 会话")
            conn.execute(
                """
                INSERT INTO workspace_sheets
                (sheet_id, name, symbol, timeframe, state_json, active_thread_id, sort_order, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (new_id, clean_name, norm_sym, timeframe, json.dumps(merged_state), tid, int(max_order) + 1, now),
            )
            target_id = new_id
        else:
            old_sym = existing[2]
            existing_name = existing[1]
            # 若原先是空白『新标签页』且首次输入了股票代码，自动将标签页名字更新为对应股票名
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

            # 🛡️ 关键防串味门禁：若在同一标签页内换了股票，绝不沿用旧股票聊天线程！
            if old_sym != norm_sym:
                context_switched = bool(old_sym and norm_sym)
                if norm_sym:
                    prev_same_sym = conn.execute(
                        """
                        SELECT thread_id FROM chat_threads
                        WHERE sheet_id = ? AND symbol = ?
                        ORDER BY updated_at DESC LIMIT 1
                        """,
                        (existing[0], norm_sym),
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
                        )
                else:
                    active_tid = _create_thread_row(conn, existing[0], "", timeframe, title="空白页会话")

            conn.execute(
                """
                UPDATE workspace_sheets
                SET name = ?, symbol = ?, timeframe = ?, state_json = ?, active_thread_id = ?, updated_at = ?
                WHERE sheet_id = ?
                """,
                (clean_name, norm_sym, timeframe, json.dumps(cur_state), active_tid, now, existing[0]),
            )
            target_id = existing[0]

        conn.commit()

    updated = next(s for s in list_sheets(db_path) if s["sheet_id"] == target_id)
    updated["context_switched"] = context_switched
    return updated


def delete_sheet(db_path: str | Path, sheet_id: str) -> list[dict[str, Any]]:
    """删除指定工作表并级联清理其名下线程、消息与画布快照（至少保留 1 张防空屏）."""
    ensure_default_sheets(db_path)
    init_snapshot_tables(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        total = conn.execute("SELECT COUNT(*) FROM workspace_sheets").fetchone()[0]
        if total > 1:
            t_rows = conn.execute(
                "SELECT thread_id FROM chat_threads WHERE sheet_id = ?",
                (sheet_id,),
            ).fetchall()
            for (tid,) in t_rows:
                conn.execute("DELETE FROM chat_messages WHERE thread_id = ?", (tid,))
                conn.execute("DELETE FROM canvas_snapshots WHERE thread_id = ?", (tid,))
            conn.execute("DELETE FROM canvas_snapshots WHERE sheet_id = ?", (sheet_id,))
            conn.execute("DELETE FROM chat_threads WHERE sheet_id = ?", (sheet_id,))
            conn.execute("DELETE FROM workspace_sheets WHERE sheet_id = ?", (sheet_id,))
            conn.commit()
    return list_sheets(db_path)


def create_new_thread(
    db_path: str | Path,
    sheet_id: str,
    symbol: str,
    timeframe: str = "1D",
    title: str = "",
    anchor: dict[str, Any] | None = None,
    reuse_if_empty: bool = True,
) -> dict[str, Any]:
    """在指定工作表下点击『新对话』时创建全新隔离会话；若当前激活会话本就为空则原地重置以防垃圾堆积."""
    ensure_default_sheets(db_path)
    norm_sym, ticker = normalize_symbol(symbol)
    label = ticker or "空白页"
    now = _now_iso()
    with closing(sqlite3.connect(db_path)) as conn:
        if reuse_if_empty and sheet_id:
            row = conn.execute(
                """
                SELECT s.active_thread_id, t.symbol,
                       (SELECT COUNT(*) FROM chat_messages m WHERE m.thread_id = s.active_thread_id) AS msg_cnt
                FROM workspace_sheets s
                JOIN chat_threads t ON t.thread_id = s.active_thread_id
                WHERE s.sheet_id = ?
                """,
                (sheet_id,),
            ).fetchone()
            if row and row[1] == norm_sym and int(row[2] or 0) == 0:
                clean_title = title.strip() if title else f"{label} 新研究会话 ({timeframe})"
                conn.execute(
                    """
                    UPDATE chat_threads
                    SET timeframe = ?, title = ?, anchor_json = ?, updated_at = ?
                    WHERE thread_id = ?
                    """,
                    (timeframe, clean_title, json.dumps(anchor or {}, ensure_ascii=False), now, row[0]),
                )
                conn.commit()
                return get_thread_detail(db_path, row[0])  # type: ignore[return-value]

        tid = _create_thread_row(conn, sheet_id, norm_sym, timeframe, title=title, anchor=anchor)
        conn.execute(
            "UPDATE workspace_sheets SET active_thread_id = ?, updated_at = ? WHERE sheet_id = ?",
            (tid, now, sheet_id),
        )
        conn.commit()
    return get_thread_detail(db_path, tid)  # type: ignore[return-value]


def delete_thread(db_path: str | Path, thread_id: str) -> dict[str, Any] | None:
    """级联删除历史会话（消息+快照+线程）；若恰为某工作表当前激活会话则自动无缝绑定新干净会话."""
    if not thread_id:
        return None
    ensure_default_sheets(db_path)
    init_snapshot_tables(db_path)
    now = _now_iso()
    rebound_sheets: list[dict[str, str]] = []

    with closing(sqlite3.connect(db_path)) as conn:
        t_row = conn.execute(
            "SELECT thread_id, sheet_id, symbol, timeframe FROM chat_threads WHERE thread_id = ?",
            (thread_id,),
        ).fetchone()
        if not t_row:
            return None

        affected_sheets = conn.execute(
            "SELECT sheet_id, symbol, timeframe FROM workspace_sheets WHERE active_thread_id = ?",
            (thread_id,),
        ).fetchall()

        conn.execute("DELETE FROM chat_messages WHERE thread_id = ?", (thread_id,))
        conn.execute("DELETE FROM canvas_snapshots WHERE thread_id = ?", (thread_id,))
        conn.execute("DELETE FROM chat_threads WHERE thread_id = ?", (thread_id,))

        for s_id, s_sym, s_tf in affected_sheets:
            fallback = conn.execute(
                """
                SELECT thread_id FROM chat_threads
                WHERE sheet_id = ? AND symbol = ?
                ORDER BY updated_at DESC LIMIT 1
                """,
                (s_id, s_sym),
            ).fetchone()
            if fallback:
                new_tid = fallback[0]
            else:
                new_tid = _create_thread_row(conn, s_id, s_sym, s_tf)
            conn.execute(
                "UPDATE workspace_sheets SET active_thread_id = ?, updated_at = ? WHERE sheet_id = ?",
                (new_tid, now, s_id),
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
    ensure_default_sheets(db_path)
    init_snapshot_tables(db_path)
    norm_sym, _ = normalize_symbol(symbol) if symbol else ("", "")
    deleted_ids: list[str] = []

    with closing(sqlite3.connect(db_path)) as conn:
        active_rows = conn.execute("SELECT active_thread_id FROM workspace_sheets").fetchall()
        active_ids = {r[0] for r in active_rows}

        clauses: list[str] = []
        params: list[Any] = []
        if sheet_id:
            clauses.append("t.sheet_id = ?")
            params.append(sheet_id)
        if norm_sym:
            clauses.append("t.symbol = ?")
            params.append(norm_sym)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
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
    clean = (new_title or "").strip()
    if not thread_id or not clean:
        return get_thread_detail(db_path, thread_id)
    init_workspace_tables(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        cur = conn.execute(
            "UPDATE chat_threads SET title = ?, updated_at = ? WHERE thread_id = ?",
            (clean[:60], _now_iso(), thread_id),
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
    init_workspace_tables(db_path)
    now = _now_iso()
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            """
            INSERT INTO chat_messages (thread_id, role, content, anchor_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (thread_id, role, content, json.dumps(anchor or {}, ensure_ascii=False), now),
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
    init_workspace_tables(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        t_row = conn.execute(
            "SELECT thread_id, sheet_id, symbol, timeframe, title, anchor_json, updated_at FROM chat_threads WHERE thread_id = ?",
            (thread_id,),
        ).fetchone()
        if not t_row:
            return None
        if activate_on_sheet:
            conn.execute(
                "UPDATE workspace_sheets SET active_thread_id = ?, symbol = ?, timeframe = ?, updated_at = ? WHERE sheet_id = ?",
                (thread_id, t_row[2], t_row[3], _now_iso(), activate_on_sheet),
            )
            conn.commit()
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
    """查询历史会话列表（支持仅看当前标的/工作表，或跨全部历史全文搜索关键词）."""
    init_workspace_tables(db_path)
    clauses: list[str] = []
    params: list[Any] = []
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

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with closing(sqlite3.connect(db_path)) as conn:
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
    """构造严格隔离的多轮历史上下文（绝不混入异股消息；仅在 @表名 显式点名时注入只读跨表摘要）."""
    norm_sym, _ = normalize_symbol(expected_symbol)
    detail = get_thread_detail(db_path, thread_id)
    history: list[dict[str, str]] = []

    # 🛡️ 服务端硬隔离锁：若线程标的与当前画布标的不一致，拒绝加载任何旧消息！
    if detail and detail["symbol"] == norm_sym:
        recent = detail["messages"][-max_turns:]
        for msg in recent:
            history.append({"role": msg["role"], "content": msg["content"]})

    # 显式 @工作表名 跨表只读桥接（如用户输入 '@NVDA分析 对比一下跳空幅度'）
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
