"""Stage 02 全链路闯关与集成测试 (按 Step 2.1 -> Step 2.2 -> Step 2.3 -> Step 2.4 顺序验收).

运行命令（在项目根目录激活 .venv 后）：
    pytest -x
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
import httpx

from app.server import create_app
from engine.pin_detector import (
    build_future_horizon,
    compute_volume_band_series,
    detect_gap_volume_pins,
    snap_pin_to_bar,
)
from engine.resampler import load_daily_csv, resample_bars
from providers.llm_gateway import prepare_pin_attribution_messages
from providers.us_equity import get_corporate_events
from storage.secret_vault import load_llm_config, mask_api_key, save_llm_config
from storage.workspace_store import (
    append_thread_message,
    build_isolated_context_messages,
)

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "data" / "sample"


# =====================================================================
# Step 2.1 验收：snap_pin_to_bar 盘后/周末/马丁路德金日连续顺延 + 拒绝未来事件
# =====================================================================
def test_step2_1_snap_pin_to_bar_holiday_and_future() -> None:
    nvda_daily = load_daily_csv(SAMPLE_DIR / "nvda_daily.csv")
    aapl_daily = load_daily_csv(SAMPLE_DIR / "aapl_daily.csv")

    # 1) 正常开盘日盘前/盘中事件 -> 直接钉在当天 K 线
    assert snap_pin_to_bar("2026-01-15", nvda_daily, after_close=False) == "2026-01-15"

    # 2) 周三盘后财报（2026-08-26 盘后发布）-> 顺延钉到周四 2026-08-27 K 线
    assert snap_pin_to_bar("2026-08-26", nvda_daily, after_close=True) == "2026-08-27"

    # 3) 核心边界：周五 2026-01-16 盘后发布 + 周六日闭市 + 下周一 01-19 马丁路德金日休市 -> 顺延钉到周二 2026-01-20！
    assert snap_pin_to_bar("2026-01-16", nvda_daily, after_close=True) == "2026-01-20"
    assert snap_pin_to_bar("2026-01-17", nvda_daily, after_close=False) == "2026-01-20"

    # 4) 未来尚未发生的事件（2026-12-20 晚于样例末根 2026-11-25）与空列表 -> 严禁倒贴，返回 None！
    assert snap_pin_to_bar("2026-12-20", nvda_daily, after_close=True) is None
    assert snap_pin_to_bar("2026-01-15", [], after_close=False) is None

    # 5) 跨周期零改动兼容：在周线 (1W) 上同样精准吸附到对应周 K 线收盘定格日
    aapl_weekly = resample_bars(aapl_daily, "1W")
    assert snap_pin_to_bar("2026-07-30", aapl_weekly, after_close=True) == "2026-07-31"


# =====================================================================
# Step 2.2 验收：跳空 ≥3% / 量比 ≥2x 异动扫描 + 前20日 P10~P90 量能带与覆盖率
# =====================================================================
def test_step2_2_detect_gap_volume_pins_and_p10_p90_band() -> None:
    nvda_daily = load_daily_csv(SAMPLE_DIR / "nvda_daily.csv")
    nvda_events = get_corporate_events("US:NVDA")

    bang_pins = detect_gap_volume_pins(
        "US:NVDA",
        nvda_daily,
        news_events=nvda_events["news"],
    )

    # 真实英伟达 251 日样例（扣前 20 日预热窗后 231 日）共触发 16 颗 '!' 异动图钉
    assert len(bang_pins) == 16
    assert all(p["category"] == "!" and p["default_visible"] is False for p in bang_pins)

    by_date = {p["bar_time"]: p for p in bang_pins}
    # 财报次日跳空高开 +6.30% 且放量 2.56x
    assert "2026-08-27" in by_date
    assert "+6.30%" in by_date["2026-08-27"]["title"]
    # 向下跳空低开 -3.29%（检验 abs 绝对值判断）
    assert "2026-04-28" in by_date
    # 单纯放量 2.02x 但未跳空（检验 or 条件判断）
    assert "2026-02-26" in by_date

    # 验证可复算事实卡中包含前 20 日 P10~P90 量能参考带与历史落带覆盖率
    aug27_facts = by_date["2026-08-27"]["facts"]
    assert aug27_facts["p10_vol_20d"] < aug27_facts["p50_vol_20d"] < aug27_facts["p90_vol_20d"]
    assert 50.0 <= aug27_facts["band_coverage_pct"] <= 95.0

    band_series = compute_volume_band_series(nvda_daily, vol_window=20)
    assert band_series["evaluated_count"] == 231
    assert len(band_series["points"]) == 251


# =====================================================================
# Step 2.3 验收：/api/bars 组装 E/S/D/! 图钉、默认降噪显隐与跨周期周线吸附
# =====================================================================
def test_step2_3_fastapi_bars_pins_visibility_and_weekly_snap(tmp_path: Path) -> None:
    db_file = tmp_path / "stage02_bars.sqlite3"
    client = TestClient(create_app(db_path=db_file))

    resp_1d = client.get("/api/bars", params={"symbol": "US:NVDA", "tf": "1D"})
    assert resp_1d.status_code == 200
    body_1d = resp_1d.json()

    pins_1d = body_1d["pins"]
    assert len(pins_1d) > 0, "Step 2.3 尚未将 build_all_pins 图钉列表接入 /api/bars 返回字典！"

    cats_present = {p["category"] for p in pins_1d}
    assert cats_present == {"E", "S", "D", "!"}

    # 验证默认降噪铁律：仅 E 与 S 默认点亮 (True)，D 与 ! 默认折叠 (False)
    for p in pins_1d:
        if p["category"] in ("E", "S"):
            assert p["default_visible"] is True
        else:
            assert p["default_visible"] is False

    assert body_1d["default_pin_count"] == sum(1 for p in pins_1d if p["category"] in ("E", "S"))
    assert body_1d["volume_band"]["evaluated_count"] == 231
    # 未来 2026-12-20 财报已被自动从历史图钉过滤，并分流进右侧 future_horizon 催化轴
    assert all(p["raw_timestamp"] != "2026-12-20" for p in pins_1d)
    assert "session" in body_1d["live_session"]
    assert len(body_1d["future_horizon"]["events"]) >= 4
    assert {e["confidence"] for e in body_1d["future_horizon"]["events"]} == {"CONFIRMED", "EXPECTED"}

    # 切换至周线 (1W) 与月线 (1M)，验证历史图钉自动吸附且右侧未来催化在多周期下完整保留不丢失！
    resp_nvda_1w = client.get("/api/bars", params={"symbol": "US:NVDA", "tf": "1W"}).json()
    resp_nvda_1m = client.get("/api/bars", params={"symbol": "US:NVDA", "tf": "1M"}).json()
    resp_nvda_1q = client.get("/api/bars", params={"symbol": "US:NVDA", "tf": "1Q"}).json()
    assert len(resp_nvda_1w["future_horizon"]["events"]) == len(body_1d["future_horizon"]["events"])
    assert len(resp_nvda_1m["future_horizon"]["events"]) == len(body_1d["future_horizon"]["events"])
    assert len(resp_nvda_1q["future_horizon"]["events"]) == len(body_1d["future_horizon"]["events"])

    resp_aapl_1w = client.get("/api/bars", params={"symbol": "US:AAPL", "tf": "1W"})
    assert resp_aapl_1w.status_code == 200
    aapl_1w = resp_aapl_1w.json()
    weekly_bar_dates = {b["time"] for b in aapl_1w["bars"]}
    assert len(aapl_1w["pins"]) >= 3
    assert all(p["bar_time"] in weekly_bar_dates for p in aapl_1w["pins"])


# =====================================================================
# Step 2.4 验收：密钥掩码保险箱 + 防公告倒果为因时间锁 + 右侧 Agent 真 SSE 流
# =====================================================================
def test_step2_4_secret_vault_causality_guard_and_agent_sse_stream(tmp_path: Path) -> None:
    db_file = tmp_path / "stage02_agent.sqlite3"

    # 1) 验证 secret_vault 本地保存与单向掩码脱敏（前端接口绝不泄露明文 Key）
    assert mask_api_key("sk-deepseek-9876543210abcdef") == "sk-de****cdef"
    saved_masked = save_llm_config(
        db_file,
        provider="deepseek",
        api_key="sk-deepseek-9876543210abcdef",
        model="deepseek-chat",
    )
    assert saved_masked["has_key"] is True
    assert saved_masked["masked_key"] == "sk-de****cdef"
    assert "api_key" not in saved_masked
    assert load_llm_config(db_file, include_raw_key=True)["api_key"] == "sk-deepseek-9876543210abcdef"

    # 2) 验证防倒果为因时间锁：盘中 14:45 ET 才发的消息 > 早盘 09:30 ET 下跌起点 -> 必须触发预警！
    late_news_pin = {
        "id": "pin_us_nvda_20261105_bang",
        "symbol": "US:NVDA",
        "raw_timestamp": "2026-11-05",
        "bar_time": "2026-11-05",
        "category": "!",
        "title": "异动提醒：跳空低开 -2.03% · 量比 2.96x",
        "summary": "放量下跌日",
        "facts": {
            "move_start_et": "2026-11-05 09:30 ET",
            "announcement_et": "2026-11-05 14:45 ET",
            "announcement_title": "午后卖方排产微调简报",
        },
    }
    msgs_late = prepare_pin_attribution_messages(late_news_pin)
    assert len(msgs_late) == 2
    assert msgs_late[0]["role"] == "system"
    assert msgs_late[1]["role"] == "user"
    assert "防倒果为因" in msgs_late[1]["content"] or "晚于" in msgs_late[1]["content"]
    assert "什么会改变这个判断？" in msgs_late[1]["content"]

    # 对照组：前一日 16:20 ET 盘后财报 < 次日 09:30 ET 跳空起点 -> 顺向因果，不应误报倒果为因预警
    on_time_pin = {
        "id": "pin_us_nvda_20260827_e",
        "symbol": "US:NVDA",
        "raw_timestamp": "2026-08-26",
        "bar_time": "2026-08-27",
        "category": "E",
        "title": "FY27Q2 财报超预期",
        "summary": "盘后财报次日高开",
        "facts": {
            "move_start_et": "2026-08-27 09:30 ET",
            "announcement_et": "2026-08-26 16:20 ET",
        },
    }
    msgs_ok = prepare_pin_attribution_messages(on_time_pin)
    assert "防倒果为因预警" not in msgs_ok[1]["content"]

    # 3) 模拟真实 OpenAI/DeepSeek SSE 流式返回，验证 /api/agent/pin-stream 端到端贯通
    sse_wire_chunks = (
        'data: {"choices":[{"delta":{"content":"### 1. 量价事实\\n放量 2.96x。\\n"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"### 2. 时间线核验\\n单凭 14:45 简报无法解释早盘下跌。\\n"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"### 什么会改变这个判断？\\n放量站回前高则证伪。"}}]}\n\n'
        "data: [DONE]\n\n"
    )

    def _mock_llm_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer sk-deepseek-9876543210abcdef"
        req_json = json.loads(request.content.decode("utf-8"))
        assert req_json["stream"] is True
        assert "什么会改变这个判断？" in req_json["messages"][1]["content"]
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=sse_wire_chunks.encode("utf-8"),
        )

    client = TestClient(create_app(db_path=db_file, llm_transport=httpx.MockTransport(_mock_llm_handler)))
    cfg_resp = client.get("/api/llm/config")
    assert cfg_resp.status_code == 200
    assert cfg_resp.json()["config"]["masked_key"] == "sk-de****cdef"

    stream_resp = client.post("/api/agent/pin-stream", json={"pin": late_news_pin})
    assert stream_resp.status_code == 200
    assert "text/event-stream" in stream_resp.headers["content-type"]
    raw_sse = stream_resp.text
    assert "event: trace" in raw_sse
    assert '"timing_guard_triggered": true' in raw_sse
    assert "单凭 14:45 简报无法解释早盘下跌" in raw_sse
    assert "什么会改变这个判断？" in raw_sse
    assert "event: done" in raw_sse


def test_future_horizon_curator_guardrails() -> None:
    """验证 CatalystCurator 双轨策展硬门禁：无原文链接不上屏、非白名单噪音拦截、30天 Top 5 密度上限."""
    nvda_daily = load_daily_csv(SAMPLE_DIR / "nvda_daily.csv")
    noisy_bundle = {
        "future_catalysts": [
            # 无 source_url 的小道传闻 -> 必须被硬门禁拦截
            {"date": "2026-12-01", "category": "C", "confidence": "EXPECTED", "title": "无出处传闻", "source_url": ""},
            # 不在四类高波动白名单里的日常公关噪音 -> 必须被硬门禁拦截
            {"date": "2026-12-02", "category": "PR_NOISE", "confidence": "CONFIRMED", "title": "高管日常致辞", "source_url": "https://x.com/pr"},
            # 6 条合法事件 -> 触发密度上限最多保留前 5 条，且上下鱼骨交错 (above / below)
            *[
                {
                    "date": f"2026-12-0{d}",
                    "category": "C",
                    "confidence": "CONFIRMED" if d % 2 == 0 else "EXPECTED",
                    "title": f"合规催化节点 {d}",
                    "source_url": f"https://investor.nvidia.com/{d}",
                }
                for d in range(3, 9)
            ],
        ]
    }
    horizon = build_future_horizon("US:NVDA", nvda_daily, noisy_bundle, horizon_slots=24)
    events = horizon["events"]
    assert len(events) == 5
    assert [e["lane"] for e in events[:4]] == ["above", "below", "above", "below"]
    assert all(e["facts"]["source_url"] for e in events)


def test_workspace_sheets_persistence_and_context_isolation(tmp_path: Path) -> None:
    """验证 Excel 式多工作表落盘重命名、跨股上下文物理隔离、切回续聊及显式 @表名 跨表桥接."""
    db_file = tmp_path / "sheets.sqlite3"
    client = TestClient(create_app(db_path=db_file))

    # 1) 首次读取自动生成『NVDA分析』与『AAPL分析』两张独立工作表
    init_resp = client.get("/api/workspace/sheets")
    assert init_resp.status_code == 200
    sheets = init_resp.json()["sheets"]
    assert len(sheets) == 2
    nvda_sheet, aapl_sheet = sheets[0], sheets[1]
    assert nvda_sheet["active_thread_id"] != aapl_sheet["active_thread_id"]

    # 2) 重命名第一张表为『NVDA核心观察』并在其会话内写入英伟达专属讨论
    rename_resp = client.post(
        "/api/workspace/sheets",
        json={"sheet_id": nvda_sheet["sheet_id"], "name": "NVDA核心观察", "symbol": "US:NVDA", "timeframe": "1W"},
    )
    assert rename_resp.json()["sheet"]["name"] == "NVDA核心观察"
    append_thread_message(
        db_file,
        nvda_sheet["active_thread_id"],
        role="assistant",
        content="英伟达 $180 支撑与 8月财报跳空 +6.30% 结构完好。",
        anchor={"symbol": "US:NVDA", "bar_time": "2026-08-27"},
    )

    # 3) 切到『AAPL分析』发起提问：不加 @ 时，上下文必须为 0 条（绝不混入 NVDA $180 数据！）
    aapl_hist, bridged_none = build_isolated_context_messages(
        db_file,
        thread_id=aapl_sheet["active_thread_id"],
        expected_symbol="US:AAPL",
        user_query="苹果近期成交量怎么看？",
    )
    assert aapl_hist == []
    assert bridged_none == []

    # 4) 即使恶意把 NVDA 的 thread_id 塞进 AAPL 请求，服务端硬隔离锁也会拦截清空！
    blocked_hist, _ = build_isolated_context_messages(
        db_file,
        thread_id=nvda_sheet["active_thread_id"],
        expected_symbol="US:AAPL",
        user_query="测试越权混用线程",
    )
    assert blocked_hist == []

    # 5) 显式输入 '@NVDA核心观察' 时，才按需注入只读跨表摘要
    bridged_hist, bridged_names = build_isolated_context_messages(
        db_file,
        thread_id=aapl_sheet["active_thread_id"],
        expected_symbol="US:AAPL",
        user_query="请结合 @NVDA核心观察 对比一下苹果这次财报反应",
    )
    assert bridged_names == ["NVDA核心观察"]
    assert any("英伟达 $180" in m["content"] for m in bridged_hist)

    # 6) 在同一张工作表内直接从 US:NVDA 换成 US:AAPL -> 自动归档旧股并切换新隔离线程
    switch_resp = client.post(
        "/api/workspace/sheets",
        json={"sheet_id": nvda_sheet["sheet_id"], "name": "临时切苹果", "symbol": "US:AAPL", "timeframe": "1D"},
    )
    switched_sheet = switch_resp.json()["sheet"]
    assert switched_sheet["context_switched"] is True
    assert switched_sheet["active_thread_id"] != nvda_sheet["active_thread_id"]

    # 7) 『🕘 历史会话』可按关键词搜回刚才归档的英伟达会话并携带 K 线锚点，且支持重命名持久化
    hist_resp = client.get("/api/agent/threads", params={"symbol": "US:NVDA", "q": "180"})
    assert len(hist_resp.json()["threads"]) == 1
    old_tid = hist_resp.json()["threads"][0]["thread_id"]
    assert hist_resp.json()["threads"][0]["anchor"]["bar_time"] == "2026-08-27"

    rename_thr_resp = client.patch(
        f"/api/agent/threads/{old_tid}",
        json={"title": "NVDA八月财报跳空复盘"},
    )
    assert rename_thr_resp.status_code == 200
    assert rename_thr_resp.json()["thread"]["title"] == "NVDA八月财报跳空复盘"

    # 8) 验证多模态图片附件在追问接口中正常接收并落盘摘要
    mm_resp = client.post(
        "/api/agent/chat-stream",
        json={
            "sheet_id": aapl_sheet["sheet_id"],
            "sheet_name": "AAPL分析",
            "thread_id": aapl_sheet["active_thread_id"],
            "symbol": "US:AAPL",
            "timeframe": "1D",
            "message": "请看这张毛利率趋势截图",
            "attachments": [
                {
                    "name": "margin_chart.png",
                    "mime_type": "image/png",
                    "data_url": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==",
                }
            ],
        },
    )
    assert mm_resp.status_code == 200
    assert "margin_chart.png" in mm_resp.text

    # 9) 验证 Chrome 地址栏智能别名解析 (NVDA/nvda/英伟达/Nvidia/GTLB) 与空白新标签页流转
    for alias in ("NVDA", "nvda", "英伟达", "Nvidia"):
        r_alias = client.get("/api/bars", params={"symbol": alias, "tf": "1D"})
        assert r_alias.status_code == 200
        assert r_alias.json()["symbol"] == "US:NVDA"
        assert r_alias.json()["symbol_meta"]["name_zh"] == "英伟达"

    s_resp = client.get("/api/symbols/search", params={"q": "gtlb"})
    assert s_resp.status_code == 200
    assert any(it["ticker"] == "GTLB" for it in s_resp.json()["items"])

    blank_tab = client.post(
        "/api/workspace/sheets",
        json={"name": "新标签页", "symbol": "", "timeframe": "1D"},
    ).json()["sheet"]
    assert blank_tab["symbol"] == ""
    assert blank_tab["name"] == "新标签页"

    upgraded_tab = client.post(
        "/api/workspace/sheets",
        json={"sheet_id": blank_tab["sheet_id"], "symbol": "苹果", "timeframe": "1D"},
    ).json()["sheet"]
    assert upgraded_tab["symbol"] == "US:AAPL"
    assert upgraded_tab["name"] == "AAPL分析"
