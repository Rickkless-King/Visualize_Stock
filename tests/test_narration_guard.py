"""narrated 画线防线测试：画了没说要撤回，说了没画要如实说明.

这两条防线只在 narrated（演示）模式生效：batch 模式一次画完时，
模型在工具轮不开口是常态，不该被误伤。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from app.server import create_app
from storage.secret_vault import save_llm_config

ZONE_ARGS = json.dumps(
    {
        "start_time": "2026-09-14",
        "end_time": "2026-09-28",
        "high_price": 233.21,
        "low_price": 208.93,
        "label": "TR_01",
        "step_index": 1,
    }
)


def _tool_round(content: str, tool_name: str, arguments: str) -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": content,
                    "tool_calls": [
                        {"id": "c1", "type": "function", "function": {"name": tool_name, "arguments": arguments}}
                    ],
                }
            }
        ]
    }


def _make_client(tmp_path: Path, name: str, mock) -> tuple[TestClient, dict]:
    db_file = tmp_path / f"{name}.sqlite3"
    save_llm_config(db_file, provider="deepseek", api_key="sk-guard-test-key", model="deepseek-chat")
    client = TestClient(create_app(db_path=db_file, llm_transport=httpx.MockTransport(mock)))
    sheet = client.get("/api/workspace/sheets").json()["sheets"][0]
    return client, sheet


def _post(client: TestClient, sheet: dict, message: str) -> str:
    resp = client.post(
        "/api/agent/chat-stream",
        json={
            "sheet_id": sheet["sheet_id"],
            "sheet_name": sheet["name"],
            "thread_id": sheet["active_thread_id"],
            "symbol": "US:NVDA",
            "timeframe": "1D",
            "message": message,
        },
    )
    assert resp.status_code == 200
    return resp.text


def test_unbound_stroke_is_withdrawn_in_narrated_mode(tmp_path: Path) -> None:
    """画了没说：演示模式下工具轮没有任何文字，这一笔必须撤回并说明原因."""
    rounds = {"n": 0}

    def _mock(request: httpx.Request) -> httpx.Response:
        rounds["n"] += 1
        if rounds["n"] == 1:
            return httpx.Response(200, json=_tool_round("", "draw_zone", ZONE_ARGS))
        return httpx.Response(
            200, json={"choices": [{"message": {"role": "assistant", "content": "结论如下。"}}]}
        )

    client, sheet = _make_client(tmp_path, "guard_unbound", _mock)
    raw = _post(client, sheet, "边说边画复盘一下近三个月的走势")

    assert "event: canvas_note" in raw
    assert '"kind": "unbound"' in raw
    # 图层必须被撤回：既没有画布动作，也不该留下 drawing_count
    assert "event: canvas_action" not in raw
    assert '"drawing_count": 0' in raw


def test_failed_stroke_is_reported_when_model_already_spoke(tmp_path: Path) -> None:
    """说了没画：模型已经开口说要画，这笔却没成，必须如实告诉用户原因."""
    rounds = {"n": 0}

    def _mock(request: httpx.Request) -> httpx.Response:
        rounds["n"] += 1
        if rounds["n"] == 1:
            return httpx.Response(200, json=_tool_round("我先画个箱体给你看。", "draw_unknown_brush", "{}"))
        return httpx.Response(
            200, json={"choices": [{"message": {"role": "assistant", "content": "结论如下。"}}]}
        )

    client, sheet = _make_client(tmp_path, "guard_failed", _mock)
    raw = _post(client, sheet, "边说边画复盘一下近三个月的走势")

    assert "event: canvas_note" in raw
    assert '"kind": "failed"' in raw
    assert "这一笔没画出来" in raw


def test_batch_mode_keeps_silent_tool_rounds(tmp_path: Path) -> None:
    """对照：batch 模式下工具轮不带文字是常态，不该被撤回."""
    rounds = {"n": 0}

    def _mock(request: httpx.Request) -> httpx.Response:
        rounds["n"] += 1
        if rounds["n"] == 1:
            return httpx.Response(200, json=_tool_round("", "draw_zone", ZONE_ARGS))
        return httpx.Response(
            200, json={"choices": [{"message": {"role": "assistant", "content": "结论如下。"}}]}
        )

    client, sheet = _make_client(tmp_path, "guard_batch", _mock)
    raw = _post(client, sheet, "帮我在图上画出箱体")

    assert "event: canvas_action" in raw
    assert '"kind": "unbound"' not in raw
