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
import os
from pathlib import Path
import re
from typing import Any

import httpx

from agent.canvas_tools import (
    CANVAS_TOOLS_SCHEMA,
    DESK_TOOLS_SCHEMA,
    build_deterministic_tool_calls_from_caliper,
    execute_canvas_tool,
    execute_desk_tool,
)
from agent.context_packet import build_canvas_state_packet, format_packet_for_prompt
from agent.desk_prompts import build_desk_system_prompt
from engine.structure_detector import build_structure_caliper
from providers.http_pool import get_http_client
from providers.us_equity import US_EQUITY_CATALOG, get_asset_profile, normalize_symbol
from storage.model_budget import check_site_call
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
1. 【先量卡尺后动笔 & 窗口边界零越界】：必须先调用 `inspect_structure_caliper` 获取 Python 算出的 `[window_start, window_end]`、Swing High/Low、完整 `gaps` 列表与 MM 坐标。**严格禁止编造或跨窗引用 `[window_start, window_end]` 之外的日期或未在 `gaps` 出现的缺口**。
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
    """标准 ReAct (Reason -> Act -> Observe -> Loop) 多轮循环，内置同参重复调用熔断器."""
    seen_round_signatures: set[str] = set()

    for round_idx in range(1, max(1, max_rounds) + 1):
        assistant_msg = llm_caller(messages, tools_schema)
        if not isinstance(assistant_msg, dict):
            return str(assistant_msg or "")

        tool_calls = assistant_msg.get("tool_calls") or []
        if not tool_calls:
            return str(assistant_msg.get("content") or "")

        # 熔断检查：防止模型陷入“重复以相同参数调用同一工具”死循环
        round_sig_items: list[tuple[str, str]] = []
        for tc in tool_calls:
            fn_blk = tc.get("function") or {}
            fn_name = str(fn_blk.get("name") or "")
            raw_args = fn_blk.get("arguments") or "{}"
            if isinstance(raw_args, str):
                try:
                    canonical = json.dumps(json.loads(raw_args) if raw_args.strip() else {}, sort_keys=True, ensure_ascii=False)
                except json.JSONDecodeError:
                    canonical = raw_args.strip()
            else:
                canonical = json.dumps(raw_args, sort_keys=True, ensure_ascii=False)
            round_sig_items.append((fn_name, canonical))
        round_sig = json.dumps(round_sig_items, ensure_ascii=False)

        if round_sig in seen_round_signatures:
            messages.append(
                {
                    "role": "system",
                    "content": "检测到重复工具调用，请勿再调用任何工具，直接基于现有观测结果给出简洁客观的最终结论。",
                }
            )
            final_msg = llm_caller(messages, [])
            final_txt = str((final_msg or {}).get("content") or "").strip()
            if final_txt:
                return final_txt
            return "已停止重复工具调用并收敛当前观测结果，请查看画布图层。"
        seen_round_signatures.add(round_sig)

        messages.append(assistant_msg)
        for tc_idx, tc in enumerate(tool_calls):
            fn_blk = tc.get("function") or {}
            fn_name = str(fn_blk.get("name") or "")
            obs_json = handle_single_tool_call(
                tool_call=tc,
                round_idx=round_idx,
                tool_dispatcher=tool_dispatcher,
                trace_steps=trace_steps,
                emitted_actions=emitted_actions,
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": str(tc.get("id") or f"call_{round_idx}_{tc_idx}"),
                    "name": fn_name,
                    "content": obs_json,
                }
            )

    last_content = ""
    for m in reversed(messages):
        if m.get("role") == "assistant" and m.get("content"):
            last_content = str(m["content"])
            break
    return last_content or "已完成多轮工具调度与工作台同步，请查看当前画布结构。"


class SiteQuotaError(RuntimeError):
    """Raised when the shared site free-tier quota is exhausted or model policy is violated."""


def _scrub_secret(text: str, secret: str) -> str:
    if not secret:
        return text
    return str(text).replace(secret, "***")


def _guarded_site_check(api_key: str, base_url: str, model: str) -> None:
    if api_key and api_key == os.getenv("SITE_OPENROUTER_KEY", ""):
        try:
            check_site_call(api_key, base_url, model)
        except Exception as exc:
            raise SiteQuotaError(_scrub_secret(str(exc), api_key)) from exc


def call_openai_compatible_with_tools(
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    tools_schema: list[dict[str, Any]],
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """向支持 Function Calling 的 OpenAI 兼容接口发起单轮对话，原样返回 message 字典（含 tool_calls 或 content）."""
    _guarded_site_check(api_key, base_url, model)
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
    if not tools_schema:
        payload.pop("tools", None)
        payload.pop("tool_choice", None)

    client = get_http_client() if transport is None else httpx.Client(transport=transport, timeout=45.0)
    try:
        resp = client.post(endpoint, headers=headers, json=payload, timeout=45.0)
        if resp.status_code >= 400:
            preview = _scrub_secret(resp.text[:240], api_key)
            raise RuntimeError(f"Function Calling HTTP {resp.status_code}: {preview}")
        body = resp.json()
    finally:
        if transport is not None:
            client.close()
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


def stream_openai_compatible_with_tools(
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    tools_schema: list[dict[str, Any]],
    *,
    on_token: Callable[[str], None] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Stream SSE chunks from OpenAI-compatible chat/completions while assembling tool_calls deltas."""
    final_msg: dict[str, Any] = {"role": "assistant", "content": ""}
    for kind, payload in _iter_live_round(
        base_url=base_url,
        api_key=api_key,
        model=model,
        messages=messages,
        tools_schema=tools_schema,
        transport=transport,
    ):
        if kind == "token" and on_token is not None:
            on_token(str(payload))
        elif kind == "message":
            final_msg = payload
    return final_msg


def _iter_live_round(
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    tools_schema: list[dict[str, Any]],
    *,
    transport: httpx.BaseTransport | None = None,
) -> Iterator[tuple[str, Any]]:
    """Yield live ('token', str) chunks as SSE frames arrive (or JSON fallback), ending with ('message', dict)."""
    _guarded_site_check(api_key, base_url, model)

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
        "stream": True,
    }
    if not tools_schema:
        payload.pop("tools", None)
        payload.pop("tool_choice", None)

    content_parts: list[str] = []
    tool_acc: dict[int, dict[str, Any]] = {}
    client = get_http_client() if transport is None else httpx.Client(transport=transport, timeout=45.0)
    try:
        with client.stream("POST", endpoint, headers=headers, json=payload, timeout=45.0) as resp:
            if resp.status_code >= 400:
                preview = _scrub_secret(resp.read().decode("utf-8", errors="replace")[:240], api_key)
                raise RuntimeError(f"Function Calling Stream HTTP {resp.status_code}: {preview}")

            ctype = resp.headers.get("content-type", "").lower()
            is_json_body = "json" in ctype and "event-stream" not in ctype
            if is_json_body:
                body = json.loads(resp.read().decode("utf-8"))
                choices = body.get("choices") or []
                msg = (choices[0].get("message") or {}) if choices else {}
                out: dict[str, Any] = {"role": "assistant", "content": msg.get("content") or ""}
                if msg.get("tool_calls"):
                    out["tool_calls"] = msg["tool_calls"]
                elif out["content"]:
                    yield ("token", str(out["content"]))
                yield ("message", out)
                return

            raw_json_fallback: list[str] = []
            for raw_line in resp.iter_lines():
                line = raw_line.strip()
                if not line:
                    continue
                if not raw_json_fallback and not tool_acc and not content_parts and line.startswith("{"):
                    raw_json_fallback.append(line)
                    continue
                if raw_json_fallback:
                    raw_json_fallback.append(line)
                    continue
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                pkt = json.loads(data_str)
                choices = pkt.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                piece = delta.get("content")
                if piece:
                    text = str(piece)
                    content_parts.append(text)
                    yield ("token", text)
                for tc in delta.get("tool_calls") or []:
                    idx = int(tc.get("index") or 0)
                    slot = tool_acc.setdefault(
                        idx,
                        {"id": tc.get("id") or f"call_{idx}", "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["function"]["name"] += str(fn["name"])
                    if fn.get("arguments"):
                        slot["function"]["arguments"] += str(fn["arguments"])

            if raw_json_fallback:
                body = json.loads("".join(raw_json_fallback))
                choices = body.get("choices") or []
                msg = (choices[0].get("message") or {}) if choices else {}
                out = {"role": "assistant", "content": msg.get("content") or ""}
                if msg.get("tool_calls"):
                    out["tool_calls"] = msg["tool_calls"]
                elif out["content"]:
                    yield ("token", str(out["content"]))
                yield ("message", out)
                return
    finally:
        if transport is not None:
            client.close()

    out = {"role": "assistant", "content": "".join(content_parts)}
    if tool_acc:
        out["tool_calls"] = [tool_acc[k] for k in sorted(tool_acc)]
    yield ("message", out)


def iter_live_react_tool_loop(
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    tools_schema: list[dict[str, Any]],
    tool_dispatcher: Callable[[str, dict[str, Any]], tuple[dict[str, Any], dict[str, Any] | None]],
    trace_steps: list[dict[str, Any]],
    emitted_actions: list[dict[str, Any]],
    max_rounds: int = 5,
    transport: httpx.BaseTransport | None = None,
) -> Iterator[tuple[str, Any]]:
    """Streaming ReAct loop: emits tool steps between rounds and live tokens during answer rounds."""
    seen_round_signatures: set[str] = set()
    final_parts: list[str] = []

    for round_idx in range(1, max_rounds + 1):
        round_tokens: list[str] = []
        assistant_msg: dict[str, Any] = {"role": "assistant", "content": ""}
        for kind, payload in _iter_live_round(
            base_url, api_key, model, messages, tools_schema, transport=transport
        ):
            if kind == "token":
                round_tokens.append(payload)
                yield ("token", payload)
            elif kind == "message":
                assistant_msg = payload

        tool_calls = assistant_msg.get("tool_calls") or []
        if not tool_calls:
            final_txt = str(assistant_msg.get("content") or "".join(round_tokens)).strip()
            yield ("final", final_txt)
            return

        round_sig_items = []
        for tc in tool_calls:
            fn_blk = tc.get("function") or {}
            fn_name = str(fn_blk.get("name") or "")
            raw_args = fn_blk.get("arguments") or "{}"
            try:
                canonical = json.dumps(
                    json.loads(raw_args) if isinstance(raw_args, str) and raw_args.strip() else (raw_args or {}),
                    sort_keys=True,
                    ensure_ascii=False,
                )
            except Exception:
                canonical = str(raw_args).strip()
            round_sig_items.append((fn_name, canonical))
        round_sig = json.dumps(round_sig_items, ensure_ascii=False)
        if round_sig in seen_round_signatures:
            messages.append(
                {
                    "role": "system",
                    "content": "检测到重复工具调用，请勿再调用任何工具，直接基于现有观测结果给出简洁客观的最终结论。",
                }
            )
            tail_tokens: list[str] = []
            for kind, payload in _iter_live_round(
                base_url, api_key, model, messages, [], transport=transport
            ):
                if kind == "token":
                    tail_tokens.append(payload)
                    yield ("token", payload)
            yield ("final", "".join(tail_tokens).strip() or "已停止重复工具调用并收敛当前观测结果。")
            return
        seen_round_signatures.add(round_sig)

        messages.append(assistant_msg)
        for tc_idx, tc in enumerate(tool_calls):
            fn_blk = tc.get("function") or {}
            fn_name = str(fn_blk.get("name") or "")
            obs_json = handle_single_tool_call(
                tool_call=tc,
                round_idx=round_idx,
                tool_dispatcher=tool_dispatcher,
                trace_steps=trace_steps,
                emitted_actions=emitted_actions,
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": str(tc.get("id") or f"call_{round_idx}_{tc_idx}"),
                    "name": fn_name,
                    "content": obs_json,
                }
            )
            yield ("tool_step", {"round": round_idx, "tool": fn_name})
        final_parts.extend(round_tokens)

    yield ("final", "".join(final_parts).strip() or "已完成多轮工具调度与工作台同步，请查看当前画布结构。")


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
    # 仅当卡尺真的识别出震荡箱体时才描述上下沿；否则按「证据不足不虚构」铁律显式说明缺省。
    if tr:
        default_s1 = (
            f"价格在 `{tr.get('start_time', '')}` 至 `{tr.get('end_time', '')}` 构筑宽幅震荡箱体 `TR_01`"
            f"（下沿 `${tr.get('low_price')}`，上沿 `${tr.get('high_price')}`，箱体高度 `${tr.get('height')}`）。{gap_clause}"
        )
    else:
        default_s1 = (
            "本窗口内未形成满足有效触碰次数的震荡箱体，故不输出 `TR_01` 的上下沿与箱体高度，"
            f"避免用模板默认值冒充真实边界。{gap_clause}"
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

    if tr:
        falsify_ref = f"箱体下沿 `${tr.get('low_price')}`"
    elif len(sup) >= 2:
        falsify_ref = f"最近有效波谷针尖 `${sup[1]['price']}`"
    else:
        falsify_ref = "窗口内最近一个有效波谷针尖"

    # 同理，突破柱与 MM 目标尺缺失时不得用 0 冒充刻度。
    if bo and mm:
        default_s3 = (
            f"`{bo.get('bar_time', '')}` 出现关键方向选择（收盘 `${bo.get('close')}`），"
            f"按等距目标测算尺 `MM` 给出客观参考刻度：`0% (${mm.get('0%')})` → `50% (${mm.get('50%')})` → `100% (${mm.get('100%')})`。\n"
            f"- **什么会改变这个判断？**：若后续常规收盘（`16:00 ET`）放量重新站回{falsify_ref} 且量比高于前20日均量，则破位延伸结构证伪。"
        )
    else:
        default_s3 = (
            "本窗口未出现带量能确认的方向选择 K 线，`MM` 等距目标尺不成立，"
            "因此不输出 0% / 50% / 100% 目标刻度。\n"
            f"- **什么会改变这个判断？**：若后续常规收盘（`16:00 ET`）放量重新站回{falsify_ref} 且量比高于前20日均量，则当前整理结论需要重估。"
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
            final_text = ""
            prim_sent = 0
            streamed_live_tokens: list[str] = []
            trace_sent = False
            for kind, val in iter_live_react_tool_loop(
                base_url=llm_cfg["base_url"],
                api_key=raw_key,
                model=llm_cfg["model"],
                messages=messages,
                tools_schema=CANVAS_TOOLS_SCHEMA,
                tool_dispatcher=_dispatcher,
                trace_steps=trace_steps,
                emitted_actions=emitted_actions,
                max_rounds=5,
                transport=transport,
            ):
                if kind == "tool_step":
                    # Immediately stream newly created canvas drawings to frontend between rounds
                    while prim_sent < len(drawings):
                        prim = drawings[prim_sent]
                        prim_sent += 1
                        yield {
                            "event": "canvas_action",
                            "data": {"step_index": int(prim.get("step_index") or 1), "primitive": prim},
                        }
                elif kind == "token":
                    if not trace_sent:
                        if not any(d.get("type") == "trendline" for d in drawings):
                            for item in build_deterministic_tool_calls_from_caliper(caliper):
                                _, prim = execute_canvas_tool(item["name"], item["arguments"], caliper, bars, drawings)
                                if prim and prim not in emitted_actions:
                                    emitted_actions.append(prim)
                        while prim_sent < len(drawings):
                            prim = drawings[prim_sent]
                            prim_sent += 1
                            yield {
                                "event": "canvas_action",
                                "data": {"step_index": int(prim.get("step_index") or 1), "primitive": prim},
                            }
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
                        trace_sent = True
                    streamed_live_tokens.append(val)
                    yield {"event": "token", "data": {"text": val}}
                elif kind == "final":
                    final_text = val

            if not trace_sent:
                if not any(d.get("type") == "trendline" for d in drawings):
                    for item in build_deterministic_tool_calls_from_caliper(caliper):
                        _, prim = execute_canvas_tool(item["name"], item["arguments"], caliper, bars, drawings)
                        if prim and prim not in emitted_actions:
                            emitted_actions.append(prim)
                while prim_sent < len(drawings):
                    prim = drawings[prim_sent]
                    prim_sent += 1
                    yield {
                        "event": "canvas_action",
                        "data": {"step_index": int(prim.get("step_index") or 1), "primitive": prim},
                    }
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
                replay_steps, assembled_md = build_structured_replay_steps(caliper, drawings, final_text)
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
            else:
                replay_steps, _ = build_structured_replay_steps(caliper, drawings, final_text)
                yield {
                    "event": "replay_plan",
                    "data": {
                        "snapshot_id": snapshot["snapshot_id"],
                        "as_of_bar_time": snapshot["as_of_bar_time"],
                        "steps": replay_steps,
                        "drawings": drawings,
                    },
                }
            yield {
                "event": "done",
                "data": {
                    "ok": True,
                    "mode": mode,
                    "snapshot_id": snapshot["snapshot_id"],
                    "drawing_count": len(drawings),
                },
            }
            return
        except NotImplementedError:
            raise
        except SiteQuotaError as q_exc:
            yield {"event": "error", "data": {"message": _scrub_secret(str(q_exc), raw_key)}}
            yield {"event": "done", "data": {"ok": False, "mode": "quota_blocked"}}
            return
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


def _extract_tickers_from_query(query: str, primary_symbol: str) -> list[str]:
    """从自然语言提问中提取除主标的外提到的对比美股/加密代码."""
    q = query or ""
    primary_norm, primary_tk = normalize_symbol(primary_symbol)
    found: list[str] = []

    known_tokens = {item["ticker"] for item in US_EQUITY_CATALOG} | {"BTC-USDT", "ETH-USDT", "SOL-USDT"}
    for m in re.findall(r"\b([A-Za-z]{2,5}(?:-USDT)?)\b", q.upper()):
        if m in known_tokens or m.endswith("-USDT"):
            ns, _ = normalize_symbol(m)
            if ns and ns != primary_norm and ns not in found:
                found.append(ns)
    for item in US_EQUITY_CATALOG:
        if item["name_zh"] in q or any(al in q.lower() for al in item["aliases"]):
            ns = f"US:{item['ticker']}"
            if ns != primary_norm and ns not in found:
                found.append(ns)
    for kw, okx_sym in (("比特币", "OKX:BTC-USDT"), ("以太坊", "OKX:ETH-USDT")):
        if kw in q and okx_sym != primary_norm and okx_sym not in found:
            found.append(okx_sym)
    return found[:4]


def _make_local_desk_llm_caller(
    symbol: str,
    timeframe: str,
    bars: list[dict[str, Any]],
    packet: dict[str, Any],
    user_query: str,
    action_deltas: list[dict[str, Any]],
    attachments: list[dict[str, str]],
) -> Callable[[list[dict[str, Any]], list[dict[str, Any]]], dict[str, Any]]:
    """免 Key 本地确定性 Copilot 模拟器：识别叠加对比 / 4宫格 / 风控线 / 清图 / 拖线点评意图并下发真实工具."""
    q = (user_query or "").strip()
    q_low = q.lower()
    planned_calls: list[dict[str, Any]] = []

    if any(k in q for k in ("清空画线", "清除画线", "隐藏画线", "还原底图", "清掉ai")):
        act = "hide" if "隐藏" in q else "clear"
        planned_calls.append({"name": "clear_or_toggle_replay_layer", "arguments": {"action": act}})
    else:
        if any(k in q_low for k in ("4宫格", "四宫格", "4个子图", "四个子图", "四周期", "分屏")):
            preset = "four_timeframes" if any(k in q for k in ("四周期", "共振", "多周期")) else "peer_leaders"
            extracted = _extract_tickers_from_query(q, symbol)
            if len(extracted) >= 2:
                panes = [{"symbol": symbol, "timeframe": timeframe}] + [
                    {"symbol": s, "timeframe": timeframe} for s in extracted[:3]
                ]
                planned_calls.append({"name": "set_workspace_grid", "arguments": {"layout": "2x2", "panes": panes}})
            else:
                planned_calls.append({"name": "set_workspace_grid", "arguments": {"layout": "2x2", "preset": preset}})

        if any(k in q for k in ("叠加", "同图", "对比", "加到")) and ("四宫格" not in q and "4宫格" not in q and "4个子图" not in q):
            if any(k in q for k in ("取消对比", "移除对比", "清空对比")):
                planned_calls.append({"name": "overlay_compare_series", "arguments": {"symbols": [], "clear": True}})
            else:
                targets = _extract_tickers_from_query(q, symbol) or ["US:QQQ"]
                planned_calls.append({"name": "overlay_compare_series", "arguments": {"symbols": targets}})

        if any(k in q for k in ("止损", "止盈", "风控线", "盈亏比")) and not action_deltas and bars:
            last_c = float(bars[-1]["close"])
            atr_v = float((packet.get("indicators") or {}).get("atr14") or max(last_c * 0.025, 1.0))
            stop_p = round(last_c - 1.5 * atr_v, 2)
            target_p = round(last_c + 3.2 * atr_v, 2)
            planned_calls.append(
                {
                    "name": "set_risk_plan_lines",
                    "arguments": {
                        "entry_price": round(last_c, 2),
                        "stop_price": stop_p,
                        "target_price": target_p,
                        "enabled": True,
                    },
                }
            )

        if any(k in q for k in ("画图", "画线", "画支撑", "画箱体", "结构复盘")):
            planned_calls.append({"name": "inspect_structure_caliper", "arguments": {"lookback": 68}})

    turn_box = {"turn": 0, "did_caliper": False}

    def _caller(messages: list[dict[str, Any]], tools_schema: list[dict[str, Any]]) -> dict[str, Any]:
        _ = tools_schema
        turn_box["turn"] += 1
        turn = turn_box["turn"]
        if turn == 1 and planned_calls:
            tcs = []
            for idx, item in enumerate(planned_calls):
                if item["name"] == "inspect_structure_caliper":
                    turn_box["did_caliper"] = True
                tcs.append(
                    {
                        "id": f"call_desk_{idx + 1:02d}",
                        "type": "function",
                        "function": {
                            "name": item["name"],
                            "arguments": json.dumps(item["arguments"], ensure_ascii=False),
                        },
                    }
                )
            return {"role": "assistant", "content": "", "tool_calls": tcs}

        if turn == 2 and turn_box["did_caliper"]:
            cal_obs: dict[str, Any] = {}
            for m in reversed(messages):
                if m.get("role") == "tool" and m.get("name") == "inspect_structure_caliper":
                    try:
                        cal_obs = json.loads(m.get("content") or "{}")
                    except Exception:
                        cal_obs = {}
                    break
            brushes = build_deterministic_tool_calls_from_caliper(cal_obs)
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
                    for idx, item in enumerate(brushes)
                ],
            }

        # 生成结合真实 <canvas_state_packet> 的确定性总结
        ind = packet.get("indicators") or {}
        last_bar = packet.get("last_closed_bar") or {}
        risk_eval = packet.get("risk_plan")
        deltas_txt = ""
        if action_deltas:
            last_d = action_deltas[-1]
            deltas_txt = f"- **人机共改实时感知**：已读取你的最新调整 `{last_d.get('summary') or json.dumps(last_d, ensure_ascii=False)}`。\n"
        risk_txt = ""
        if isinstance(risk_eval, dict) and risk_eval.get("ok"):
            risk_txt = (
                f"- **机械风控量化复算**：方向 `{risk_eval['direction']}` | 入场 `${risk_eval['entry_price']}` | "
                f"止损 `${risk_eval['stop_price']}` (`{risk_eval['stop_pct']}%`, `{risk_eval['stop_atr_multiple']}x ATR`) | "
                f"目标 `${risk_eval['target_price']}` | 盈亏比 **`{risk_eval['rr']}R`**（{'达标 ≥2R' if risk_eval['approved'] else risk_eval['reason']}）。\n"
                f"  - 结构评估：{risk_eval['structure_note']}\n"
            )
        att_txt = (
            f"- 📎 已接收多模态附件：`{', '.join(a.get('name', '媒体') for a in attachments)}`。\n"
            if attachments
            else ""
        )
        ws = packet.get("workspace_view") or {}
        ov_metrics = ws.get("compare_metrics") or []
        ov_txt = ""
        if ov_metrics:
            ov_parts = [
                f"`{m['symbol']}` ({m['period_return_pct']:+.2f}%, 相对主标的超额 `{m['alpha_vs_primary_pct']:+.2f}%`)"
                for m in ov_metrics
            ]
            ov_txt = f"- **同图 0% 归一化强弱对比**：{'；'.join(ov_parts)}。\n"

        summary = (
            f"> 💡 *当前为免 Key 本地确定性协同模式（已全量注入 `<canvas_state_packet>` 与工作台工具）；填入右上角连接中心 Key 即切换真大模型实时推理。*\n\n"
            f"### 1. 当前画布客观态势 (`{symbol} · {timeframe}`)\n"
            f"{att_txt}"
            f"- 最近已收盘（`{last_bar.get('time', '')}`）价格 **`{last_bar.get('close', '-')}`**，20日量比 `{last_bar.get('vol_ratio_20d', 1.0)}x`，"
            f"`ATR(14) = {ind.get('atr14', '-')}`，`MA20 = {ind.get('ma20', '-')}`，`MA60 = {ind.get('ma60', '-')}`（态势：`{ind.get('regime', '-')}`）。\n"
            f"{deltas_txt}{risk_txt}{ov_txt}\n"
            f"### 什么会改变这个判断？\n"
            f"- 若后续常规收盘放量跌破近邻波谷或有效站上上方关键缺口带，结构强弱评级将重新切换。"
        )
        return {"role": "assistant", "content": summary}

    return _caller


def stream_desk_copilot(
    *,
    db_path: str | Path,
    symbol: str,
    timeframe: str,
    sheet_name: str,
    bars: list[dict[str, Any]],
    user_query: str,
    isolated_history: list[dict[str, str]],
    bridged_sheets: list[str],
    llm_cfg: dict[str, Any],
    live_session: dict[str, Any] | None = None,
    workspace_context: dict[str, Any] | None = None,
    overlay_bars_map: dict[str, list[dict[str, Any]]] | None = None,
    selected_pin: dict[str, Any] | None = None,
    action_deltas: list[dict[str, Any]] | None = None,
    attachments: list[dict[str, str]] | None = None,
    sheet_id: str = "",
    thread_id: str = "",
    overlay_summarizer: Callable[[list[str]], list[dict[str, Any]]] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> Iterator[dict[str, Any]]:
    """统一工作台智能体入口：注入 CanvasStatePacket + 挂载 8 把工作台/画笔工具 + ReAct 自主决策."""
    norm_sym, _ = normalize_symbol(symbol)
    profile = get_asset_profile(norm_sym)
    caliper = build_structure_caliper(norm_sym, bars, lookback=min(68, len(bars))) if bars else {}
    packet = build_canvas_state_packet(
        norm_sym,
        timeframe,
        bars,
        live_session=live_session,
        caliper=caliper,
        workspace_context=workspace_context,
        overlay_bars_map=overlay_bars_map,
        selected_pin=selected_pin,
        action_deltas=action_deltas,
    )

    valid_atts = [a for a in (attachments or []) if a.get("data_url")]
    sys_prompt = build_desk_system_prompt(
        sheet_name=sheet_name,
        symbol=norm_sym,
        timeframe=timeframe,
        asset_profile=profile,
        has_deltas=bool(action_deltas),
        has_media=bool(valid_atts),
    )
    if bridged_sheets:
        sys_prompt += f"\n\n【显式跨表桥接】：本轮已按用户 @点名 只读注入工作表 `{', '.join(bridged_sheets)}` 的摘要。"

    packet_block = format_packet_for_prompt(packet)
    effective_query = (user_query or "").strip() or "请结合当前画布状态与附件进行客观分析。"
    user_text = f"{packet_block}\n\n用户问题：{effective_query}"

    has_audio = False
    if valid_atts:
        parts: list[dict[str, Any]] = [{"type": "text", "text": user_text}]
        for att in valid_atts:
            mime = str(att.get("mime_type") or "").lower()
            data_url = str(att.get("data_url") or "")
            if mime.startswith("video/"):
                parts.append({"type": "video_url", "video_url": {"url": data_url}})
            elif mime.startswith("audio/"):
                has_audio = True
                raw_b64 = data_url.split(",", 1)[-1]
                fmt = "wav" if "wav" in mime else "mp3"
                parts.append({"type": "input_audio", "input_audio": {"data": raw_b64, "format": fmt}})
            else:
                parts.append({"type": "image_url", "image_url": {"url": data_url}})
        user_msg_content: str | list[dict[str, Any]] = parts
    else:
        user_msg_content = user_text

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": sys_prompt},
        *isolated_history,
        {"role": "user", "content": user_msg_content},
    ]

    drawings: list[dict[str, Any]] = []
    workspace_actions: list[dict[str, Any]] = []
    trace_steps: list[dict[str, Any]] = []
    emitted_actions: list[dict[str, Any]] = []

    def _desk_dispatcher(fn_name: str, parsed_args: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        obs, prim, ws_act = execute_desk_tool(
            fn_name,
            parsed_args,
            caliper,
            bars,
            drawings,
            symbol=norm_sym,
            timeframe=timeframe,
            overlay_summarizer=overlay_summarizer,
        )
        if ws_act is not None:
            workspace_actions.append(ws_act)
        return obs, prim

    raw_key = (llm_cfg.get("api_key") or "").strip()
    target_model = llm_cfg.get("model", "deepseek-chat")
    base_url = llm_cfg.get("base_url", "")
    if valid_atts and "openrouter.ai" in base_url:
        low_m = target_model.lower()
        if has_audio and "omni" not in low_m:
            target_model = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"
        elif not any(k in low_m for k in ("vl", "omni", "gemini", "particle-1", "gpt-4o", "claude")):
            target_model = "nvidia/nemotron-3.5-super-vl:free"

    mode = "live_desk_react" if raw_key else "local_desk_preview"
    model_name = target_model if raw_key else "local-desk-2.0"

    final_text = ""
    if raw_key:
        ws_sent = 0
        prim_sent = 0
        trace_emitted = False
        snapshot_id = ""
        live_tokens: list[str] = []

        def _save_snap_if_needed() -> str:
            if drawings and bars:
                snap = save_canvas_snapshot(
                    db_path=db_path,
                    symbol=norm_sym,
                    timeframe=timeframe,
                    as_of_bar_time=str(bars[-1]["time"]),
                    ai_drawings=drawings,
                    user_fork_drawings=[],
                    sheet_id=sheet_id,
                    thread_id=thread_id,
                )
                return snap["snapshot_id"]
            return ""

        def _make_trace_event(sid: str) -> dict[str, Any]:
            return {
                "event": "trace",
                "data": {
                    "mode": mode,
                    "model": model_name,
                    "isolated_sheet": sheet_name,
                    "isolated_symbol": norm_sym,
                    "history_turns": len(isolated_history),
                    "bridged_sheets": bridged_sheets,
                    "attachment_count": len(valid_atts),
                    "react_rounds": max((s["round"] for s in trace_steps), default=0),
                    "tool_calls_executed": [s["tool"] for s in trace_steps],
                    "snapshot_id": sid,
                    "packet_bars": len(bars),
                    "deltas_consumed": len(action_deltas or []),
                },
            }

        try:
            for kind, val in iter_live_react_tool_loop(
                base_url=base_url,
                api_key=raw_key,
                model=target_model,
                messages=messages,
                tools_schema=DESK_TOOLS_SCHEMA,
                tool_dispatcher=_desk_dispatcher,
                trace_steps=trace_steps,
                emitted_actions=emitted_actions,
                max_rounds=5,
                transport=transport,
            ):
                if kind == "tool_step":
                    # Progressively emit actions between ReAct rounds!
                    while ws_sent < len(workspace_actions):
                        yield {"event": "workspace_action", "data": workspace_actions[ws_sent]}
                        ws_sent += 1
                    while prim_sent < len(drawings):
                        prim = drawings[prim_sent]
                        prim_sent += 1
                        yield {
                            "event": "canvas_action",
                            "data": {"step_index": int(prim.get("step_index") or 1), "primitive": prim},
                        }
                elif kind == "token":
                    if not trace_emitted:
                        snapshot_id = _save_snap_if_needed()
                        yield _make_trace_event(snapshot_id)
                        trace_emitted = True
                    live_tokens.append(val)
                    yield {"event": "token", "data": {"text": val}}
                elif kind == "final":
                    final_text = val

            while ws_sent < len(workspace_actions):
                yield {"event": "workspace_action", "data": workspace_actions[ws_sent]}
                ws_sent += 1
            while prim_sent < len(drawings):
                prim = drawings[prim_sent]
                prim_sent += 1
                yield {
                    "event": "canvas_action",
                    "data": {"step_index": int(prim.get("step_index") or 1), "primitive": prim},
                }
            if not trace_emitted:
                snapshot_id = _save_snap_if_needed()
                yield _make_trace_event(snapshot_id)
                yield {"event": "token", "data": {"text": final_text or "已完成多轮工具调度与工作台同步，请查看当前画布结构。"}}
            if drawings:
                steps, _ = build_structured_replay_steps(caliper, drawings, final_text)
                yield {
                    "event": "replay_plan",
                    "data": {
                        "snapshot_id": snapshot_id,
                        "as_of_bar_time": str(bars[-1]["time"]) if bars else "",
                        "steps": steps,
                        "drawings": drawings,
                    },
                }
            yield {
                "event": "done",
                "data": {
                    "ok": True,
                    "mode": mode,
                    "snapshot_id": snapshot_id,
                    "drawing_count": len(drawings),
                    "workspace_action_count": len(workspace_actions),
                },
            }
            return
        except SiteQuotaError as q_exc:
            yield {"event": "error", "data": {"message": _scrub_secret(str(q_exc), raw_key)}}
            yield {"event": "done", "data": {"ok": False, "mode": "quota_blocked"}}
            return
        except Exception as exc:
            mode = f"fallback_desk ({type(exc).__name__})"
            final_text = run_react_tool_loop(
                messages=messages,
                tools_schema=DESK_TOOLS_SCHEMA,
                llm_caller=_make_local_desk_llm_caller(
                    norm_sym, timeframe, bars, packet, effective_query, action_deltas or [], valid_atts
                ),
                tool_dispatcher=_desk_dispatcher,
                trace_steps=trace_steps,
                emitted_actions=emitted_actions,
                max_rounds=5,
            )
    else:
        final_text = run_react_tool_loop(
            messages=messages,
            tools_schema=DESK_TOOLS_SCHEMA,
            llm_caller=_make_local_desk_llm_caller(
                norm_sym, timeframe, bars, packet, effective_query, action_deltas or [], valid_atts
            ),
            tool_dispatcher=_desk_dispatcher,
            trace_steps=trace_steps,
            emitted_actions=emitted_actions,
            max_rounds=5,
        )

    snapshot_id = ""
    if drawings and bars:
        snap = save_canvas_snapshot(
            db_path=db_path,
            symbol=norm_sym,
            timeframe=timeframe,
            as_of_bar_time=str(bars[-1]["time"]),
            ai_drawings=drawings,
            user_fork_drawings=[],
            sheet_id=sheet_id,
            thread_id=thread_id,
        )
        snapshot_id = snap["snapshot_id"]

    yield {
        "event": "trace",
        "data": {
            "mode": mode,
            "model": model_name,
            "isolated_sheet": sheet_name,
            "isolated_symbol": norm_sym,
            "history_turns": len(isolated_history),
            "bridged_sheets": bridged_sheets,
            "attachment_count": len(valid_atts),
            "react_rounds": max((s["round"] for s in trace_steps), default=0),
            "tool_calls_executed": [s["tool"] for s in trace_steps],
            "snapshot_id": snapshot_id,
            "packet_bars": len(bars),
            "deltas_consumed": len(action_deltas or []),
        },
    }

    for ws_act in workspace_actions:
        yield {"event": "workspace_action", "data": ws_act}

    for prim in drawings:
        yield {
            "event": "canvas_action",
            "data": {"step_index": int(prim.get("step_index") or 1), "primitive": prim},
        }

    if drawings:
        steps, _ = build_structured_replay_steps(caliper, drawings, final_text)
        yield {
            "event": "replay_plan",
            "data": {
                "snapshot_id": snapshot_id,
                "as_of_bar_time": str(bars[-1]["time"]) if bars else "",
                "steps": steps,
                "drawings": drawings,
            },
        }

    yield {"event": "token", "data": {"text": final_text}}
    yield {
        "event": "done",
        "data": {
            "ok": True,
            "mode": mode,
            "snapshot_id": snapshot_id,
            "drawing_count": len(drawings),
            "workspace_action_count": len(workspace_actions),
        },
    }
