"""Stage 02 ~ Stage 03 · FastAPI 后端服务入口 (取数防重 -> 多周期重采样 -> 图钉/未来催化 -> Agent 1.0 归因 & Agent 2.0 ReAct 边说边画).

启动方式（在项目根目录激活 .venv 后）：
    uvicorn app.server:app --reload --app-dir src
然后浏览器打开：
    http://127.0.0.1:8000
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import threading
import time
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel
from app.auth_context import (
    SESSION_COOKIE_NAME,
    authenticate_user,
    claim_guest_data,
    create_session_token,
    current_principal,
    get_current_user_id,
    register_user,
)
from app.public_guard import install_public_guard, with_public_request_config

from agent.catalyst_curator import (
    get_cached_symbol_catalysts,
    refresh_symbol_catalysts,
)
from agent.orchestrator import (
    is_structure_replay_intent,
    stream_desk_copilot,
    stream_price_action_replay,
)
from engine.pin_detector import (
    build_all_pins,
    build_future_horizon,
    compute_volume_band_series,
)
from engine.resampler import SUPPORTED_TIMEFRAMES, resample_bars
from engine.risk_calc import evaluate_interactive_risk_lines
from engine.series_aligner import build_normalized_overlays
from engine.structure_detector import (
    build_structure_caliper,
    find_trendline_divergence,
)
from providers.crypto_market import fetch_okx_intraday_series
from providers.llm_gateway import (
    format_sse_event,
    stream_pin_attribution,
)
from providers.market_feed import (
    _split_closed_and_active_day,
    get_batch_quotes,
    get_chart_feed,
    load_authoritative_daily_bars,
    should_use_live_feed,
)
from providers.quote_hub import get_hub
from providers.us_equity import (
    NY_TZ,
    fetch_daily_bars,
    fetch_us_intraday_and_quote,
    get_asset_profile,
    get_corporate_events,
    get_symbol_meta,
    normalize_symbol,
    search_symbols,
)
from storage.bars_store import (
    find_missing_weekdays,
    load_stored_daily_bars,
    save_daily_bars,
)
from storage.cloud_workspace import guest_storage
from storage.market_lake import (
    audit_strategy_across_lake,
    execute_readonly_semantic_sql,
    screen_lake_universe,
    sync_lake_from_sqlite,
)
from storage.secret_vault import (
    PROVIDER_PRESETS,
    load_llm_config,
    save_llm_config,
)
from storage.snapshot_store import (
    get_canvas_snapshot,
    get_latest_snapshot_for_thread,
    list_canvas_snapshots,
    save_canvas_snapshot,
)
from storage.workspace_store import (
    append_thread_message,
    build_isolated_context_messages,
    create_new_thread,
    delete_sheet,
    delete_thread,
    ensure_default_sheets,
    get_thread_detail,
    list_threads,
    prune_threads,
    rename_thread,
    save_sheet,
)

ensure_default_sheets = guest_storage(ensure_default_sheets)
save_sheet = guest_storage(save_sheet)
delete_sheet = guest_storage(delete_sheet)
create_new_thread = guest_storage(create_new_thread)
rename_thread = guest_storage(rename_thread)
delete_thread = guest_storage(delete_thread)
prune_threads = guest_storage(prune_threads)
append_thread_message = guest_storage(append_thread_message)
get_thread_detail = guest_storage(get_thread_detail)
list_threads = guest_storage(list_threads)
build_isolated_context_messages = guest_storage(build_isolated_context_messages)

save_canvas_snapshot = guest_storage(save_canvas_snapshot)
get_canvas_snapshot = guest_storage(get_canvas_snapshot)
list_canvas_snapshots = guest_storage(list_canvas_snapshots)
get_latest_snapshot_for_thread = guest_storage(get_latest_snapshot_for_thread)
get_cached_symbol_catalysts = guest_storage(get_cached_symbol_catalysts)
refresh_symbol_catalysts = guest_storage(refresh_symbol_catalysts)

_DERIVED_CACHE_LOCK = threading.Lock()
_DERIVED_BARS_CACHE: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
_INTRADAY_RESP_LOCK = threading.Lock()
_INTRADAY_RESP_CACHE: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()


class CatalystRefreshRequest(BaseModel):
    symbol: str = "US:NVDA"
    timeframe: str = "1D"
    force: bool = False


class AuthRegisterRequest(BaseModel):
    email: str
    password: str
    display_name: str = ""


class AuthLoginRequest(BaseModel):
    email: str
    password: str


class LakeQueryRequest(BaseModel):
    sql: str = ""
    max_rows: int = 120
    mode: str = "sql"
    short_win: int = 5
    long_win: int = 20
    lookback_days: int = 120

DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "market_bars.sqlite3"
load_llm_config = with_public_request_config(load_llm_config)
STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_INDEX = STATIC_DIR / "index.html"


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
    workspace_context: dict[str, Any] | None = None
    action_deltas: list[dict[str, Any]] = []


class ThreadPruneRequest(BaseModel):
    sheet_id: str = ""
    symbol: str = ""
    mode: str = "empty_only"


class RiskEvaluateRequest(BaseModel):
    symbol: str = "US:NVDA"
    timeframe: str = "1D"
    entry_price: float
    stop_price: float
    target_price: float
    account_equity: float = 100000.0
    max_risk_pct: float = 0.02
    min_rr: float = 2.0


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
    app = FastAPI(title="Visualize_Stock Desk 2.0 API", version="2.0.0")
    install_public_guard(app)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/api/market/intraday")
    def api_market_intraday(symbol: str = Query(default="US:NVDA")) -> dict[str, Any]:
        """分时视图数据源：当前活跃交易周期 5 分钟点位 + QuoteHub 在途尾价（3s 缓存 + 24h 防回绕截断）."""
        norm_sym, ticker = normalize_symbol(symbol)
        now_mono = time.monotonic()
        with _INTRADAY_RESP_LOCK:
            cached = _INTRADAY_RESP_CACHE.get(norm_sym)
            if cached and (now_mono - cached[0]) < 3.0:
                _INTRADAY_RESP_CACHE.move_to_end(norm_sym)
                return dict(cached[1])

        if norm_sym.startswith("OKX:"):
            okx_data = fetch_okx_intraday_series(norm_sym)
            res_okx = {
                "symbol": norm_sym,
                "points": okx_data.get("intraday_points") or [],
                "prev_close": okx_data.get("prev_close"),
                "last_price": okx_data.get("last_price"),
                "session_now": okx_data.get("session_now", "crypto_24x7"),
                "source": okx_data.get("source", "okx_5m"),
                "updated_at": okx_data.get("updated_at"),
            }
            with _INTRADAY_RESP_LOCK:
                _INTRADAY_RESP_CACHE[norm_sym] = (now_mono, res_okx)
                while len(_INTRADAY_RESP_CACHE) > 64:
                    _INTRADAY_RESP_CACHE.popitem(last=False)
            return dict(res_okx)

        data = fetch_us_intraday_and_quote(ticker)
        try:
            _, daily_bars, _, _ = load_authoritative_daily_bars(active_db, norm_sym, live=True)
            closed, _hint = _split_closed_and_active_day(daily_bars, norm_sym, True)
            if closed:
                data["prev_close"] = round(float(closed[-1]["close"]), 2)
        except Exception:
            pass

        raw_points = [
            {"ts": int(p["ts"]), "price": float(p["price"])}
            for p in (data.get("intraday_points") or [])
            if p.get("ts") and p.get("price")
        ]

        # 计算美东 23/5 当前活跃周期起点 (04:00 ET)，防止跨 48h 历史 tick 导致分时 x 轴折返叠线
        anchor_ts = raw_points[-1]["ts"] if raw_points else int(time.time())
        anchor_et = datetime.fromtimestamp(anchor_ts, tz=NY_TZ)
        if anchor_et.hour < 4:
            cycle_start_et = (anchor_et - timedelta(days=1)).replace(hour=4, minute=0, second=0, microsecond=0)
        else:
            cycle_start_et = anchor_et.replace(hour=4, minute=0, second=0, microsecond=0)
        cycle_start_ts = max(int(cycle_start_et.timestamp()), anchor_ts - 23 * 3600)

        points = [p for p in raw_points if p["ts"] >= cycle_start_ts]
        try:
            from storage.tick_store import load_series

            recorded = load_series(norm_sym, since=cycle_start_ts)
            if recorded:
                merged = {int(q["ts"]): float(q["price"]) for q in points}
                for q in recorded:
                    q_ts = int(q["ts"])
                    if q_ts >= cycle_start_ts:
                        merged.setdefault(q_ts, float(q["price"]))
                points = [{"ts": ts, "price": merged[ts]} for ts in sorted(merged)]
        except Exception:
            pass

        hub_q = get_hub().peek(ticker)
        if hub_q and hub_q.get("last_price"):
            data["last_price"] = round(float(hub_q["last_price"]), 4)
            tail_ts = int(hub_q.get("fetched_at") or time.time())
            if not points or tail_ts > points[-1]["ts"]:
                points.append({"ts": tail_ts, "price": float(hub_q["last_price"])})

        res = {
            "symbol": norm_sym,
            "points": points,
            "prev_close": data.get("prev_close"),
            "last_price": data.get("last_price"),
            "session_now": data.get("session_now"),
            "source": data.get("source"),
            "updated_at": data.get("updated_at"),
        }
        with _INTRADAY_RESP_LOCK:
            _INTRADAY_RESP_CACHE[norm_sym] = (now_mono, res)
            while len(_INTRADAY_RESP_CACHE) > 64:
                _INTRADAY_RESP_CACHE.popitem(last=False)
        return dict(res)

    @app.get("/api/market/tick-stats")
    async def api_tick_stats() -> dict[str, Any]:
        """自记录夜盘数据的落库情况（行数、覆盖标的、时间跨度）."""
        from storage.tick_store import stats as tick_stats

        return tick_stats()

    @app.get("/api/market/stream")
    async def api_market_stream(request: Request, symbols: str = Query(default="")) -> StreamingResponse:
        """事件驱动 SSE 推送：O(1) 增量环形帧零唤醒广播，支持 1,000+ 并发订阅者."""
        hub = get_hub()
        wanted = [s.upper().removeprefix("US:").strip() for s in symbols.split(",") if s.strip()]
        if wanted:
            hub.ensure(t for t in wanted if not t.startswith("OKX"))
        wanted_set = set(wanted) if wanted else None

        async def _gen():
            loop = asyncio.get_running_loop()
            ev = hub.subscribe(loop)
            last_ver = -1
            try:
                while True:
                    if await request.is_disconnected():
                        return
                    ver, delta, frame = hub.delta_since(last_ver, wanted_set)
                    if delta is not None:
                        last_ver = ver
                        if frame is not None and wanted_set is None:
                            yield frame.decode("utf-8")
                        else:
                            yield f"event: ticks\ndata: {json.dumps({'v': ver, 'ticks': delta}, ensure_ascii=False)}\n\n"
                        continue
                    ev.clear()
                    # 防丢失唤醒二次复核
                    if hub.version() != last_ver:
                        continue
                    try:
                        await asyncio.wait_for(ev.wait(), timeout=15.0)
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                hub.unsubscribe(loop, ev)

        return StreamingResponse(
            _gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
        )

    @app.get("/api/market/ticks")
    async def api_market_ticks(symbols: str = Query(default="", description="逗号分隔标的，留空返回整个观察池")) -> dict[str, Any]:
        """纯内存报价快照：不触发任何上游请求，微秒级返回."""
        hub = get_hub()
        raw = [s.strip() for s in symbols.split(",") if s.strip()]
        if raw:
            tickers = [s.upper().removeprefix("US:").strip() for s in raw]
            hub.ensure(t for t in tickers if not t.startswith("OKX"))
            data = hub.peek_many(tickers)
        else:
            data = hub.snapshot()
        return {"ticks": data, "stats": hub.stats()}

    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(STATIC_INDEX)

    @app.post("/api/sync/{symbol}")
    def sync_symbol(symbol: str, force: bool = Query(default=False)) -> dict[str, Any]:
        """点击网页『重新导入并防重体检』时触发：实时刷新或离线防重存库并核验缺口."""
        norm_sym, _ = normalize_symbol(symbol)
        if os.getenv("MARKET_BUCKET"):
            _, bars, _, _ = load_authoritative_daily_bars(active_db, norm_sym, live=False)
            return {"symbol": norm_sym, "imported_batch_size": 0, "stored_count": len(bars), "missing_days": []}
        live_mode = should_use_live_feed(True if force else None)
        if not live_mode:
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
        _, stored_bars, source, is_fallback = load_authoritative_daily_bars(
            active_db, norm_sym, live=True, force_refresh=True
        )
        missing_days = [] if norm_sym.startswith("OKX:") else find_missing_weekdays(stored_bars)
        return {
            "symbol": norm_sym,
            "imported_batch_size": len(stored_bars),
            "stored_count": len(stored_bars),
            "missing_days": missing_days,
            "data_source": source,
            "is_offline_fallback": is_fallback,
        }

    @app.get("/api/symbols/search")
    async def api_search_symbols(q: str = Query(default="", description="代码/中文简称/英文公司名")) -> dict[str, Any]:
        """支持 NVDA / 英伟达 / BTC-USDT / 比特币 跨市场搜索补全（覆盖 85+ 全目录）."""
        return {"items": search_symbols(q, limit=12)}

    @app.get("/api/bars")
    def get_bars(
        symbol: str = Query(default="US:NVDA", description="股票代码或中英文简称"),
        tf: str = Query(default="1D", description="目标周期：1D / 1W / 1M / 1Q"),
        live: bool | None = Query(default=None, description="显式控制是否拉取实时行情"),
    ) -> dict[str, Any]:
        """加载已收盘权威 K 线 + 盘中呼吸折线实时状态 + 图钉/量能带/未来催化."""
        if tf not in SUPPORTED_TIMEFRAMES:
            raise HTTPException(status_code=400, detail=f"不支持的周期 {tf}，仅支持 {SUPPORTED_TIMEFRAMES}")

        try:
            feed = get_chart_feed(active_db, symbol, timeframe=tf, live=live)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=404, detail=f"未找到标的 '{symbol}' 的行情数据：{exc}") from exc

        norm_sym = feed["symbol"]
        daily_bars = feed["daily_bars"]
        bars = feed["bars"]
        if not daily_bars or not bars:
            raise HTTPException(status_code=404, detail=f"标的 '{symbol}' 暂无日线数据")

        is_crypto = norm_sym.startswith("OKX:")
        live_enabled = should_use_live_feed(live)
        last_b = daily_bars[-1]
        cache_sig = (norm_sym, tf, len(daily_bars), str(last_b["time"]), float(last_b["close"]))

        with _DERIVED_CACHE_LOCK:
            derived = _DERIVED_BARS_CACHE.get(cache_sig)
            if derived is not None:
                _DERIVED_BARS_CACHE.move_to_end(cache_sig)

        if derived is None:
            missing_days = [] if is_crypto else find_missing_weekdays(daily_bars)
            events = (
                {"earnings": [], "splits": [], "dividends": [], "news": [], "future_catalysts": []}
                if is_crypto
                else get_corporate_events(norm_sym)
            )
            volume_band = compute_volume_band_series(bars)
            pins = [] if is_crypto else build_all_pins(norm_sym, bars, events, band_report=volume_band)
            derived = {
                "missing_days": missing_days,
                "events": events,
                "pins": pins,
                "volume_band": volume_band,
                "default_pin_count": sum(1 for p in pins if p["default_visible"]),
            }
            with _DERIVED_CACHE_LOCK:
                _DERIVED_BARS_CACHE[cache_sig] = derived
                if len(_DERIVED_BARS_CACHE) > 64:
                    _DERIVED_BARS_CACHE.popitem(last=False)

        events = dict(derived["events"])
        catalyst_source = "deterministic_sample"
        if live_enabled:
            cached_cat = get_cached_symbol_catalysts(active_db, norm_sym, anchor_date=str(bars[-1]["time"]))
            if cached_cat and cached_cat.get("events"):
                events["future_catalysts"] = cached_cat["events"]
                catalyst_source = cached_cat.get("source_mode", "cached_curator")
            else:
                fresh_cat = refresh_symbol_catalysts(
                    active_db,
                    norm_sym,
                    bars,
                    timeframe=tf,
                    llm_cfg=None,
                    allow_network=False,
                )
                events["future_catalysts"] = [
                    {
                        "date": ev["raw_timestamp"],
                        "category": ev["category"],
                        "confidence": ev["confidence"],
                        "curation_track": ev["curation_track"],
                        "title": ev["title"],
                        "summary": ev["summary"],
                        "source_url": (ev.get("facts") or {}).get("source_url", ""),
                        "evidence_quote": (ev.get("facts") or {}).get("evidence_quote", ""),
                    }
                    for ev in (fresh_cat["future_horizon"].get("events") or [])
                ]
                catalyst_source = fresh_cat.get("source_mode", "local_domain_curator")

        vis_slots_by_tf = {"1D": 24, "1W": 14, "1M": 6, "1Q": 4}
        future_horizon = build_future_horizon(
            norm_sym,
            bars,
            events,
            horizon_slots=24,
            visual_slots=vis_slots_by_tf.get(tf, 12),
        )
        future_horizon["source_mode"] = catalyst_source

        return {
            "symbol": norm_sym,
            "symbol_meta": feed["symbol_meta"],
            "asset_profile": feed["asset_profile"],
            "timeframe": tf,
            "daily_count": len(daily_bars),
            "bar_count": len(bars),
            "missing_days": derived["missing_days"],
            "unfinished_tail": tf in ("1W", "1M", "1Q") or bool(feed["live_session"].get("is_trading")),
            "as_of": last_b["time"],
            "volume_unit": feed["asset_profile"]["volume_unit"],
            "data_source": feed["data_source"],
            "is_offline_fallback": feed["is_offline_fallback"],
            "bars": bars,
            "pins": derived["pins"],
            "default_pin_count": derived["default_pin_count"],
            "volume_band": derived["volume_band"],
            "live_session": feed["live_session"],
            "future_horizon": future_horizon,
        }

    @app.get("/api/catalysts/{symbol}")
    def api_get_symbol_catalysts(
        symbol: str,
        tf: str = Query(default="1D"),
        force: bool = Query(default=False),
    ) -> dict[str, Any]:
        """读取或触发更新指定标的专属未来催化事件清单（严格过滤已过期日期，默认 0 Token）."""
        norm_sym, bars = _load_resampled_bars(symbol, tf)
        llm_cfg = load_llm_config(active_db, include_raw_key=True) if force else None
        return refresh_symbol_catalysts(
            active_db,
            norm_sym,
            bars,
            timeframe=tf,
            llm_cfg=llm_cfg,
            force=force,
            allow_network=should_use_live_feed(None),
            use_llm=bool(force),
            transport=llm_transport,
        )

    @app.post("/api/catalysts/refresh")
    def api_refresh_symbol_catalysts(req: CatalystRefreshRequest) -> dict[str, Any]:
        """手动点击刷新未来催化事件时间轴（仅 force=true 时可选调 LLM）."""
        norm_sym, bars = _load_resampled_bars(req.symbol, req.timeframe)
        llm_cfg = load_llm_config(active_db, include_raw_key=True) if req.force else None
        return refresh_symbol_catalysts(
            active_db,
            norm_sym,
            bars,
            timeframe=req.timeframe,
            llm_cfg=llm_cfg,
            force=req.force,
            allow_network=should_use_live_feed(None),
            use_llm=bool(req.force),
            transport=llm_transport,
        )

    @app.get("/api/market/feed")
    def api_market_feed(
        symbol: str = Query(default="US:NVDA"),
        tf: str = Query(default="1D"),
        compare: str = Query(default="", description="逗号分隔的对比标的，如 AMD,QQQ"),
        anchor_time: str = Query(default="", description="0% 归一化起点日期"),
        live: bool | None = Query(default=None),
    ) -> dict[str, Any]:
        """一站式返回主标的、盘中呼吸分时与同图 0% 归一化叠加对比数据."""
        primary = get_bars(symbol=symbol, tf=tf, live=live)
        compare_list = [x.strip() for x in compare.split(",") if x.strip()][:4]
        overlay_map: dict[str, list[dict[str, Any]]] = {}
        if compare_list:
            def _fetch_cmp(c_sym: str) -> tuple[str, list[dict[str, Any]]] | None:
                try:
                    c_feed = get_chart_feed(active_db, c_sym, timeframe=tf, live=live)
                    if c_feed["bars"]:
                        return c_feed["symbol"], c_feed["bars"]
                except Exception:
                    return None
                return None

            with ThreadPoolExecutor(max_workers=min(4, len(compare_list))) as pool:
                for res in pool.map(_fetch_cmp, compare_list):
                    if res:
                        overlay_map[res[0]] = res[1]
        normalized = (
            build_normalized_overlays(primary["symbol"], primary["bars"], overlay_map, anchor_time=anchor_time or None)
            if overlay_map
            else None
        )
        return {**primary, "compare_overlays": normalized}

    @app.get("/api/market/quotes")
    def api_market_quotes(
        symbols: str = Query(default="US:NVDA", description="逗号分隔标的列表"),
        live: bool | None = Query(default=None),
    ) -> dict[str, Any]:
        """供盘中呼吸光点与 4 宫格 5 秒定时刷新的轻量实时报价接口."""
        sym_list = [s.strip() for s in symbols.split(",") if s.strip()]
        return {"quotes": get_batch_quotes(active_db, sym_list, live=live)}

    @app.post("/api/canvas/evaluate-risk")
    def api_evaluate_risk(req: RiskEvaluateRequest) -> dict[str, Any]:
        """0 Token 毫秒级复算交互式入场/止损/止盈三线风控指标."""
        norm_sym, bars = _load_resampled_bars(req.symbol, req.timeframe)
        res = evaluate_interactive_risk_lines(
            bars=bars,
            entry_price=req.entry_price,
            stop_price=req.stop_price,
            target_price=req.target_price,
            account_equity=req.account_equity,
            max_risk_pct=req.max_risk_pct,
            min_rr=req.min_rr,
        )
        return {"symbol": norm_sym, "timeframe": req.timeframe, "evaluation": res}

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
        """在历史对话列表中重命名指定会话标题并持久化."""
        updated = rename_thread(active_db, thread_id, req.title)
        if not updated:
            raise HTTPException(status_code=404, detail="未找到该历史会话")
        return {"thread": updated}

    @app.delete("/api/agent/threads/{thread_id}")
    def api_delete_thread(thread_id: str) -> dict[str, Any]:
        """单条级联删除历史会话及其消息与画布快照；若正激活则无缝绑定新干净会话."""
        result = delete_thread(active_db, thread_id)
        if not result:
            raise HTTPException(status_code=404, detail="未找到该历史会话")
        return {**result, "sheets": ensure_default_sheets(active_db)}

    @app.post("/api/agent/threads/prune")
    def api_prune_threads(req: ThreadPruneRequest) -> dict[str, Any]:
        """一键清理 0 消息空会话或非激活历史会话."""
        res = prune_threads(active_db, sheet_id=req.sheet_id, symbol=req.symbol, mode=req.mode)
        return {**res, "sheets": ensure_default_sheets(active_db)}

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
        """供结构卡尺、边说边画与分歧计算复用的内部读库聚合助手."""
        if tf not in SUPPORTED_TIMEFRAMES:
            raise HTTPException(status_code=400, detail=f"不支持的周期 {tf}")
        norm_sym, _ = normalize_symbol(symbol)
        if not norm_sym:
            raise HTTPException(status_code=400, detail="请输入有效的股票代码或简称")
        _, daily_bars, _, _ = load_authoritative_daily_bars(active_db, norm_sym)
        if not daily_bars:
            raise HTTPException(status_code=404, detail=f"标的 '{symbol}' 暂无日线数据")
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
        """统一工作台智能体对话接口：自动注入画布语义状态包、8 把工作台工具 ReAct 决策与严格会话隔离."""
        norm_sym, _ = normalize_symbol(req.symbol)
        _, bars = _load_resampled_bars(norm_sym, req.timeframe)

        # 兼容 Stage 03 纯结构复盘专用测试路径（无附件、无拖线差量、且显式命中结构复盘关键词）
        if not req.attachments and not req.action_deltas and is_structure_replay_intent(req.message):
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

        ws_ctx = req.workspace_context or {}
        overlay_map: dict[str, list[dict[str, Any]]] = {}
        for ov_sym in (ws_ctx.get("compareSymbols") or [])[:4]:
            try:
                ov_norm, ov_bars = _load_resampled_bars(str(ov_sym), req.timeframe)
                overlay_map[ov_norm] = ov_bars
            except Exception:
                continue

        anchor = {
            "symbol": norm_sym,
            "timeframe": req.timeframe,
            "bar_time": req.selected_pin.get("bar_time", "") if req.selected_pin else (bars[-1]["time"] if bars else ""),
            "pin_id": req.selected_pin.get("id", "") if req.selected_pin else "",
        }
        att_names = [str(a.get("name") or "附件") for a in req.attachments if a.get("data_url")]
        att_prefix = f"[附件: {', '.join(att_names)}] " if att_names else ""
        persisted_msg = f"{att_prefix}{req.message}".strip() or "[上传多模态附件]"
        append_thread_message(
            active_db,
            req.thread_id,
            role="user",
            content=persisted_msg,
            anchor=anchor,
            suggested_title=(req.message.strip() or f"附件解读: {att_names[0]}" if att_names else "新对话")[:22],
        )

        def _overlay_summarizer(ov_syms: list[str]) -> list[dict[str, Any]]:
            ov_sub_map: dict[str, list[dict[str, Any]]] = {}
            for s_item in ov_syms[:4]:
                try:
                    n_s, b_s = _load_resampled_bars(s_item, req.timeframe)
                    ov_sub_map[n_s] = b_s
                except Exception:
                    continue
            if not ov_sub_map:
                return []
            aligned = build_normalized_overlays(norm_sym, bars[-68:], ov_sub_map)
            return [
                {
                    "symbol": ov["symbol"],
                    "period_return_pct": ov["period_return_pct"],
                    "alpha_vs_primary_pct": ov["alpha_vs_primary_pct"],
                    "corr_with_primary": ov["corr_with_primary"],
                }
                for ov in aligned.get("overlays", [])
            ]

        llm_cfg = load_llm_config(active_db, include_raw_key=True)
        event_iter = stream_desk_copilot(
            db_path=active_db,
            symbol=norm_sym,
            timeframe=req.timeframe,
            sheet_name=req.sheet_name,
            bars=bars,
            user_query=req.message,
            isolated_history=isolated_hist,
            bridged_sheets=bridged,
            llm_cfg=llm_cfg,
            live_session=ws_ctx.get("liveSession"),
            workspace_context=ws_ctx,
            overlay_bars_map=overlay_map or None,
            selected_pin=req.selected_pin,
            action_deltas=req.action_deltas,
            attachments=req.attachments,
            sheet_id=req.sheet_id,
            thread_id=req.thread_id,
            overlay_summarizer=_overlay_summarizer,
            transport=llm_transport,
        )

        def _sse_generator() -> Iterator[str]:
            collected: list[str] = []
            saved_drawings: list[dict[str, Any]] = []
            reply_anchor: dict[str, Any] = dict(anchor)
            for packet in event_iter:
                if packet["event"] == "canvas_action" and packet["data"].get("primitive"):
                    saved_drawings.append(packet["data"]["primitive"])
                elif packet["event"] == "replay_plan":
                    reply_anchor["replay_steps"] = packet["data"].get("steps", [])
                    reply_anchor["snapshot_id"] = packet["data"].get("snapshot_id", "")
                elif packet["event"] == "token":
                    collected.append(packet["data"].get("text", ""))
                yield format_sse_event(packet["event"], packet["data"])
            if saved_drawings:
                reply_anchor["aiDrawings"] = saved_drawings
            if collected:
                append_thread_message(
                    active_db,
                    req.thread_id,
                    role="assistant",
                    content="".join(collected),
                    anchor=reply_anchor,
                )

        return StreamingResponse(
            _sse_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ---------- Multi-Tenant Auth + BYOK Endpoints ----------
    @app.post("/api/auth/register")
    def api_auth_register(req: AuthRegisterRequest, request: Request, response: Response) -> dict[str, Any]:
        try:
            user = register_user(active_db, req.email, req.password, req.display_name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        cur = current_principal.get()
        migrated = {"migrated_sheets": 0, "migrated_threads": 0}
        if cur.auth_type == "guest" and cur.user_id.startswith("guest:"):
            migrated = claim_guest_data(active_db, cur.user_id, user["user_id"])
        token = create_session_token(user["user_id"], user["email"], user["display_name"])
        is_https = request.url.scheme == "https" or os.getenv("CLOUD_WORKSPACES") == "1"
        response.set_cookie(
            SESSION_COOKIE_NAME,
            token,
            httponly=True,
            secure=is_https,
            samesite="lax",
            path="/",
            max_age=30 * 86400,
        )
        return {"ok": True, "user": user, "token": token, **migrated}

    @app.post("/api/auth/login")
    def api_auth_login(req: AuthLoginRequest, request: Request, response: Response) -> dict[str, Any]:
        user = authenticate_user(active_db, req.email, req.password)
        if not user:
            raise HTTPException(status_code=401, detail="邮箱或密码错误")
        cur = current_principal.get()
        migrated = {"migrated_sheets": 0, "migrated_threads": 0}
        if cur.auth_type == "guest" and cur.user_id.startswith("guest:"):
            migrated = claim_guest_data(active_db, cur.user_id, user["user_id"])
        token = create_session_token(user["user_id"], user["email"], user["display_name"])
        is_https = request.url.scheme == "https" or os.getenv("CLOUD_WORKSPACES") == "1"
        response.set_cookie(
            SESSION_COOKIE_NAME,
            token,
            httponly=True,
            secure=is_https,
            samesite="lax",
            path="/",
            max_age=30 * 86400,
        )
        return {"ok": True, "user": user, "token": token, **migrated}

    @app.post("/api/auth/logout")
    def api_auth_logout(response: Response) -> dict[str, Any]:
        response.delete_cookie(SESSION_COOKIE_NAME, path="/")
        return {"ok": True}

    @app.get("/api/auth/me")
    def api_auth_me() -> dict[str, Any]:
        p = current_principal.get()
        return {
            "user_id": p.user_id,
            "auth_type": p.auth_type,
            "is_authenticated": p.is_authenticated,
            "email": p.email,
            "display_name": p.display_name,
        }

    # ---------- Lakebase OLAP Endpoints ----------
    @app.get("/api/screener/query")
    def api_screener_query(
        sector: str = Query(default=""),
        xlk_only: bool = Query(default=False),
        min_market_cap_b: float | None = Query(default=None),
        max_drawdown_pct: float | None = Query(default=None),
        min_return_pct: float | None = Query(default=None),
        lookback_days: int = Query(default=60),
        limit: int = Query(default=25),
    ) -> dict[str, Any]:
        """Lakebase OLAP：DuckDB 向量化全市场多维选股对比."""
        sync_lake_from_sqlite(active_db)
        return screen_lake_universe(
            sector=sector,
            xlk_only=xlk_only,
            min_market_cap_b=min_market_cap_b,
            max_drawdown_pct=max_drawdown_pct,
            min_return_pct=min_return_pct,
            lookback_days=lookback_days,
            limit=limit,
        )

    @app.post("/api/lake/query")
    def api_lake_query(req: LakeQueryRequest) -> dict[str, Any]:
        """Lakebase DataPilot 只读分析 SQL 与 TEMP 沙箱策略全市场审计."""
        sync_lake_from_sqlite(active_db)
        if req.mode == "strategy_audit":
            return audit_strategy_across_lake(
                short_win=req.short_win,
                long_win=req.long_win,
                lookback_days=req.lookback_days,
            )
        return execute_readonly_semantic_sql(req.sql, max_rows=req.max_rows)

    return app


app = create_app()
