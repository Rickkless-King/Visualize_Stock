"""Stage 02 ~ Stage 03 · FastAPI 后端服务入口 (取数防重 -> 多周期重采样 -> 图钉/未来催化 -> Agent 1.0 归因 & Agent 2.0 ReAct 边说边画).

启动方式（在项目根目录激活 .venv 后）：
    uvicorn app.server:app --reload --app-dir src
然后浏览器打开：
    http://127.0.0.1:8000
"""

from __future__ import annotations

from collections.abc import Iterator
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
import httpx
from pydantic import BaseModel
from app.public_guard import install_public_guard, with_public_request_config

from agent.orchestrator import (
    is_structure_replay_intent,
    stream_price_action_replay,
)
from engine.pin_detector import (
    build_all_pins,
    build_future_horizon,
    compute_volume_band_series,
)
from engine.resampler import SUPPORTED_TIMEFRAMES, resample_bars
from engine.structure_detector import (
    build_structure_caliper,
    find_trendline_divergence,
)
from providers.llm_gateway import (
    format_sse_event,
    stream_isolated_followup,
    stream_pin_attribution,
)
from providers.us_equity import (
    fetch_daily_bars,
    get_corporate_events,
    get_live_session_status,
    get_symbol_meta,
    normalize_symbol,
    search_symbols,
)
from storage.bars_store import (
    find_missing_weekdays,
    load_stored_daily_bars,
    save_daily_bars,
)
from storage.secret_vault import (
    PROVIDER_PRESETS,
    load_llm_config,
    save_llm_config,
)
from storage.snapshot_store import (
    get_canvas_snapshot,
    list_canvas_snapshots,
    save_canvas_snapshot,
)
from storage.workspace_store import (
    append_thread_message,
    build_isolated_context_messages,
    create_new_thread,
    delete_sheet,
    ensure_default_sheets,
    get_thread_detail,
    list_threads,
    rename_thread,
    save_sheet,
)

DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "market_bars.sqlite3"
load_llm_config = with_public_request_config(load_llm_config)
STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"


class LLMConfigRequest(BaseModel):
    provider: str = "deepseek"
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    clear_key: bool = False


class PinExplainRequest(BaseModel):
    pin: dict[str, Any]
    sheet_id: str = ""
    thread_id: str = ""


class SheetSaveRequest(BaseModel):
    sheet_id: str | None = None
    name: str | None = None
    symbol: str = "US:NVDA"
    timeframe: str = "1D"
    state: dict[str, Any] | None = None


class NewThreadRequest(BaseModel):
    sheet_id: str
    symbol: str
    timeframe: str = "1D"
    title: str = ""


class ThreadRenameRequest(BaseModel):
    title: str


class ChatFollowupRequest(BaseModel):
    sheet_id: str = ""
    sheet_name: str = "当前工作表"
    thread_id: str = ""
    symbol: str = "US:NVDA"
    timeframe: str = "1D"
    message: str = ""
    attachments: list[dict[str, str]] = []
    selected_pin: dict[str, Any] | None = None


class StructureReplayRequest(BaseModel):
    symbol: str = "US:NVDA"
    timeframe: str = "1D"
    sheet_id: str = ""
    thread_id: str = ""
    message: str = "把近三个月走势分三步边讲边画给我"
    lookback: int = 68


class TrendlineForkRequest(BaseModel):
    symbol: str = "US:NVDA"
    timeframe: str = "1D"
    sheet_id: str = ""
    thread_id: str = ""
    snapshot_id: str = ""
    ai_line: dict[str, Any]
    new_p1: dict[str, Any] | None = None
    new_p2: dict[str, Any]
    ai_drawings: list[dict[str, Any]] = []


def create_app(
    db_path: Path | None = None,
    llm_transport: httpx.BaseTransport | None = None,
) -> FastAPI:
    """创建 FastAPI 应用实例（支持测试时注入临时数据库路径与模拟 HTTP 传输层）."""
    active_db = db_path or DEFAULT_DB_PATH
    if db_path is None and os.environ.get("DB_DIR"):
        active_db = Path(os.environ["DB_DIR"]) / DEFAULT_DB_PATH.name
    app = FastAPI(title="Visualize_Stock Stage 02 API", version="0.2.0")
    install_public_guard(app)

    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(STATIC_INDEX)

    @app.post("/api/sync/{symbol}")
    def sync_symbol(symbol: str) -> dict[str, Any]:
        """点击网页『重新导入并防重体检』时触发：取数 -> 幂等存库 -> 检查有无漏采交易日."""
        norm_sym, _ = normalize_symbol(symbol)
        raw_bars = fetch_daily_bars(norm_sym, prefer_offline=True)
        stored_count = save_daily_bars(active_db, norm_sym, raw_bars)
        stored_bars = load_stored_daily_bars(active_db, norm_sym)
        missing_days = find_missing_weekdays(stored_bars)
        return {
            "symbol": norm_sym,
            "imported_batch_size": len(raw_bars),
            "stored_count": stored_count,
            "missing_days": missing_days,
        }

    @app.get("/api/symbols/search")
    def api_search_symbols(q: str = Query(default="", description="代码/中文简称/英文公司名")) -> dict[str, Any]:
        """支持 NVDA / nvda / 英伟达 / Nvidia / GTLB 实时模糊搜索与补全."""
        return {"items": search_symbols(q, limit=8)}

    @app.get("/api/bars")
    def get_bars(
        symbol: str = Query(default="US:NVDA", description="股票代码或中英文简称，如 NVDA / 英伟达 / Nvidia / GTLB"),
        tf: str = Query(default="1D", description="目标周期：1D / 1W / 1M / 1Q"),
    ) -> dict[str, Any]:
        """点击网页周期或地址栏输入股票时触发：读库 -> 实时聚合 -> 挂载 E/S/D/! 图钉与量能参考带."""
        if tf not in SUPPORTED_TIMEFRAMES:
            raise HTTPException(status_code=400, detail=f"不支持的周期 {tf}，仅支持 {SUPPORTED_TIMEFRAMES}")

        norm_sym, _ = normalize_symbol(symbol)
        if not norm_sym:
            raise HTTPException(status_code=400, detail="请输入有效的股票代码或简称")
        daily_bars = load_stored_daily_bars(active_db, norm_sym)
        if not daily_bars:
            try:
                seeded = fetch_daily_bars(norm_sym, prefer_offline=True)
            except Exception as exc:
                raise HTTPException(status_code=404, detail=f"未找到美股标的 '{symbol}' 的行情数据（请检查代码或简称）") from exc
            if not seeded:
                raise HTTPException(status_code=404, detail=f"标的 '{symbol}' 暂无日线数据")
            save_daily_bars(active_db, norm_sym, seeded)
            daily_bars = load_stored_daily_bars(active_db, norm_sym)

        # 👇 完整保留你在 Stage 01 亲手写通的重采样与缺口体检代码
        bars=resample_bars(daily_bars,tf)
        missing_days=find_missing_weekdays(daily_bars)

        events = get_corporate_events(norm_sym)
        vis_slots_by_tf = {"1D": 24, "1W": 14, "1M": 6, "1Q": 4}
        future_horizon = build_future_horizon(
            norm_sym,
            bars,
            events,
            horizon_slots=24,
            visual_slots=vis_slots_by_tf.get(tf, 12),
        )

        # -----------------------------------------------------------------
        # 🌱 Step 2.3 温柔填空（仅需把下方 3 行默认空值替换成 3~4 行真实调用，让历史 E/S/D/! 图钉与量能带上屏！）
        #
        # 🔗 全链路位置：
        #   • 谁触发我：浏览器加载画布、切换『日线/周线/月线/季线』或切换『NVDA / AAPL』；
        #   • 上面已帮你取好 events 台账并点亮了右侧『未来催化水平延伸轨 future_horizon』；
        #   • 你只需调用你写好的图钉与量能带引擎，替换下面 3 行空壳默认值：
        #       1) pins = build_all_pins(norm_sym, bars, events)
        #       2) volume_band = compute_volume_band_series(bars)
        #       3) default_pin_count = sum(1 for p in pins if p["default_visible"])
        # -----------------------------------------------------------------
        pins=build_all_pins(norm_sym,bars,events)
        volume_band=compute_volume_band_series(bars)
        default_pin_count=sum(1 for p in pins if p["default_visible"])

        return {
            "symbol": norm_sym,
            "symbol_meta": get_symbol_meta(norm_sym),
            "timeframe": tf,
            "daily_count": len(daily_bars),
            "bar_count": len(bars),
            "missing_days": missing_days,
            "unfinished_tail": tf in ("1W", "1M", "1Q"),
            "bars": bars,
            "pins": pins,
            "default_pin_count": default_pin_count,
            "volume_band": volume_band,
            "live_session": get_live_session_status(),
            "future_horizon": future_horizon,
        }

    @app.get("/api/llm/config")
    def get_llm_config() -> dict[str, Any]:
        """供网页右上角『🔑 连接中心』读取当前掩码状态与预设列表（绝不返回明文 Key）."""
        cfg = load_llm_config(active_db, include_raw_key=False)
        return {"config": cfg, "presets": PROVIDER_PRESETS}

    @app.post("/api/llm/config")
    def update_llm_config(req: LLMConfigRequest) -> dict[str, Any]:
        """在网页右上角『🔑 连接中心』点击保存时触发，写入本地 SQLite 保险箱并返回脱敏状态."""
        saved = save_llm_config(
            db_path=active_db,
            provider=req.provider,
            api_key=req.api_key,
            base_url=req.base_url,
            model=req.model,
            clear_key=req.clear_key,
        )
        return {"ok": True, "config": saved}

    @app.get("/api/workspace/sheets")
    def api_list_sheets() -> dict[str, Any]:
        """读取全部本地持久化的类 Excel 分析工作表及其当前激活会话."""
        sheets = ensure_default_sheets(active_db)
        first_tid = sheets[0]["active_thread_id"] if sheets else ""
        active_thread = get_thread_detail(active_db, first_tid) if first_tid else None
        return {"sheets": sheets, "initial_thread": active_thread}

    @app.post("/api/workspace/sheets")
    def api_save_sheet(req: SheetSaveRequest) -> dict[str, Any]:
        """新建、重命名或自动保存工作表状态；若同页换股则自动切换至隔离新会话."""
        saved = save_sheet(
            db_path=active_db,
            sheet_id=req.sheet_id,
            name=req.name,
            symbol=req.symbol,
            timeframe=req.timeframe,
            state=req.state,
        )
        thread = get_thread_detail(active_db, saved["active_thread_id"])
        return {"sheet": saved, "thread": thread, "sheets": ensure_default_sheets(active_db)}

    @app.delete("/api/workspace/sheets/{sheet_id}")
    def api_delete_sheet(sheet_id: str) -> dict[str, Any]:
        """删除指定工作表（至少保留 1 张）."""
        remaining = delete_sheet(active_db, sheet_id)
        return {"sheets": remaining}

    @app.get("/api/agent/threads")
    def api_list_threads(
        symbol: str = Query(default="", description="按标的过滤；留空则查全部标的"),
        sheet_id: str = Query(default="", description="按工作表过滤"),
        q: str = Query(default="", description="搜索聊天关键词"),
    ) -> dict[str, Any]:
        """查询『🕘 历史会话』列表（支持仅看当前标的或全局搜索）."""
        items = list_threads(
            active_db,
            symbol=symbol or None,
            sheet_id=sheet_id or None,
            query=q,
        )
        return {"threads": items}

    @app.post("/api/agent/threads")
    def api_create_thread(req: NewThreadRequest) -> dict[str, Any]:
        """点击『➕ 新对话』时在当前工作表下开启全新隔离会话."""
        created = create_new_thread(
            active_db,
            sheet_id=req.sheet_id,
            symbol=req.symbol,
            timeframe=req.timeframe,
            title=req.title,
        )
        return {"thread": created}

    @app.get("/api/agent/threads/{thread_id}")
    def api_get_thread(
        thread_id: str,
        activate_sheet_id: str = Query(default="", description="若传入则同步绑定至该工作表"),
    ) -> dict[str, Any]:
        """点击某条历史记录时读取完整消息与当时画布锚点（实现图文双向回到现场）."""
        detail = get_thread_detail(
            active_db,
            thread_id,
            activate_on_sheet=activate_sheet_id or None,
        )
        if not detail:
            raise HTTPException(status_code=404, detail="未找到该历史会话")
        return {"thread": detail}

    @app.patch("/api/agent/threads/{thread_id}")
    def api_rename_thread(thread_id: str, req: ThreadRenameRequest) -> dict[str, Any]:
        """在『🕘 历史会话』列表中重命名指定会话标题并持久化."""
        updated = rename_thread(active_db, thread_id, req.title)
        if not updated:
            raise HTTPException(status_code=404, detail="未找到该历史会话")
        return {"thread": updated}

    @app.post("/api/agent/pin-stream")
    def explain_pin_stream(req: PinExplainRequest) -> StreamingResponse:
        """点击左图任意图钉或未来催化时触发，SSE 流式推送并自动存入当前工作表的隔离会话."""
        llm_cfg = load_llm_config(active_db, include_raw_key=True)
        event_iter = stream_pin_attribution(
            req.pin,
            llm_cfg,
            session_id=req.thread_id,
            transport=llm_transport,
        )

        # 提前拉取第 1 帧 trace：若 Step 2.4 尚未填写，能直接返回清晰可读的错误提示
        try:
            first_packet = next(event_iter)
        except NotImplementedError as exc:
            raise HTTPException(status_code=501, detail=str(exc)) from exc

        pin = req.pin
        anchor = {
            "symbol": pin.get("symbol", ""),
            "bar_time": pin.get("bar_time", ""),
            "raw_timestamp": pin.get("raw_timestamp", ""),
            "pin_id": pin.get("id", ""),
            "category": pin.get("category", ""),
            "is_future": bool(pin.get("is_future", False)),
        }
        user_turn_text = f"请解读 [{pin.get('badge', pin.get('category'))}] {pin.get('raw_timestamp')} · {pin.get('title')}"
        if req.thread_id:
            append_thread_message(
                active_db,
                req.thread_id,
                role="user",
                content=user_turn_text,
                anchor=anchor,
                suggested_title=f"[{pin.get('badge', pin.get('category'))}] {pin.get('raw_timestamp')} {pin.get('title', '')[:16]}",
            )

        def _sse_generator() -> Iterator[str]:
            collected: list[str] = []
            yield format_sse_event(first_packet["event"], first_packet["data"])
            for packet in event_iter:
                if packet["event"] == "token":
                    collected.append(packet["data"].get("text", ""))
                yield format_sse_event(packet["event"], packet["data"])
            if req.thread_id and collected:
                append_thread_message(
                    active_db,
                    req.thread_id,
                    role="assistant",
                    content="".join(collected),
                    anchor=anchor,
                )

        return StreamingResponse(
            _sse_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    def _load_resampled_bars(symbol: str, tf: str) -> tuple[str, list[dict[str, Any]]]:
        """供 Stage 03 几何卡尺、边说边画与分歧计算复用的内部读库聚合助手."""
        if tf not in SUPPORTED_TIMEFRAMES:
            raise HTTPException(status_code=400, detail=f"不支持的周期 {tf}")
        norm_sym, _ = normalize_symbol(symbol)
        if not norm_sym:
            raise HTTPException(status_code=400, detail="请输入有效的股票代码或简称")
        daily_bars = load_stored_daily_bars(active_db, norm_sym)
        if not daily_bars:
            seeded = fetch_daily_bars(norm_sym, prefer_offline=True)
            if not seeded:
                raise HTTPException(status_code=404, detail=f"标的 '{symbol}' 暂无日线数据")
            save_daily_bars(active_db, norm_sym, seeded)
            daily_bars = load_stored_daily_bars(active_db, norm_sym)
        return norm_sym, resample_bars(daily_bars, tf)

    def _build_replay_streaming_response(
        norm_sym: str,
        tf: str,
        bars: list[dict[str, Any]],
        user_query: str,
        sheet_id: str,
        thread_id: str,
        lookback: int = 68,
    ) -> StreamingResponse:
        llm_cfg = load_llm_config(active_db, include_raw_key=True)
        event_iter = stream_price_action_replay(
            db_path=active_db,
            symbol=norm_sym,
            timeframe=tf,
            bars=bars,
            user_query=user_query,
            llm_cfg=llm_cfg,
            sheet_id=sheet_id,
            thread_id=thread_id,
            lookback=lookback,
            transport=llm_transport,
        )
        try:
            first_packet = next(event_iter)
        except NotImplementedError as exc:
            raise HTTPException(status_code=501, detail=str(exc)) from exc

        anchor: dict[str, Any] = {
            "symbol": norm_sym,
            "timeframe": tf,
            "bar_time": bars[-1]["time"] if bars else "",
            "snapshot_id": first_packet["data"].get("snapshot_id", ""),
        }
        if thread_id:
            append_thread_message(
                active_db,
                thread_id,
                role="user",
                content=user_query.strip() or f"把 {norm_sym} 近三个月走势分三步边讲边画给我",
                anchor=anchor,
                suggested_title=f"🎨 {norm_sym.replace('US:', '')} 走势结构边说边画",
            )

        def _sse_gen() -> Iterator[str]:
            collected: list[str] = []
            replay_meta: dict[str, Any] = dict(anchor)
            yield format_sse_event(first_packet["event"], first_packet["data"])
            for packet in event_iter:
                if packet["event"] == "replay_plan":
                    replay_meta["replay_steps"] = packet["data"].get("steps", [])
                    replay_meta["snapshot_id"] = packet["data"].get("snapshot_id", "")
                elif packet["event"] == "token":
                    collected.append(packet["data"].get("text", ""))
                yield format_sse_event(packet["event"], packet["data"])
            if thread_id and collected:
                append_thread_message(
                    active_db,
                    thread_id,
                    role="assistant",
                    content="".join(collected),
                    anchor=replay_meta,
                )

        return StreamingResponse(
            _sse_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/canvas/caliper")
    def api_get_structure_caliper(
        symbol: str = Query(default="US:NVDA", description="股票代码或简称"),
        tf: str = Query(default="1D", description="周期 1D/1W/1M/1Q"),
        lookback: int = Query(default=68, ge=15, le=251),
    ) -> dict[str, Any]:
        """Stage 03 · Step 3.1 核验接口：返回 Python 提取的波峰波谷、缺口带与 MM 等距尺坐标."""
        norm_sym, bars = _load_resampled_bars(symbol, tf)
        try:
            caliper = build_structure_caliper(norm_sym, bars, lookback=lookback)
        except NotImplementedError as exc:
            raise HTTPException(status_code=501, detail=str(exc)) from exc
        return {"symbol": norm_sym, "timeframe": tf, "caliper": caliper}

    @app.post("/api/agent/replay-stream")
    @app.post("/api/chat/stream")
    def api_agent_replay_stream(req: StructureReplayRequest) -> StreamingResponse:
        """Stage 03 · Step 3.2：Agent 2.0 多轮 ReAct + 5 把几何画笔『边说边画』SSE 接口."""
        norm_sym, bars = _load_resampled_bars(req.symbol, req.timeframe)
        return _build_replay_streaming_response(
            norm_sym=norm_sym,
            tf=req.timeframe,
            bars=bars,
            user_query=req.message,
            sheet_id=req.sheet_id,
            thread_id=req.thread_id,
            lookback=req.lookback,
        )

    @app.post("/api/canvas/fork-trendline")
    def api_fork_trendline(req: TrendlineForkRequest) -> dict[str, Any]:
        """Stage 03 · Step 3.3：拖拽趋势线锚点另存为灰色虚线（0 Token）+ 计算破位分歧日 + 更新时间胶囊快照."""
        norm_sym, bars = _load_resampled_bars(req.symbol, req.timeframe)
        bar_by_time = {str(b["time"]): b for b in bars}

        p1 = dict(req.new_p1 or req.ai_line.get("p1") or {})
        raw_p2 = dict(req.new_p2)
        t2 = str(raw_p2.get("time") or "")
        p2_price = round(float(raw_p2.get("price") or 0.0), 2)
        if t2 in bar_by_time and raw_p2.get("snap_to_wick", True):
            b2 = bar_by_time[t2]
            lo2, hi2 = float(b2["low"]), float(b2["high"])
            p2_price = round(lo2 if abs(p2_price - lo2) <= abs(p2_price - hi2) else hi2, 2)
        p2 = {"time": t2, "price": p2_price}
        if p1.get("time", "") > p2["time"]:
            p1, p2 = p2, p1

        ai_id = str(req.ai_line.get("id") or "tl_support_01")
        user_line = {
            "id": f"{ai_id}_user_fork",
            "parent_id": ai_id,
            "type": "trendline",
            "tool": "draw_trendline",
            "p1": p1,
            "p2": p2,
            "extend_right": True,
            "style": "dashed",
            "color": "#94a3b8",
            "label": f"我的主观参考线 ({p2['time'][5:]} ${p2['price']})",
            "is_user_fork": True,
            "step_index": int(req.ai_line.get("step_index") or 2),
        }

        orig_p2 = req.ai_line.get("p2") or {}
        orig_price2 = float(orig_p2.get("price") or p2_price)
        if p2_price < orig_price2:
            slope_note = (
                f"你将第二个锚点挪到了 `{p2['time']}` 针尖 `${p2_price:.2f}`"
                f"（低于原锚点 `${orig_price2:.2f}`），因此你的灰色虚线斜率更平缓、容错缓冲更大。"
            )
        elif p2_price > orig_price2:
            slope_note = (
                f"你将第二个锚点上移到了 `{p2['time']}` 针尖 `${p2_price:.2f}`"
                f"（高于原锚点 `${orig_price2:.2f}`），因此你的灰色虚线斜率更陡峭、破位预警更敏感。"
            )
        else:
            slope_note = f"第二个锚点保持在 `{p2['time']}` `${p2_price:.2f}`，两条趋势线斜率一致。"

        step_pending_hint = ""
        try:
            divergence = find_trendline_divergence(bars, req.ai_line, user_line)
        except NotImplementedError as exc:
            divergence = None
            step_pending_hint = str(exc)

        existing_snap = get_canvas_snapshot(active_db, req.snapshot_id) if req.snapshot_id else None
        ai_drawings = req.ai_drawings or (existing_snap["ai_drawings"] if existing_snap else [req.ai_line])
        as_of_time = (
            existing_snap["as_of_bar_time"]
            if existing_snap
            else (bars[-1]["time"] if bars else "")
        )
        snapshot = save_canvas_snapshot(
            db_path=active_db,
            symbol=norm_sym,
            timeframe=req.timeframe,
            as_of_bar_time=as_of_time,
            ai_drawings=ai_drawings,
            user_fork_drawings=[user_line],
            divergence=divergence,
            sheet_id=req.sheet_id,
            thread_id=req.thread_id,
            snapshot_id=req.snapshot_id or None,
        )

        return {
            "ok": True,
            "zero_token": True,
            "user_line": user_line,
            "slope_note": slope_note,
            "divergence": divergence,
            "step_pending_hint": step_pending_hint,
            "snapshot": snapshot,
        }

    @app.get("/api/canvas/snapshots")
    def api_list_snapshots(
        symbol: str = Query(default="", description="按标的过滤"),
    ) -> dict[str, Any]:
        norm_sym, _ = normalize_symbol(symbol) if symbol else ("", "")
        return {"snapshots": list_canvas_snapshots(active_db, symbol=norm_sym or None)}

    @app.get("/api/canvas/snapshots/{snapshot_id}")
    def api_get_snapshot(snapshot_id: str) -> dict[str, Any]:
        snap = get_canvas_snapshot(active_db, snapshot_id)
        if not snap:
            raise HTTPException(status_code=404, detail="未找到该时间胶囊快照")
        return {"snapshot": snap}

    @app.post("/api/agent/chat-stream")
    def followup_chat_stream(req: ChatFollowupRequest) -> StreamingResponse:
        """在当前工作表的物理隔离会话内进行多轮自由追问（支持边说边画结构复盘、图片/音视频附件与 @表名 跨表对比）."""
        norm_sym, _ = normalize_symbol(req.symbol)
        if not req.attachments and is_structure_replay_intent(req.message):
            _, bars = _load_resampled_bars(norm_sym, req.timeframe)
            return _build_replay_streaming_response(
                norm_sym=norm_sym,
                tf=req.timeframe,
                bars=bars,
                user_query=req.message,
                sheet_id=req.sheet_id,
                thread_id=req.thread_id,
            )

        isolated_hist, bridged = build_isolated_context_messages(
            active_db,
            thread_id=req.thread_id,
            expected_symbol=norm_sym,
            user_query=req.message,
        )
        anchor = {
            "symbol": norm_sym,
            "timeframe": req.timeframe,
            "bar_time": req.selected_pin.get("bar_time", "") if req.selected_pin else "",
            "pin_id": req.selected_pin.get("id", "") if req.selected_pin else "",
        }
        att_names = [str(a.get("name") or "附件") for a in req.attachments if a.get("data_url")]
        att_prefix = f"[📎 {', '.join(att_names)}] " if att_names else ""
        persisted_msg = f"{att_prefix}{req.message}".strip() or "[📎 上传多模态附件]"
        append_thread_message(
            active_db,
            req.thread_id,
            role="user",
            content=persisted_msg,
            anchor=anchor,
            suggested_title=(req.message.strip() or f"附件解读: {att_names[0]}" if att_names else "新对话")[:22],
        )

        llm_cfg = load_llm_config(active_db, include_raw_key=True)
        event_iter = stream_isolated_followup(
            symbol=norm_sym,
            timeframe=req.timeframe,
            sheet_name=req.sheet_name,
            user_query=req.message,
            isolated_history=isolated_hist,
            bridged_sheets=bridged,
            selected_pin=req.selected_pin,
            llm_cfg=llm_cfg,
            attachments=req.attachments,
            transport=llm_transport,
        )

        def _sse_generator() -> Iterator[str]:
            collected: list[str] = []
            for packet in event_iter:
                if packet["event"] == "token":
                    collected.append(packet["data"].get("text", ""))
                yield format_sse_event(packet["event"], packet["data"])
            if collected:
                append_thread_message(
                    active_db,
                    req.thread_id,
                    role="assistant",
                    content="".join(collected),
                    anchor=anchor,
                )

        return StreamingResponse(
            _sse_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app


app = create_app()
