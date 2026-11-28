"""Stage 01 · 第 4 站：FastAPI 后端服务入口 (串联取数 -> SQLite 存储校验 -> 多周期重采样 -> 网页渲染).

启动方式（在项目根目录激活 .venv 后）：
    uvicorn app.server:app --reload --app-dir src
然后浏览器打开：
    http://127.0.0.1:8000
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse

from engine.resampler import SUPPORTED_TIMEFRAMES, resample_bars
from providers.us_equity import fetch_daily_bars, normalize_symbol
from storage.bars_store import (
    find_missing_weekdays,
    load_stored_daily_bars,
    save_daily_bars,
)

DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "market_bars.sqlite3"
STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"


def create_app(db_path: Path | None = None) -> FastAPI:
    """创建 FastAPI 应用实例（支持测试时传入临时数据库路径隔离环境）."""
    active_db = db_path or DEFAULT_DB_PATH
    app = FastAPI(title="Visualize_Stock Stage 01 API", version="0.1.0")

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
        """点击网页『日线 / 周线 / 月线 / 季线』按钮时触发：读库 -> 实时聚合 -> 返回 K 线与溯源明细."""
        if tf not in SUPPORTED_TIMEFRAMES:
            raise HTTPException(status_code=400, detail=f"不支持的周期 {tf}，仅支持 {SUPPORTED_TIMEFRAMES}")

        norm_sym, _ = normalize_symbol(symbol)
        daily_bars = load_stored_daily_bars(active_db, norm_sym)
        if not daily_bars:
            seeded = fetch_daily_bars(norm_sym, prefer_offline=True)
            save_daily_bars(active_db, norm_sym, seeded)
            daily_bars = load_stored_daily_bars(active_db, norm_sym)

        # -----------------------------------------------------------------
        # 🌱 Step 1.4 温柔填空（仅需写约 4 行代码，把后端最后一棒接通到网页！）
        #
        # 🔗 全链路位置：
        #   • 谁触发我：你在浏览器点击『日线 / 周线 / 月线 / 季线』或切换『AAPL』按钮；
        #   • 上面 5 行已经帮你从 SQLite 数据库拿到了干净的权威日线列表 daily_bars；
        #   • 你只需做两件事：
        #     1) 调用你写的重采样函数：bars = resample_bars(daily_bars, tf)
        #     2) 调用缺口体检函数：missing_days = find_missing_weekdays(daily_bars)
        #     然后删掉下面这行 NotImplementedError，让最底下的 return {...} 把 JSON 发给浏览器！
        # -----------------------------------------------------------------
        raise NotImplementedError("请完成 Step 1.4：在 server.py 中调用 resample_bars 与 find_missing_weekdays")

        return {
            "symbol": norm_sym,
            "timeframe": tf,
            "daily_count": len(daily_bars),
            "bar_count": len(bars),
            "missing_days": missing_days,
            "unfinished_tail": tf in ("1W", "1M", "1Q"),
            "bars": bars,
        }

    return app


app = create_app()
