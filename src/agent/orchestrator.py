"""Stage 03 · 右侧 Agent 2.0 编排器：渐进式 Skill 挂载 + Function Calling + 多轮 ReAct 边说边画.

从 Stage 02 (Agent 1.0 单步受控提示词注入) 到 Stage 03 (Agent 2.0) 的四大架构跃迁：
1. 工具函数显式注册 (`tools=CANVAS_TOOLS_SCHEMA`)：大模型不再只能吐纯文本，而是拥有侦察卡尺与 5 把标准几何画笔工具；
2. 渐进式 Skill 挂载 (`load_progressive_skill_prompt`)：仅当识别到结构复盘/画图意图时才挂载 `skills/playbooks/price_action_replay.md`，避免无关闲聊污染上下文并最大化前缀缓存命中率；
3. 真多轮 ReAct 闭环 (`run_react_tool_loop`)：Round 1 模型请求调 `inspect_structure_caliper` -> Python 算出精确拐点塞回 `role="tool"` -> Round 2 模型据此调 5 把几何画笔 -> Python 吸附针尖并塞回结果 -> Round 3 模型输出与图层 1:1 绑定的三步解读；
4. 句子级聚光灯联动 (`replay_steps` + `linked_ids`)：每段讲解绑定对应画笔图层 ID，前端点击哪句话即高亮哪组线条锚点、其余淡化！
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
import json
from pathlib import Path
from typing import Any

import httpx

from agent.canvas_tools import (
    CANVAS_TOOLS_SCHEMA,
    build_deterministic_tool_calls_from_caliper,
    execute_canvas_tool,
)
from engine.structure_detector import build_structure_caliper
from storage.snapshot_store import save_canvas_snapshot

PLAYBOOK_REPLAY_PATH = (
    Path(__file__).resolve().parents[2] / "skills" / "playbooks" / "price_action_replay.md"
)
PRIVATE_REPLAY_EXTRA_PATH = (
    Path(__file__).resolve().parents[2] / "skills" / "private" / "price_action_advanced.md"
)

REPLAY_TRIGGER_KEYWORDS = (
    "边说边画",
    "边讲边画",
    "分三步",
    "分步",
    "价格行为",
    "走势结构",
    "复盘近",
    "近三个月",
    "画支撑",
    "画箱体",
    "画趋势线",
    "体验一次复盘",
)

CORE_AGENT2_GUARDRAILS = """你是 Visualize_Stock 右侧的投研结构协同智能体（Copilot Agent 2.0）。
顶层铁律：
1. 【先量卡尺后动笔】：必须先调用 `inspect_structure_caliper` 获取 Python 算出的精确 Swing High/Low、缺口带与 MM 坐标，严禁凭空捏造价格悬空画线。
2. 【分三步执笔】：按 step_index=1（背景条+箱体/缺口）、step_index=2（波谷支撑趋势线）、step_index=3（突破柱箭头+MM目标尺）调用画笔工具。
3. 【严禁荐股喊单】：不给买卖指令，末尾固定附『### 什么会改变这个判断？』给出可证伪条件。"""


def is_structure_replay_intent(user_query: str) -> bool:
    """判断用户提问是否触发 Agent 2.0『边说边画价格行为结构复盘』技能."""
    # 为什么这么写：先用零延迟关键词分流日常追问与结构画图请求，避免普通问答误挂载画图剧本与工具链。
    q = (user_query or "").strip().lower()
    if not q:
        return False
    return any(kw in q for kw in REPLAY_TRIGGER_KEYWORDS)


def load_progressive_skill_prompt(user_query: str) -> tuple[str, str]:
    """三级渐进式披露：固定前缀门神 + 按需挂载 price_action_replay.md 微剧本."""
    # 为什么这么写：把固定护栏置顶吃满前缀 Prompt Cache，只在识别到画图意图时按需拼接微剧本，防止无关场景 Token 膨胀。
    if not is_structure_replay_intent(user_query):
        return CORE_AGENT2_GUARDRAILS, "core_only"

    parts = [CORE_AGENT2_GUARDRAILS]
    skill_tag = "price_action_replay_v1"
    if PLAYBOOK_REPLAY_PATH.exists():
        parts.append(PLAYBOOK_REPLAY_PATH.read_text(encoding="utf-8").strip())
    if PRIVATE_REPLAY_EXTRA_PATH.exists():
        extra = PRIVATE_REPLAY_EXTRA_PATH.read_text(encoding="utf-8").strip()
        if extra:
            parts.append(extra)
    return "\n\n".join(parts), skill_tag


def handle_single_tool_call(
    tool_call: dict[str, Any],
    round_idx: int,
    tool_dispatcher: Callable[[str, dict[str, Any]], tuple[dict[str, Any], dict[str, Any] | None]],
    trace_steps: list[dict[str, Any]],
    emitted_actions: list[dict[str, Any]],
) -> str:
    """解析单条 tool_call 的 JSON 参数，交由 Python 几何工具执行，并记录画布动作与轨迹（已写好供直接调用）."""
    # 为什么这么写：隔离 LLM 返回畸形 JSON 参数的解析防御、轨迹审计与画布指令收集，让多轮 ReAct 主循环保持干净易读。
    fn_block = tool_call.get("function") or {}
    fn_name = str(fn_block.get("name") or "")
    raw_args = fn_block.get("arguments") or "{}"
    if isinstance(raw_args, str):
        try:
            parsed_args = json.loads(raw_args) if raw_args.strip() else {}
        except json.JSONDecodeError:
            parsed_args = {}
    elif isinstance(raw_args, dict):
        parsed_args = raw_args
    else:
        parsed_args = {}

    obs_dict, drawing_prim = tool_dispatcher(fn_name, parsed_args)
    trace_steps.append(
        {
            "round": round_idx,
            "tool": fn_name,
            "ok": bool(obs_dict.get("ok", True)),
            "drawing_id": drawing_prim["id"] if drawing_prim else None,
        }
    )
    if drawing_prim is not None:
        emitted_actions.append(drawing_prim)
    return json.dumps(obs_dict, ensure_ascii=False)


# =====================================================================
# Step 3.2b 核心关卡（【红区全函数盲写】）：run_react_tool_loop
# =====================================================================
def run_react_tool_loop(
    messages: list[dict[str, Any]],
    tools_schema: list[dict[str, Any]],
    llm_caller: Callable[[list[dict[str, Any]], list[dict[str, Any]]], dict[str, Any]],
    tool_dispatcher: Callable[[str, dict[str, Any]], tuple[dict[str, Any], dict[str, Any] | None]],
    trace_steps: list[dict[str, Any]],
    emitted_actions: list[dict[str, Any]],
    max_rounds: int = 5,
) -> str:
    """标准 ReAct (Reason -> Act -> Observe -> Loop) 多轮循环：将本轮工具执行结果塞回下一轮 messages.

    🔗 全链路位置：
      右侧发起结构复盘 -> stream_price_action_replay() 调用我 -> 驱动模型与 Python 卡尺/5把画笔多轮交互，直到输出最终解读。

    📋 函数契约（只看签名与测试，从零独立实现整个循环）：
      - 每轮调用 llm_caller(messages, tools_schema) 获取 assistant_msg；
      - 若 assistant_msg 不含 tool_calls，说明模型准备好总结，直接返回其文本 content；
      - 若含 tool_calls：先把 assistant_msg 追加进 messages，再逐条调 handle_single_tool_call(...) 拿到 obs_json，
        按 OpenAI 规范追加 {"role": "tool", "tool_call_id": ..., "name": ..., "content": obs_json} 喂给下一轮；
      - 最多运行 max_rounds 轮（防死循环与 Token 失控），超限则返回兜底文本。

    🧭 挖空四选三自检清单：
      1. [边界与防失控] 为什么必须限制 max_rounds？若满 max_rounds 仍未结束怎么安全返回？
      2. [接口契约] 为什么塞回 role="tool" 前必须先把包含 tool_calls 的 assistant_msg 放进 messages？tool_call_id 漏传会怎样？
      3. [容错处理] assistant_msg.get("tool_calls") 或 content 为 None 时如何避免报错？
    """
    raise NotImplementedError("Stage 03 · Step 3.2 盲写挑战：请只看签名与测试，从零实现 run_react_tool_loop() 多轮 ReAct 闭环")


def call_openai_compatible_with_tools(
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    tools_schema: list[dict[str, Any]],
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """向支持 Function Calling 的 OpenAI 兼容接口发起单轮对话，原样返回 message 字典（含 tool_calls 或 content）."""
    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "http://127.0.0.1:8000",
        "X-Title": "Visualize_Stock",
    }
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "tools": tools_schema,
        "tool_choice": "auto",
        "temperature": 0.2,
    }
    with httpx.Client(transport=transport, timeout=45.0) as client:
        resp = client.post(endpoint, headers=headers, json=payload)
        if resp.status_code >= 400:
            preview = resp.text[:240]
            raise RuntimeError(f"Function Calling HTTP {resp.status_code}: {preview}")
        body = resp.json()
    choices = body.get("choices") or []
    if not choices:
        return {"role": "assistant", "content": ""}
    msg = choices[0].get("message") or {}
    out: dict[str, Any] = {
        "role": "assistant",
        "content": msg.get("content") or "",
    }
    if msg.get("tool_calls"):
        out["tool_calls"] = msg["tool_calls"]
    return out


def build_structured_replay_steps(
    caliper: dict[str, Any],
    drawings: list[dict[str, Any]],
    final_markdown: str = "",
) -> tuple[list[dict[str, Any]], str]:
    """将画布上的几何图层与三段讲解文字按 step_index=1/2/3 绑定 linked_ids，供前端分步揭晓与点击聚光灯高亮."""
    step1_ids = [d["id"] for d in drawings if int(d.get("step_index") or 1) == 1]
    step2_ids = [d["id"] for d in drawings if int(d.get("step_index") or 1) == 2]
    step3_ids = [d["id"] for d in drawings if int(d.get("step_index") or 1) == 3]

    tr = caliper.get("trading_range") or {}
    gaps = caliper.get("gaps") or []
    sup = caliper.get("support_pair") or []
    bo = caliper.get("breakout_bar") or {}
    mm = (caliper.get("measured_move") or {}).get("levels_detail") or {}

    gap_clause = (
        f"期间 `{gaps[0]['gap_bar_time']}` 留下的 `{gaps[0]['id']}` 缺口带（`${gaps[0]['low_price']}~${gaps[0]['high_price']}`）"
        f"{'已被后续回踩回补' if gaps[0]['filled'] else '至今未完全回补，构成关键强弱分水岭'}。"
        if gaps
        else "区间内多空交替测试上下边界。"
    )
    default_s1 = (
        f"价格在 `{tr.get('start_time', '')}` 至 `{tr.get('end_time', '')}` 构筑宽幅震荡箱体 `TR_01`"
        f"（下沿 `${tr.get('low_price', 0)}`，上沿 `${tr.get('high_price', 0)}`，箱体高度 `${tr.get('height', 0)}`）。{gap_clause}"
    )
    if len(sup) >= 2:
        default_s2 = (
            f"连接局部波谷 `{sup[0]['id']} ({sup[0]['time']} 针尖 ${sup[0]['price']})` 与 "
            f"`{sup[1]['id']} ({sup[1]['time']} 针尖 ${sup[1]['price']})` 画出主支撑趋势线"
            f"（注：`{sup[1]['id']}` 需待右侧 `{sup[1].get('confirmed_time', '')}` 收盘才正式确认；"
            f"你可直接用鼠标拖动第二个圆点锚点到隔壁长下影线，测试不同画法的破位分歧日！）。"
        )
    else:
        default_s2 = "沿阶段低点针尖连出动态支撑参考线，可在左图直接拖拽端点验证不同主观斜率。"

    default_s3 = (
        f"`{bo.get('bar_time', '')}` 出现关键方向选择（收盘 `${bo.get('close', 0)}`），"
        f"按等距目标测算尺 `MM` 给出客观参考刻度：`0% (${mm.get('0%', 0)})` → `50% (${mm.get('50%', 0)})` → `100% (${mm.get('100%', 0)})`。\n"
        f"- **什么会改变这个判断？**：若后续常规收盘（`16:00 ET`）放量重新站回箱体下沿 `${tr.get('low_price', 0)}` 且量比高于前20日均量，则破位延伸结构证伪。"
    )

    # 若真实大模型输出了三段 Markdown，则优先提取模型原文并与 linked_ids 绑定
    s1_txt, s2_txt, s3_txt = default_s1, default_s2, default_s3
    if final_markdown.strip() and "Step 2" in final_markdown and "Step 3" in final_markdown:
        chunks = [c.strip() for c in final_markdown.split("### ") if c.strip()]
        step_chunks = [c for c in chunks if c.lower().startswith("step ")]
        falsify_chunks = [c for c in chunks if "什么会改变" in c]
        if len(step_chunks) >= 3:
            s1_txt = step_chunks[0].split("\n", 1)[-1].strip() or default_s1
            s2_txt = step_chunks[1].split("\n", 1)[-1].strip() or default_s2
            s3_body = step_chunks[2].split("\n", 1)[-1].strip() or default_s3
            if falsify_chunks:
                f_body = falsify_chunks[0].split("\n", 1)[-1].strip()
                s3_txt = f"{s3_body}\n\n**什么会改变这个判断？**\n{f_body}"
            else:
                s3_txt = s3_body

    steps = [
        {
            "step_index": 1,
            "title": "Step 1 · 背景定调与震荡箱体 / 缺口带",
            "text": s1_txt,
            "linked_ids": step1_ids,
        },
        {
            "step_index": 2,
            "title": "Step 2 · 波谷针尖支撑线（可拖锚点较真）",
            "text": s2_txt,
            "linked_ids": step2_ids,
        },
        {
            "step_index": 3,
            "title": "Step 3 · 突破确认柱与 0%/50%/100% MM 目标尺",
            "text": s3_txt,
            "linked_ids": step3_ids,
        },
    ]

    assembled_md = (
        final_markdown.strip()
        if final_markdown.strip()
        else "\n\n".join(f"### {st['title']}\n{st['text']}" for st in steps)
    )
    return steps, assembled_md


def _make_local_deterministic_llm_caller(caliper: dict[str, Any]) -> Callable[[list[dict[str, Any]], list[dict[str, Any]]], dict[str, Any]]:
    """免 Key 本地确定性 ReAct 模拟器：严格走满『第1轮查卡尺 -> 第2轮调5把画笔 -> 第3轮总结收尾』三轮闭环."""
    planned_brushes = build_deterministic_tool_calls_from_caliper(caliper)
    state_counter = {"turn": 0}

    def _caller(messages: list[dict[str, Any]], tools_schema: list[dict[str, Any]]) -> dict[str, Any]:
        _ = (messages, tools_schema)
        state_counter["turn"] += 1
        turn = state_counter["turn"]
        if turn == 1:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_caliper_01",
                        "type": "function",
                        "function": {"name": "inspect_structure_caliper", "arguments": json.dumps({"lookback": 68})},
                    }
                ],
            }
        if turn == 2:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": f"call_brush_{idx + 1:02d}",
                        "type": "function",
                        "function": {
                            "name": item["name"],
                            "arguments": json.dumps(item["arguments"], ensure_ascii=False),
                        },
                    }
                    for idx, item in enumerate(planned_brushes)
                ],
            }
        return {"role": "assistant", "content": ""}

    return _caller


def stream_price_action_replay(
    db_path: str | Path,
    symbol: str,
    timeframe: str,
    bars: list[dict[str, Any]],
    user_query: str,
    llm_cfg: dict[str, Any],
    sheet_id: str = "",
    thread_id: str = "",
    lookback: int = 68,
    transport: httpx.BaseTransport | None = None,
) -> Iterator[dict[str, Any]]:
    """运行 Agent 2.0 多轮 ReAct 边说边画复盘，依次推送 trace -> canvas_action* -> replay_plan -> token -> done."""
    caliper = build_structure_caliper(symbol, bars, lookback=lookback)
    effective_query = user_query.strip() or f"把 {symbol} 近三个月走势分三步边讲边画给我"
    system_prompt, skill_tag = load_progressive_skill_prompt(effective_query)

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": (
                f"当前画布标的：`{symbol}`（周期 `{timeframe}`，最新 K 线 `{caliper.get('as_of_bar_time')}`）。\n"
                f"用户请求：{effective_query}\n"
                f"请严格先调用 `inspect_structure_caliper` 读取精确拐点卡尺，再分三步调用几何画笔工具，最后给出三段式结构复盘与证伪条件。"
            ),
        },
    ]

    drawings: list[dict[str, Any]] = []
    trace_steps: list[dict[str, Any]] = []
    emitted_actions: list[dict[str, Any]] = []

    def _dispatcher(tool_name: str, tool_args: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        return execute_canvas_tool(tool_name, tool_args, caliper, bars, drawings)

    raw_key = (llm_cfg.get("api_key") or "").strip()
    mode = "live_llm_react" if raw_key else "local_react_preview"
    model_name = llm_cfg.get("model", "deepseek-chat") if raw_key else "local-agent2-react"

    if raw_key:
        try:
            final_text = run_react_tool_loop(
                messages=messages,
                tools_schema=CANVAS_TOOLS_SCHEMA,
                llm_caller=lambda msgs, schemas: call_openai_compatible_with_tools(
                    base_url=llm_cfg["base_url"],
                    api_key=raw_key,
                    model=llm_cfg["model"],
                    messages=msgs,
                    tools_schema=schemas,
                    transport=transport,
                ),
                tool_dispatcher=_dispatcher,
                trace_steps=trace_steps,
                emitted_actions=emitted_actions,
                max_rounds=5,
            )
        except NotImplementedError:
            raise
        except Exception as exc:
            # 若个别免费视觉端点暂不支持 tools 字段，自动平滑切换本地卡尺工具链保障边说边画不中断
            mode = f"fallback_react ({type(exc).__name__})"
            final_text = run_react_tool_loop(
                messages=messages,
                tools_schema=CANVAS_TOOLS_SCHEMA,
                llm_caller=_make_local_deterministic_llm_caller(caliper),
                tool_dispatcher=_dispatcher,
                trace_steps=trace_steps,
                emitted_actions=emitted_actions,
                max_rounds=5,
            )
    else:
        final_text = run_react_tool_loop(
            messages=messages,
            tools_schema=CANVAS_TOOLS_SCHEMA,
            llm_caller=_make_local_deterministic_llm_caller(caliper),
            tool_dispatcher=_dispatcher,
            trace_steps=trace_steps,
            emitted_actions=emitted_actions,
            max_rounds=5,
        )

    # 若外部模型只调了部分画笔，自动补齐缺失的标准三步图层，确保分步聚光灯与拖拽锚点 100% 可用
    if not any(d.get("type") == "trendline" for d in drawings):
        for item in build_deterministic_tool_calls_from_caliper(caliper):
            _, prim = execute_canvas_tool(item["name"], item["arguments"], caliper, bars, drawings)
            if prim and prim not in emitted_actions:
                emitted_actions.append(prim)

    replay_steps, assembled_md = build_structured_replay_steps(caliper, drawings, final_text)

    # 自动保存时间胶囊快照 (CanvasSnapshot) 存入本地 SQLite
    snapshot = save_canvas_snapshot(
        db_path=db_path,
        symbol=symbol,
        timeframe=timeframe,
        as_of_bar_time=str(caliper.get("as_of_bar_time") or (bars[-1]["time"] if bars else "")),
        ai_drawings=drawings,
        user_fork_drawings=[],
        sheet_id=sheet_id,
        thread_id=thread_id,
    )

    yield {
        "event": "trace",
        "data": {
            "mode": mode,
            "model": model_name,
            "skill_mounted": skill_tag,
            "react_rounds": max((s["round"] for s in trace_steps), default=1),
            "tool_calls_executed": [s["tool"] for s in trace_steps],
            "snapshot_id": snapshot["snapshot_id"],
            "as_of_bar_time": snapshot["as_of_bar_time"],
        },
    }

    for prim in drawings:
        yield {
            "event": "canvas_action",
            "data": {
                "step_index": int(prim.get("step_index") or 1),
                "primitive": prim,
            },
        }

    yield {
        "event": "replay_plan",
        "data": {
            "snapshot_id": snapshot["snapshot_id"],
            "as_of_bar_time": snapshot["as_of_bar_time"],
            "steps": replay_steps,
            "drawings": drawings,
        },
    }

    yield {"event": "token", "data": {"text": assembled_md}}
    yield {
        "event": "done",
        "data": {
            "ok": True,
            "mode": mode,
            "snapshot_id": snapshot["snapshot_id"],
            "drawing_count": len(drawings),
        },
    }
