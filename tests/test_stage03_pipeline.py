"""Stage 03 全链路闯关与集成测试 (按 Step 3.1 -> Step 3.2 -> Step 3.3 顺序验收).

运行命令（在项目根目录激活 .venv 后）：
    pytest -x
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
import httpx

from agent.orchestrator import load_progressive_skill_prompt
from app.server import create_app
from engine.resampler import load_daily_csv
from engine.structure_detector import (
    calc_measured_move_levels,
    detect_price_gaps,
    detect_swing_points,
)
from storage.secret_vault import save_llm_config

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "data" / "sample"


# =====================================================================
# Step 3.1 验收：Python 拐点几何卡尺（波峰波谷、缺口带与 0%/50%/100% MM 等距位）
# =====================================================================
def test_step3_1_structure_caliper_swings_gaps_and_mm(tmp_path: Path) -> None:
    nvda_daily = load_daily_csv(SAMPLE_DIR / "nvda_daily.csv")
    aapl_daily = load_daily_csv(SAMPLE_DIR / "aapl_daily.csv")

    window = nvda_daily[-68:]
    swings = detect_swing_points(window, left_span=3, right_span=3)
    highs = swings["swing_highs"]
    lows = swings["swing_lows"]

    assert len(highs) >= 4 and len(lows) >= 4
    assert highs[0]["id"] == "H1"
    assert lows[0]["id"] == "L1"

    high_by_time = {pt["time"]: pt for pt in highs}
    low_by_time = {pt["time"]: pt for pt in lows}
    assert high_by_time["2026-09-04"]["price"] == 234.76
    assert high_by_time["2026-10-06"]["price"] == 243.37
    assert low_by_time["2026-09-14"]["price"] == 208.93
    assert low_by_time["2026-10-23"]["price"] == 210.18

    # 验证 100% 紧贴 K 线真实针尖 + 显式记录右侧确认滞后日
    bar_by_time = {b["time"]: b for b in window}
    for pt in [*highs, *lows]:
        bar = bar_by_time[pt["time"]]
        expected_needle = bar["high"] if pt["kind"] == "swing_high" else bar["low"]
        assert pt["price"] == round(float(expected_needle), 2)
        assert pt["confirmed_time"] > pt["time"]

    # 验证苹果 K 线同样零改动适用
    aapl_swings = detect_swing_points(aapl_daily[-68:], left_span=3, right_span=3)
    assert len(aapl_swings["swing_highs"]) >= 2 and len(aapl_swings["swing_lows"]) >= 2

    # 验证缺口带与 MM 等距测算尺
    gaps = detect_price_gaps(window)
    assert any(
        g["gap_bar_time"] == "2026-08-27" and g["low_price"] == 213.6 and g["high_price"] == 220.9
        for g in gaps
    )
    mm = calc_measured_move_levels(208.93, 174.49)
    assert mm == {"0%": 208.93, "50%": 191.71, "100%": 174.49, "span": -34.44}

    # 验证 FastAPI /api/canvas/caliper 端到端接口
    client = TestClient(create_app(db_path=tmp_path / "s3.sqlite3"))
    resp = client.get("/api/canvas/caliper", params={"symbol": "US:NVDA", "tf": "1D"})
    assert resp.status_code == 200
    caliper = resp.json()["caliper"]
    assert caliper["swing_highs"] and caliper["swing_lows"]
    assert caliper["gaps"] and caliper["trading_range"] and caliper["measured_move"]


# =====================================================================
# Step 3.2 验收：Agent 2.0 渐进式 Skill + Function Calling + 多轮 ReAct 边说边画
# =====================================================================
def test_step3_2_agent2_react_tool_calling_and_sse_brushes(tmp_path: Path) -> None:
    # 1) 验证渐进式 Skill 披露：普通提问只加载精简核心门神，结构复盘提问才按需挂载剧本
    _, tag_plain = load_progressive_skill_prompt("苹果近期成交量怎么看？")
    _, tag_replay = load_progressive_skill_prompt("把近三个月走势分三步边讲边画给我")
    assert tag_plain == "core_only"
    assert tag_replay == "price_action_replay_v1"

    db_file = tmp_path / "stage03_react.sqlite3"
    save_llm_config(
        db_file,
        provider="deepseek",
        api_key="sk-stage03-react-key-1234",
        model="deepseek-chat",
    )

    round_counter = {"n": 0}

    def _mock_react_llm(request: httpx.Request) -> httpx.Response:
        round_counter["n"] += 1
        req_json = json.loads(request.content.decode("utf-8"))
        assert "tools" in req_json
        tool_names = {t["function"]["name"] for t in req_json["tools"]}
        assert {
            "inspect_structure_caliper",
            "set_context_banner",
            "draw_zone",
            "draw_trendline",
            "draw_measured_move",
            "draw_arrow_mark",
        }.issubset(tool_names)

        msgs = req_json["messages"]
        if round_counter["n"] == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                # narrated 契约：一轮必须先说一句再动笔，否则会被「画了没说」防线撤回
                                "content": "先读卡尺，锁定近三个月的真实拐点，避免凭目测画线。",
                                "tool_calls": [
                                    {
                                        "id": "call_r1_caliper",
                                        "type": "function",
                                        "function": {
                                            "name": "inspect_structure_caliper",
                                            "arguments": json.dumps({"lookback": 68}),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )

        if round_counter["n"] == 2:
            # 确认上一轮 tool 执行结果（含真实波谷 208.93）已经被塞回本轮 messages！
            assert any(m.get("role") == "assistant" and m.get("tool_calls") for m in msgs)
            tool_obs = [m for m in msgs if m.get("role") == "tool"]
            assert len(tool_obs) == 1
            assert "swing_lows" in tool_obs[0]["content"] and "208.93" in tool_obs[0]["content"]
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "第一笔挂定调横幅，第二笔框出箱体，第三笔连支撑线，第四笔量等距目标，第五笔标破位点。",
                                "tool_calls": [
                                    {
                                        "id": "call_b1",
                                        "type": "function",
                                        "function": {
                                            "name": "set_context_banner",
                                            "arguments": json.dumps({"text": "Context: NVDA 高位箱体后破位", "step_index": 1}),
                                        },
                                    },
                                    {
                                        "id": "call_b2",
                                        "type": "function",
                                        "function": {
                                            "name": "draw_zone",
                                            "arguments": json.dumps({
                                                "id": "zone_tr_01",
                                                "start_time": "2026-08-27",
                                                "end_time": "2026-09-22",
                                                "high_price": 234.76,
                                                "low_price": 208.93,
                                                "label": "TR 箱体",
                                                "step_index": 1,
                                            }),
                                        },
                                    },
                                    {
                                        "id": "call_b3",
                                        "type": "function",
                                        "function": {
                                            "name": "draw_trendline",
                                            "arguments": json.dumps({
                                                "id": "tl_support_01",
                                                # 故意传偏一点的价格 209.5，验证执行器自动吸附回 208.93 针尖！
                                                "p1": {"time": "2026-09-14", "price": 209.5},
                                                "p2": {"time": "2026-10-23", "price": 210.18},
                                                "label": "AI 支撑线",
                                                "step_index": 2,
                                            }),
                                        },
                                    },
                                    {
                                        "id": "call_b4",
                                        "type": "function",
                                        "function": {
                                            "name": "draw_arrow_mark",
                                            "arguments": json.dumps({
                                                "id": "arrow_bo_01",
                                                "bar_time": "2026-10-30",
                                                "direction": "down",
                                                "text": "▼ BO 跌破",
                                                "step_index": 3,
                                            }),
                                        },
                                    },
                                    {
                                        "id": "call_b5",
                                        "type": "function",
                                        "function": {
                                            "name": "draw_measured_move",
                                            "arguments": json.dumps({
                                                "id": "mm_target_01",
                                                "anchor_start": {"time": "2026-09-22", "price": 208.93},
                                                "anchor_end": {"time": "2026-11-25", "price": 183.1},
                                                "step_index": 3,
                                            }),
                                        },
                                    },
                                ],
                            }
                        }
                    ]
                },
            )

        # Round 3: 确认 5 把画笔的 tool observation 全已塞回 messages，返回三步文字解读
        tool_obs_r3 = [m for m in msgs if m.get("role") == "tool"]
        assert len(tool_obs_r3) == 6
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": (
                                "### Step 1 · 背景定调与震荡箱体\n价格在 $208.93 至 $234.76 之间构筑宽幅箱体。\n\n"
                                "### Step 2 · 波谷支撑连线\n连接 2026-09-14 ($208.93) 与 2026-10-23 ($210.18)。\n\n"
                                "### Step 3 · 突破柱与 MM 尺\n2026-10-30 收盘确认跌破箱体，关注 MM 目标位。\n\n"
                                "### 什么会改变这个判断？\n放量重新站回 $208.93 上方则破位结构证伪。"
                            ),
                        }
                    }
                ]
            },
        )

    client = TestClient(create_app(db_path=db_file, llm_transport=httpx.MockTransport(_mock_react_llm)))
    sheets = client.get("/api/workspace/sheets").json()["sheets"]
    nvda_sheet = sheets[0]

    resp = client.post(
        "/api/agent/chat-stream",
        json={
            "sheet_id": nvda_sheet["sheet_id"],
            "sheet_name": nvda_sheet["name"],
            "thread_id": nvda_sheet["active_thread_id"],
            "symbol": "US:NVDA",
            "timeframe": "1D",
            "message": "把英伟达近三个月走势分三步边讲边画给我",
        },
    )
    assert resp.status_code == 200
    assert round_counter["n"] == 3
    raw_sse = resp.text
    assert "event: trace" in raw_sse
    assert '"react_rounds": 2' in raw_sse
    assert "event: canvas_action" in raw_sse
    assert "208.93" in raw_sse
    assert "event: replay_plan" in raw_sse
    assert "event: done" in raw_sse
    for line in raw_sse.splitlines():
        if '"steps":' in line and '"drawings":' in line:
            rp = json.loads(line.removeprefix("data: "))
            assert len(rp["steps"]) == 3
            assert all(len(st["linked_ids"]) >= 1 for st in rp["steps"])

    # 清空 Key 验证免 Key 本地确定性 ReAct 模式同样可生成 5 画笔与时间胶囊快照
    save_llm_config(db_file, provider="deepseek", clear_key=True)
    free_resp = client.post(
        "/api/agent/replay-stream",
        json={"symbol": "US:NVDA", "timeframe": "1D", "message": "体验一次复盘"},
    )
    assert free_resp.status_code == 200
    assert "event: replay_plan" in free_resp.text
    snaps = client.get("/api/canvas/snapshots", params={"symbol": "US:NVDA"}).json()["snapshots"]
    assert len(snaps) >= 2


# =====================================================================
# Step 3.3 验收：拖拽趋势线锚点另存灰虚线 + 0 Token 算破位分歧日 + 时间胶囊快照
# =====================================================================
def test_step3_3_user_fork_divergence_and_canvas_snapshot(tmp_path: Path) -> None:
    db_file = tmp_path / "stage03_fork.sqlite3"
    client = TestClient(create_app(db_path=db_file))

    # 1) 先跑一次免 Key 边说边画，生成 as_of='2026-11-25' 的时间胶囊快照
    replay_resp = client.post(
        "/api/agent/replay-stream",
        json={"symbol": "US:NVDA", "timeframe": "1D", "message": "把近三个月走势分三步边讲边画给我"},
    )
    assert replay_resp.status_code == 200
    snaps = client.get("/api/canvas/snapshots", params={"symbol": "US:NVDA"}).json()["snapshots"]
    assert len(snaps) == 1
    snap_id = snaps[0]["snapshot_id"]

    # 2) 模拟用户把 AI 支撑线的第 2 个低点锚点 (2026-10-23, $210.18) 拖到隔壁长下影线 (2026-10-30, $200.92)
    ai_line = {
        "id": "tl_support_01",
        "type": "trendline",
        "p1": {"time": "2026-09-14", "price": 208.93},
        "p2": {"time": "2026-10-23", "price": 210.18},
        "style": "solid",
        "color": "#38bdf8",
        "step_index": 2,
    }
    fork_resp = client.post(
        "/api/canvas/fork-trendline",
        json={
            "symbol": "US:NVDA",
            "timeframe": "1D",
            "snapshot_id": snap_id,
            "ai_line": ai_line,
            "new_p2": {"time": "2026-10-30", "price": 200.92},
        },
    )
    assert fork_resp.status_code == 200
    body = fork_resp.json()
    assert body["zero_token"] is True
    assert body["user_line"]["is_user_fork"] is True
    assert body["user_line"]["style"] == "dashed"
    assert body["user_line"]["color"] == "#94a3b8"

    div = body["divergence"]
    assert div is not None and div["has_divergence"] is True
    assert div["bar_time"] == "2026-10-30"
    assert div["close"] == 204.64
    assert div["ai_broken"] is True
    assert div["user_broken"] is False

    # 3) 验证时间胶囊快照已同步落盘保留 AI 画笔 + 用户灰虚线 + 分歧日结论
    detail = client.get(f"/api/canvas/snapshots/{snap_id}").json()["snapshot"]
    assert detail["as_of_bar_time"] == "2026-11-25"
    assert len(detail["ai_drawings"]) >= 5
    assert len(detail["user_fork_drawings"]) == 1
    assert detail["divergence"]["bar_time"] == "2026-10-30"
