"""Visualize_Stock 2.0 专业工作台综合验收测试：真行情/分时分离、0%多股对齐、风控边界、零污染级联删除与统一ReAct编排."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient
import httpx

from agent.context_packet import build_canvas_state_packet
from agent.orchestrator import run_react_tool_loop
from app.server import create_app
from engine.resampler import load_daily_csv
from engine.risk_calc import evaluate_interactive_risk_lines
from engine.series_aligner import build_normalized_overlays
from providers.crypto_market import parse_okx_daily_payload
from providers.us_equity import get_asset_profile, normalize_symbol
from storage.secret_vault import save_llm_config
from storage.snapshot_store import get_canvas_snapshot, save_canvas_snapshot
from storage.workspace_store import (
    append_thread_message,
    create_new_thread,
    delete_sheet,
    delete_thread,
    ensure_default_sheets,
    list_threads,
    prune_threads,
)

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "data" / "sample"


def test_cross_asset_profile_and_okx_closed_split() -> None:
    sym_btc, tk_btc = normalize_symbol("比特币")
    assert (sym_btc, tk_btc) == ("OKX:BTC-USDT", "BTC-USDT")
    prof_btc = get_asset_profile("OKX:BTC-USDT")
    assert prof_btc["asset_class"] == "crypto_spot"
    assert prof_btc["show_adj_label"] is False
    assert prof_btc["volume_unit"] == "USDT"

    prof_nvda = get_asset_profile("US:NVDA")
    assert prof_nvda["asset_class"] == "us_equity"
    assert prof_nvda["show_adj_label"] is True
    assert prof_nvda["adj_label"] == "前复权"

    # OKX 返回中 row[8]=='0' 为未收盘实时柱，严禁混入 closed_bars
    fake_payload = {
        "code": "0",
        "data": [
            ["1796515200000", "98000", "99000", "97500", "98500", "10", "10", "980000", "0"],
            ["1796428800000", "97000", "98200", "96800", "98000", "20", "20", "1950000", "1"],
        ],
    }
    closed, active = parse_okx_daily_payload(fake_payload)
    assert len(closed) == 1
    assert closed[0]["close"] == 98000.0
    assert active is not None and active["close"] == 98500.0


def test_zero_pollution_thread_reuse_and_cascade_delete(tmp_path: Path) -> None:
    db_file = tmp_path / "threads_lifecycle.sqlite3"
    client = TestClient(create_app(db_path=db_file))
    sheets = ensure_default_sheets(db_file)
    nvda_sheet = sheets[0]
    first_tid = nvda_sheet["active_thread_id"]

    # 1) 当前会话 0 条消息时，多次点击『新对话』不得堆积空记录
    t1 = client.post(
        "/api/agent/threads",
        json={"sheet_id": nvda_sheet["sheet_id"], "symbol": "US:NVDA", "timeframe": "1D"},
    ).json()["thread"]
    t2 = client.post(
        "/api/agent/threads",
        json={"sheet_id": nvda_sheet["sheet_id"], "symbol": "US:NVDA", "timeframe": "1D"},
    ).json()["thread"]
    assert t1["thread_id"] == first_tid
    assert t2["thread_id"] == first_tid

    # 2) 写入消息与关联画布快照后，新建会话应创建全新隔离线程
    append_thread_message(db_file, first_tid, "user", "记录老会话问题", anchor={"bar_time": "2026-09-14"})
    snap = save_canvas_snapshot(
        db_file, "US:NVDA", "1D", "2026-11-25",
        ai_drawings=[{"id": "tl_1", "type": "trendline"}],
        sheet_id=nvda_sheet["sheet_id"], thread_id=first_tid,
    )
    t_new = client.post(
        "/api/agent/threads",
        json={"sheet_id": nvda_sheet["sheet_id"], "symbol": "US:NVDA", "timeframe": "1D"},
    ).json()["thread"]
    assert t_new["thread_id"] != first_tid
    assert t_new["messages"] == []

    # 3) 删除老会话应级联清库 chat_messages 与 canvas_snapshots
    del_resp = client.delete(f"/api/agent/threads/{first_tid}")
    assert del_resp.status_code == 200 and del_resp.json()["deleted"] is True
    assert get_canvas_snapshot(db_file, snap["snapshot_id"]) is None
    with sqlite3.connect(db_file) as conn:
        assert conn.execute("SELECT COUNT(*) FROM chat_messages WHERE thread_id = ?", (first_tid,)).fetchone()[0] == 0

    # 4) 删除当前激活会话后，工作表自动重新绑定干净线程，绝不留悬空指针
    del_active = client.delete(f"/api/agent/threads/{t_new['thread_id']}")
    assert del_active.status_code == 200
    rebound = del_active.json()["rebound_sheets"]
    assert rebound and rebound[0]["active_thread_id"] != t_new["thread_id"]

    # 5) 删除工作表应级联清理所有下属线程
    sheet_id_2 = sheets[1]["sheet_id"]
    create_new_thread(db_file, sheet_id_2, "US:AAPL", "1D")
    delete_sheet(db_file, sheet_id_2)
    assert list_threads(db_file, sheet_id=sheet_id_2) == []


def test_series_aligner_forward_fill_and_risk_evaluation(tmp_path: Path) -> None:
    nvda = load_daily_csv(SAMPLE_DIR / "nvda_daily.csv")[-30:]
    aapl = load_daily_csv(SAMPLE_DIR / "aapl_daily.csv")[-30:]
    # 模拟第 2 标的缺少中间某一天（类似美股休市 vs 加密日历对齐），验证 Forward-Fill 精准不崩溃
    sparse_aapl = [b for k, b in enumerate(aapl) if k not in (5, 6)]
    res = build_normalized_overlays("US:NVDA", nvda, {"US:AAPL": sparse_aapl})
    assert len(res["overlays"]) == 1
    ov = res["overlays"][0]
    assert ov["symbol"] == "US:AAPL"
    assert len(ov["points"]) == len(nvda)
    assert ov["points"][0]["pct"] == 0.0
    assert ov["points"][5]["interpolated"] is True
    assert ov["corr_with_primary"] is not None

    # 风控除零防护 + 交互评估端点
    bad = evaluate_interactive_risk_lines(nvda, entry_price=180.0, stop_price=180.0, target_price=200.0)
    assert bad["ok"] is False and bad["shares"] == 0

    client = TestClient(create_app(db_path=tmp_path / "risk_eval.sqlite3"))
    eval_resp = client.post(
        "/api/canvas/evaluate-risk",
        json={"symbol": "US:NVDA", "timeframe": "1D", "entry_price": 185.0, "stop_price": 175.0, "target_price": 210.0},
    )
    assert eval_resp.status_code == 200
    ev = eval_resp.json()["evaluation"]
    assert ev["approved"] is True and ev["rr"] == 2.5 and ev["atr14"] > 0

    # 验证静态主题样式、图标库及双健康检查端点
    assert client.get("/healthz").status_code == 200
    assert client.get("/api/healthz").status_code == 200
    assert client.get("/static/desk_theme.css").status_code == 200
    assert client.get("/static/desk_icons.js").status_code == 200


def test_react_duplicate_fuse_and_unified_desk_copilot(tmp_path: Path) -> None:
    # 1) 验证重复工具调用熔断器（防止模型同参死循环）
    calls = {"n": 0}

    def _looping_llm(_msgs, _tools):
        calls["n"] += 1
        if _tools and calls["n"] <= 3:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": f"c_{calls['n']}", "type": "function", "function": {"name": "inspect_structure_caliper", "arguments": '{"lookback":68}'}}
                ],
            }
        return {"role": "assistant", "content": "已收敛输出最终结论。"}

    trace: list[dict] = []
    actions: list[dict] = []
    out = run_react_tool_loop(
        messages=[{"role": "user", "content": "test"}],
        tools_schema=[{"type": "function", "function": {"name": "inspect_structure_caliper"}}],
        llm_caller=_looping_llm,
        tool_dispatcher=lambda _n, _a: ({"ok": True}, None),
        trace_steps=trace,
        emitted_actions=actions,
        max_rounds=5,
    )
    assert "收敛" in out
    assert len(trace) == 1  # 第 2 轮发现与第 1 轮签名完全一致立即熔断

    # 2) 验证统一 /api/agent/chat-stream 注入 <canvas_state_packet> 并支持 4 宫格/对比/拖线差量感知
    db_file = tmp_path / "desk_copilot.sqlite3"
    save_llm_config(db_file, provider="deepseek", api_key="sk-desk-test-key", model="deepseek-chat")

    seen_prompts: list[str] = []
    turn_box = {"n": 0}

    def _mock_desk_llm(request: httpx.Request) -> httpx.Response:
        turn_box["n"] += 1
        body = json.loads(request.content.decode("utf-8"))
        tool_names = {t["function"]["name"] for t in body.get("tools") or []}
        assert {"overlay_compare_series", "set_workspace_grid", "set_risk_plan_lines", "clear_or_toggle_replay_layer"}.issubset(tool_names)
        if turn_box["n"] == 1:
            seen_prompts.append(json.dumps(body["messages"], ensure_ascii=False))
            return httpx.Response(
                200,
                json={
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_ov_1",
                                    "type": "function",
                                    "function": {"name": "overlay_compare_series", "arguments": json.dumps({"symbols": ["AAPL", "QQQ"]})},
                                },
                                {
                                    "id": "call_grid_1",
                                    "type": "function",
                                    "function": {"name": "set_workspace_grid", "arguments": json.dumps({"layout": "2x2", "preset": "four_timeframes"})},
                                },
                            ],
                        }
                    }]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": "已同图叠加 AAPL/QQQ 并切至 2×2 四周期共振，同时结合你拖动的止损线更新评估。\n\n### 什么会改变这个判断？\n收盘跌破近期波谷则证伪。",
                    }
                }]
            },
        )

    client = TestClient(create_app(db_path=db_file, llm_transport=httpx.MockTransport(_mock_desk_llm)))
    sheets = client.get("/api/workspace/sheets").json()["sheets"]
    s0 = sheets[0]

    resp = client.post(
        "/api/agent/chat-stream",
        json={
            "sheet_id": s0["sheet_id"],
            "sheet_name": s0["name"],
            "thread_id": s0["active_thread_id"],
            "symbol": "US:NVDA",
            "timeframe": "1D",
            "message": "把苹果和纳指叠到图里对比，再切4宫格看四周期，顺便评价我刚移动的止损线",
            "workspace_context": {
                "layoutMode": "1x1",
                "compareSymbols": ["US:AAPL"],
                "riskPlan": {"enabled": True, "entry": 182.0, "stop": 173.0, "target": 205.0},
            },
            "action_deltas": [
                {"type": "risk_line_moved", "role": "stop", "old_price": 176.0, "new_price": 173.0, "summary": "止损下移至 $173.00"}
            ],
        },
    )
    assert resp.status_code == 200
    assert "<canvas_state_packet>" in seen_prompts[0]
    assert "止损下移至 $173.00" in seen_prompts[0]
    assert "event: workspace_action" in resp.text
    assert "four_timeframes" in resp.text or "1Q" in resp.text
    assert "event: done" in resp.text

    # 3) 验证免 Key 模式也能调用 /api/market/feed 拿到 0% 归一化叠加
    feed_resp = client.get("/api/market/feed", params={"symbol": "NVDA", "tf": "1D", "compare": "AAPL"})
    assert feed_resp.status_code == 200
    feed_body = feed_resp.json()
    assert feed_body["compare_overlays"] is not None
    assert feed_body["compare_overlays"]["overlays"][0]["symbol"] == "US:AAPL"


def test_default_line_only_removed_buttons_and_dynamic_per_symbol_catalysts(tmp_path: Path) -> None:
    """验证默认纯折线+均线配置、已删除冗余按钮、以及不同标的动态定制未来催化事件."""
    db_file = tmp_path / "desk_v21.sqlite3"
    saved_dates = []

    def _mock_cat_llm(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        user_txt = body["messages"][-1]["content"]
        # 故意混入一个过去日期 2020-01-01，验证后端门禁会自动剔除过期日期！
        saved_dates.append(user_txt[:60])
        return httpx.Response(
            200,
            json={
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(
                            {
                                "events": [
                                    {
                                        "date": "2020-01-01",
                                        "category": "C",
                                        "confidence": "CONFIRMED",
                                        "title": "过期历史假催化",
                                        "summary": "应被日期过滤器拦截",
                                        "source_url": "https://example.com/old",
                                    },
                                    {
                                        "date": "2026-12-29",
                                        "category": "C",
                                        "confidence": "CONFIRMED",
                                        "title": "TSLA 定制AI路演节点",
                                        "summary": "动态 Agent 策展的特斯拉专属未来事件。",
                                        "source_url": "https://ir.tesla.com/",
                                    },
                                ]
                            },
                            ensure_ascii=False,
                        ),
                    }
                }]
            },
        )

    client = TestClient(create_app(db_path=db_file, llm_transport=httpx.MockTransport(_mock_cat_llm)))

    # 1) 默认工作表状态：1D daily + line_only + maPeriods=[]
    sheets = client.get("/api/workspace/sheets").json()["sheets"]
    assert sheets[0]["state"]["chartMode"] == "daily"
    assert sheets[0]["state"]["chartStyle"] == "line_only"
    assert sheets[0]["state"]["maPeriods"] == []

    # 2) 前端页面契约：默认纯折线，已移除 btnFullHistory / btnBandToggle / btnHorizonView，包含 MA 多选与双层画布
    html = client.get("/").text
    assert 'id="crosshairCanvas"' in html
    assert 'id="livePulseMarker"' in html
    assert 'id="btnMaDropdown"' in html
    assert 'id="btnFullHistory"' not in html
    assert 'id="btnBandToggle"' not in html
    assert 'id="btnHorizonView"' not in html
    assert "未来催化区" not in html

    # 3) 确定性（免 Key）模式下，NVDA 与 BTC-USDT 拥有截然不同的专属未来催化且日期全部 > 最后一根K线
    nvda_cat = client.post("/api/catalysts/refresh", json={"symbol": "US:NVDA", "timeframe": "1D", "force": True})
    assert nvda_cat.status_code == 200
    nvda_events = nvda_cat.json()["future_horizon"]["events"]
    assert len(nvda_events) >= 3
    nvda_cutoff = nvda_cat.json()["cutoff_date"]
    assert all(ev["raw_timestamp"] > nvda_cutoff for ev in nvda_events)

    btc_cat = client.post("/api/catalysts/refresh", json={"symbol": "OKX:BTC-USDT", "timeframe": "1D", "force": True})
    assert btc_cat.status_code == 200
    btc_events = btc_cat.json()["future_horizon"]["events"]
    assert len(btc_events) >= 2
    assert {e["title"] for e in nvda_events} != {e["title"] for e in btc_events}

    # 4) 配置 Key 后由 LLM Agent 动态策展（且严格拦截 2020-01-01 等已过去日期）
    save_llm_config(db_file, provider="deepseek", api_key="sk-cat-mock", model="deepseek-chat")
    client.post("/api/sync/AAPL")  # 复用本地样本日线确保任意标的均可测
    tsla_cat = client.post("/api/catalysts/refresh", json={"symbol": "US:AAPL", "timeframe": "1D", "force": True})
    assert tsla_cat.status_code == 200
    tsla_events = tsla_cat.json()["future_horizon"]["events"]
    assert any("TSLA 定制AI路演节点" in ev["title"] for ev in tsla_events)
    assert not any(ev["raw_timestamp"] <= "2020-01-01" for ev in tsla_events)


def test_flat_bars_risk_and_aligner_edge_cases() -> None:
    """验证平盘无波动极值边界下，风控计算、归一化叠加与多标并发报价不发生除零或崩溃."""
    flat_bars = [
        {"time": f"2026-11-{i + 1:02d}", "open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 1000}
        for i in range(20)
    ]
    res = evaluate_interactive_risk_lines(flat_bars, entry_price=100.0, stop_price=98.0, target_price=105.0)
    assert res["ok"] is True
    assert res["rr"] == 2.5

    ov = build_normalized_overlays("US:NVDA", flat_bars, {"US:AMD": flat_bars})
    assert ov["primary_return_pct"] == 0.0
    assert ov["overlays"][0]["period_return_pct"] == 0.0

