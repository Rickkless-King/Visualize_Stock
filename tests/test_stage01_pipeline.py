"""Stage 01 全链路闯关与集成测试 (按 Step 1.2 -> Step 1.3 -> Step 1.4 顺序验收)."""

from pathlib import Path

from fastapi.testclient import TestClient

from app.server import create_app
from engine.resampler import load_daily_csv, resample_bars
from providers.us_equity import fetch_daily_bars, normalize_symbol
from storage.bars_store import (
    find_missing_weekdays,
    load_stored_daily_bars,
    save_daily_bars,
)

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "data" / "sample"


# =====================================================================
# Step 1.2 验收：SQLite 重复导入不翻倍 + 区分正常休市与真漏采缺口
# =====================================================================
def test_step1_2_sqlite_idempotent_save_and_gap_check(tmp_path: Path) -> None:
    db_file = tmp_path / "test_bars.sqlite3"
    nvda_bars = fetch_daily_bars("nvda", sample_dir=SAMPLE_DIR, prefer_offline=True)
    assert len(nvda_bars) == 251

    # 连续导入两次同一批 NVDA 日线，库内记录数必须死死保持 251 条，绝不翻倍成 502 条！
    count_first = save_daily_bars(db_file, "US:NVDA", nvda_bars)
    count_second = save_daily_bars(db_file, "US:NVDA", nvda_bars)
    assert count_first == 251
    assert count_second == 251

    stored = load_stored_daily_bars(db_file, "US:NVDA")
    assert len(stored) == 251
    # 完整样例中虽含感恩节、圣诞、元旦、马丁路德金日休市，但均属正常法定假日，漏采缺口应为 0
    assert find_missing_weekdays(stored) == []

    # 故意抽掉普通周三 '2026-01-21' 模拟漏采，体检函数必须精准抓出这一天！
    broken = [b for b in stored if b["time"] != "2026-01-21"]
    assert find_missing_weekdays(broken) == ["2026-01-21"]


# =====================================================================
# Step 1.3 验收：重采样携带底层构成日线明细 (source_days / bar_count) 与季线 1Q
# =====================================================================
def test_step1_3_resampler_tracks_constituent_days_and_quarter() -> None:
    nvda_daily = load_daily_csv(SAMPLE_DIR / "nvda_daily.csv")
    weekly = resample_bars(nvda_daily, "1W")
    quarterly = resample_bars(nvda_daily, "1Q")

    # 第一根感恩节短周（2025-11-26 与 2025-11-28）必须清晰记录由哪 2 个交易日合成
    first_week = weekly[0]
    assert first_week["bar_count"] == 2
    assert first_week["source_days"] == ["2025-11-26", "2025-11-28"]

    # 自然季线 1Q 成交量守恒验证
    assert len(quarterly) >= 4
    assert sum(b["volume"] for b in quarterly) == sum(b["volume"] for b in nvda_daily)


# =====================================================================
# Step 1.4 验收：FastAPI 端到端接口打通 NVDA 与第 2 只股票 AAPL
# =====================================================================
def test_step1_4_fastapi_end_to_end_nvda_and_aapl(tmp_path: Path) -> None:
    db_file = tmp_path / "e2e.sqlite3"
    client = TestClient(create_app(db_path=db_file))

    # 1) 访问首页 HTML 正常返回
    home = client.get("/")
    assert home.status_code == 200
    assert "Visualize_Stock" in home.text

    # 2) 请求 NVDA 周线，自动完成冷启动入库 + 实时周线聚合
    resp_nvda = client.get("/api/bars", params={"symbol": "US:NVDA", "tf": "1W"})
    assert resp_nvda.status_code == 200
    body = resp_nvda.json()
    assert body["symbol"] == "US:NVDA"
    assert body["daily_count"] == 251
    assert body["missing_days"] == []
    assert body["bars"][0]["source_days"] == ["2025-11-26", "2025-11-28"]

    # 3) 点击『重新导入』按钮触发 POST /api/sync/US:NVDA，验证重复同步后条数仍为 251
    sync_resp = client.post("/api/sync/US:NVDA")
    assert sync_resp.status_code == 200
    assert sync_resp.json()["stored_count"] == 251

    # 4) 零改动切换第 2 只股票 AAPL 月线与季线，验证低边际成本复用！
    norm_sym, _ = normalize_symbol("aapl")
    assert norm_sym == "US:AAPL"
    resp_aapl = client.get("/api/bars", params={"symbol": "AAPL", "tf": "1M"})
    assert resp_aapl.status_code == 200
    aapl_body = resp_aapl.json()
    assert aapl_body["symbol"] == "US:AAPL"
    assert aapl_body["daily_count"] == 251
    assert 12 <= aapl_body["bar_count"] <= 13
