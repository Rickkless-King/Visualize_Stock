"""流式 Function Calling 与生成器版 ReAct 的契约测试.

为什么单独建文件：`test_workbench_v2.py` 里的 MockTransport 返回的是非流式 JSON，
只覆盖了「兼容分支」。这里专门锁住真正的 SSE 路径：增量下发、思考链字段归一化、
tool_calls 按 index 分片拼接，以及生成器版 ReAct 的事件顺序。
"""

from __future__ import annotations

import json

import httpx

from agent.orchestrator import (
    call_openai_compatible_with_tools,
    iter_openai_compatible_with_tools,
    iter_react_tool_loop,
)


def _sse_response(frames: list[dict]) -> httpx.Response:
    body = "".join(f"data: {json.dumps(f, ensure_ascii=False)}\n\n" for f in frames) + "data: [DONE]\n\n"
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=body)


def test_stream_assembles_content_reasoning_and_fragmented_tool_calls() -> None:
    frames = [
        {"choices": [{"delta": {"reasoning": "先看结构"}}]},
        {"choices": [{"delta": {"content": "我来"}}]},
        {"choices": [{"delta": {"content": "看看"}}]},
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "inspect_structure_caliper", "arguments": '{"look'},
                            }
                        ]
                    }
                }
            ]
        },
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": 'back":68}'}}]}}]},
    ]
    transport = httpx.MockTransport(lambda _req: _sse_response(frames))

    events = list(
        iter_openai_compatible_with_tools(
            base_url="https://example.com/v1",
            api_key="sk-test",
            model="test-model",
            messages=[{"role": "user", "content": "hi"}],
            tools_schema=[{"type": "function", "function": {"name": "inspect_structure_caliper"}}],
            transport=transport,
        )
    )

    deltas = [e["data"] for e in events if e["event"] == "delta"]
    assert {"kind": "reasoning", "text": "先看结构"} in deltas
    assert [d["text"] for d in deltas if d["kind"] == "content"] == ["我来", "看看"]

    message = events[-1]["data"]
    assert events[-1]["event"] == "assistant_message"
    assert message["content"] == "我来看看"
    assert message["reasoning_content"] == "先看结构"
    assert message["tool_calls"][0]["id"] == "call_1"
    assert message["tool_calls"][0]["function"]["name"] == "inspect_structure_caliper"
    assert json.loads(message["tool_calls"][0]["function"]["arguments"]) == {"lookback": 68}


def test_non_stream_json_body_falls_back_cleanly() -> None:
    body = {"choices": [{"message": {"role": "assistant", "content": "老接口返回"}}]}
    transport = httpx.MockTransport(lambda _req: httpx.Response(200, json=body))

    msg = call_openai_compatible_with_tools(
        base_url="https://example.com/v1",
        api_key="sk-test",
        model="test-model",
        messages=[{"role": "user", "content": "hi"}],
        tools_schema=[],
        transport=transport,
    )
    assert msg["content"] == "老接口返回"


def test_iter_react_tool_loop_emits_thinking_tool_step_then_final() -> None:
    rounds = {"n": 0}

    def _streamer(msgs, schemas):
        _ = msgs, schemas
        rounds["n"] += 1
        if rounds["n"] == 1:
            yield {"event": "delta", "data": {"kind": "reasoning", "text": "想一想"}}
            yield {
                "event": "assistant_message",
                "data": {
                    "role": "assistant",
                    "content": "",
                    "reasoning_content": "想一想",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {"name": "inspect_structure_caliper", "arguments": "{}"},
                        }
                    ],
                },
            }
        else:
            yield {"event": "delta", "data": {"kind": "content", "text": "结论"}}
            yield {"event": "assistant_message", "data": {"role": "assistant", "content": "结论"}}

    trace: list[dict] = []
    actions: list[dict] = []
    events = list(
        iter_react_tool_loop(
            messages=[{"role": "user", "content": "hi"}],
            tools_schema=[{"type": "function", "function": {"name": "inspect_structure_caliper"}}],
            llm_streamer=_streamer,
            tool_dispatcher=lambda _name, _args: ({"ok": True}, None),
            trace_steps=trace,
            emitted_actions=actions,
            max_rounds=5,
        )
    )

    kinds = [e["event"] for e in events]
    assert kinds[0] == "thinking"
    assert "tool_step" in kinds
    assert kinds[-1] == "final"
    assert events[-1]["data"]["text"] == "结论"
    assert trace[0]["tool"] == "__reasoning__"
    assert rounds["n"] == 2


def test_repeated_tool_signature_still_breaks_loop_in_generator_version() -> None:
    """熔断必须与旧版逐行一致：第 2 轮同参重复时立刻收敛，不再执行工具。"""

    def _streamer(msgs, schemas):
        _ = msgs
        if schemas:
            yield {
                "event": "assistant_message",
                "data": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {"name": "inspect_structure_caliper", "arguments": '{"lookback":68}'},
                        }
                    ],
                },
            }
        else:
            yield {"event": "assistant_message", "data": {"role": "assistant", "content": "已收敛"}}

    trace: list[dict] = []
    events = list(
        iter_react_tool_loop(
            messages=[{"role": "user", "content": "hi"}],
            tools_schema=[{"type": "function"}],
            llm_streamer=_streamer,
            tool_dispatcher=lambda _name, _args: ({"ok": True}, None),
            trace_steps=trace,
            emitted_actions=[],
            max_rounds=5,
        )
    )

    assert events[-1]["data"]["text"] == "已收敛"
    assert len(trace) == 1
