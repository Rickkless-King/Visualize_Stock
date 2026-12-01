"""Stage 02 · FastAPI 后端服务入口 (串联取数 -> SQLite 防重 -> 重采样 -> E/S/D/! 图钉与量能带 -> 右侧真 Agent SSE 归因).

启动方式（在项目根目录激活 .venv 后）：
    uvicorn app.server:app --reload --app-dir src
然后浏览器打开：
    http://127.0.0.1:8000
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
import httpx
from pydantic import BaseModel

from engine.pin_detector import build_all_pins, compute_volume_band_series
from engine.resampler import SUPPORTED_TIMEFRAMES, resample_bars
from providers.llm_gateway import format_sse_event, stream_pin_attribution
from providers.us_equity import (
    fetch_daily_bars,
    get_corporate_events,
    normalize_symbol,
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

DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "market_bars.sqlite3"
STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"


class LLMConfigRequest(BaseModel):
    provider: str = "deepseek"
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    clear_key: bool = False


class PinExplainRequest(BaseModel):
    pin: dict[str, Any]


def create_app(
    db_path: Path | None = None,
    llm_transport: httpx.BaseTransport | None = None,
) -> FastAPI:
    """创建 FastAPI 应用实例（支持测试时注入临时数据库路径与模拟 HTTP 传输层）."""
    active_db = db_path or DEFAULT_DB_PATH
    app = FastAPI(title="Visualize_Stock Stage 02 API", version="0.2.0")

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

    @app.get("/api/bars")
    def get_bars(
        symbol: str = Query(default="US:NVDA", description="股票代码，如 US:NVDA 或 US:AAPL"),
        tf: str = Query(default="1D", description="目标周期：1D / 1W / 1M / 1Q"),
    ) -> dict[str, Any]:
        """点击网页周期或标的按钮时触发：读库 -> 实时聚合 -> 挂载 E/S/D/! 图钉与量能参考带."""
        if tf not in SUPPORTED_TIMEFRAMES:
            raise HTTPException(status_code=400, detail=f"不支持的周期 {tf}，仅支持 {SUPPORTED_TIMEFRAMES}")

        norm_sym, _ = normalize_symbol(symbol)
        daily_bars = load_stored_daily_bars(active_db, norm_sym)
        if not daily_bars:
            seeded = fetch_daily_bars(norm_sym, prefer_offline=True)
            save_daily_bars(active_db, norm_sym, seeded)
            daily_bars = load_stored_daily_bars(active_db, norm_sym)

        # 👇 完整保留你在 Stage 01 亲手写通的重采样与缺口体检代码
        bars=resample_bars(daily_bars,tf)
        missing_days=find_missing_weekdays(daily_bars)

        # -----------------------------------------------------------------
        # 🌱 Step 2.3 温柔填空（仅需写 4~5 行代码，把 E/S/D/! 图钉与量能带挂上真网页！）
        #
        # 🔗 全链路位置：
        #   • 谁触发我：浏览器加载画布、切换『日线/周线/月线/季线』或切换『NVDA / AAPL』按钮；
        #   • 上游已就绪：norm_sym（如 'US:NVDA'）与你刚重采样好的当前周期 bars 列表；
        #   • 下游交给谁：塞进下方 return 字典发给 index.html，自动渲染默认亮 E/S、按需亮 D/! 与 P10~P90 量能带！
        #
        # 🎬 两条真数据慢动作预期：
        #   • 当 tf='1D'：build_all_pins 返回 22 颗图钉（其中 E 财报 3 颗 + S 拆股 1 颗 default_visible=True，所以 default_pin_count=4）；
        #   • 当 tf='1W'：同一批公司事件无需改代码，自动顺延吸附到对应周 K 线的周五定格日上！
        #
        # ✍️ 温暖中文分步提示（把下面 3 行空壳默认值替换成这 4 行即可）：
        #   1) 取公司事件台账：events = get_corporate_events(norm_sym)
        #   2) 组装全部图钉：  pins = build_all_pins(norm_sym, bars, events)
        #   3) 算量能参考带：  volume_band = compute_volume_band_series(bars)
        #   4) 统计默认显隐数：default_pin_count = sum(1 for p in pins if p["default_visible"])
        # -----------------------------------------------------------------
        pins: list[dict[str, Any]] = []
        volume_band: dict[str, Any] = {}
        default_pin_count = 0

        return {
            "symbol": norm_sym,
            "timeframe": tf,
            "daily_count": len(daily_bars),
            "bar_count": len(bars),
            "missing_days": missing_days,
            "unfinished_tail": tf in ("1W", "1M", "1Q"),
            "bars": bars,
            "pins": pins,
            "default_pin_count": default_pin_count,
            "volume_band": volume_band,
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

    @app.post("/api/agent/pin-stream")
    def explain_pin_stream(req: PinExplainRequest) -> StreamingResponse:
        """点击左图任意 E/S/D/! 图钉时触发，以 SSE 流式把右侧 Agent 归因推给网页."""
        llm_cfg = load_llm_config(active_db, include_raw_key=True)
        event_iter = stream_pin_attribution(req.pin, llm_cfg, transport=llm_transport)

        # 提前拉取第 1 帧 trace：若 Step 2.4 尚未填写，能直接返回清晰可读的错误提示
        try:
            first_packet = next(event_iter)
        except NotImplementedError as exc:
            raise HTTPException(status_code=501, detail=str(exc)) from exc

        def _sse_generator() -> Iterator[str]:
            yield format_sse_event(first_packet["event"], first_packet["data"])
            for packet in event_iter:
                yield format_sse_event(packet["event"], packet["data"])

        return StreamingResponse(
            _sse_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app


app = create_app()
