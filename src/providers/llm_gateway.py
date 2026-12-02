"""Stage 02 · 右侧 Agent 1.0 模型网关：《异动归因剧本》、防倒果为因时间锁与 SSE 流式推送.

设计铁律（对齐 docs/ARCHITECTURE.md 与 docs/PRODUCT_VISION.md）：
1. 固定代码先审时间戳，大模型后写归因：Python 必须先硬核对比「公告发布时间 announcement_et」与「价格异动起点 move_start_et」；若公告晚于下跌/异动起点，强制注入防倒果为因警告，严禁事后强行找补。
2. 强制反向泼冷水：每次图钉归因底部固定要求输出「什么会改变这个判断？」（可证伪条件），严禁喊单荐股。
3. 开箱即用 + BYOK 无缝升舱：填入 DeepSeek / Qwen / OpenAI 兼容 Key 后走真实大模型流式推理；未填 Key 时提供透明标注的本地确定性规则预览流，确保零门槛可体验。
"""

from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
from typing import Any

import httpx

PRIVATE_PLAYBOOK_PATH = (
    Path(__file__).resolve().parents[2] / "skills" / "private" / "pin_attribution.md"
)

BASE_ATTRIBUTION_SYSTEM_PROMPT = """你是 Visualize_Stock 右侧坐镇的理性投研风控助手（Copilot Agent 1.0）。
请严格遵守以下四条铁律解读用户点击的 K 线事件图钉：
1. 【零幻觉算术】：所有跳空幅度、成交量、前20周期均量及 P10~P90 参考带数字必须 100% 引用输入卡片中的客观事实，严禁自行编造价格或财务数字。
2. 【严防倒果为因】：仔细核查系统传入的「时间线核验结论」。若公告/传闻发布时间晚于价格异动起点，必须第一句明确指出“单凭该晚点消息无法解释前半段走势”，拒绝事后诸葛亮式强行归因。
3. 【严禁荐股喊单】：绝不给出“建议买入/抄底/加仓”指令，只做客观量价结构与事件催化拆解。
4. 【强制证伪收尾】：回答末尾必须固定使用小标题「### 什么会改变这个判断？」，给出 2 条具体、可观察的后续量价或基本面证伪条件。"""


def get_attribution_system_prompt() -> str:
    """加载系统级归因提示词（若本地私密目录存有深度剧本则自动挂载，公开仓保持轻量干净）."""
    if PRIVATE_PLAYBOOK_PATH.exists():
        extra = PRIVATE_PLAYBOOK_PATH.read_text(encoding="utf-8").strip()
        if extra:
            return f"{BASE_ATTRIBUTION_SYSTEM_PROMPT}\n\n{extra}"
    return BASE_ATTRIBUTION_SYSTEM_PROMPT


def normalize_et_timestamp(ts_text: str) -> str:
    """将 'YYYY-MM-DD HH:MM ET' 规范化为可安全按字典序比较的统一格式."""
    clean = (ts_text or "").strip()
    if not clean:
        return ""
    parts = clean.replace("ET", "").strip().split()
    if len(parts) == 2 and ":" in parts[1]:
        hh, mm = parts[1].split(":", 1)
        return f"{parts[0]} {int(hh):02d}:{int(mm):02d} ET"
    return clean


def build_pin_prompt_body(
    pin: dict[str, Any],
    timing_note: str,
    falsify_heading: str = "什么会改变这个判断？",
) -> str:
    """将图钉客观事实与 Python 时间线核验结论拼装成结构化用户提问文本."""
    facts = pin.get("facts") or {}
    facts_json = json.dumps(facts, ensure_ascii=False, indent=2)
    return (
        f"请解读以下 K 线图钉事件：\n"
        f"- 标的：{pin.get('symbol')} | 图钉类别：[{pin.get('category')}] | 锚定 K 线：{pin.get('bar_time')}\n"
        f"- 原始事件日期：{pin.get('raw_timestamp')} | 标题：{pin.get('title')}\n"
        f"- 摘要：{pin.get('summary')}\n"
        f"- Python 时间线硬核验结论：{timing_note}\n"
        f"- 可复算客观量价事实 JSON：\n{facts_json}\n\n"
        f"请按以下三段精炼输出（总字数控制在 260 字以内）：\n"
        f"### 1. 量价与复权客观事实\n"
        f"### 2. 催化归因与时间线核验\n"
        f"### {falsify_heading}\n"
    )


# =====================================================================
# Step 2.4 核心关卡：核对「公告时间 vs 异动起点」防倒果为因 + 组装剧本消息
# =====================================================================
def prepare_pin_attribution_messages(pin: dict[str, Any]) -> list[dict[str, str]]:
    """在发往大模型前，先由固定 Python 核验新闻时间先后，再组装 [system, user] 消息列表.

    🔗 全链路位置：
      • 谁触发我：你在左图点击任意历史 [E]/[S]/[D]/[!] 图钉或未来 [◆]/[◇] 催化节点 -> POST /api/agent/pin-stream 调用我；
      • 上游传什么进来：当前点击的图钉字典 pin（内含可复算量价 facts、异动起点 move_start_et 与公告时间 announcement_et）；
      • 我的返回值交给谁：返回标准大模型对话列表 [{"role": "system", ...}, {"role": "user", ...}] 推给 DeepSeek / Qwen 流式输出！
    """
    facts = pin.get("facts") or {}
    move_start_et = normalize_et_timestamp(str(facts.get("move_start_et", "")))
    announcement_et = normalize_et_timestamp(str(facts.get("announcement_et", "")))
    system_prompt = get_attribution_system_prompt()

    # -----------------------------------------------------------------
    # 🌱 Step 2.4 温柔填空（仅需写 6 行代码，亲手唤醒右侧真 Agent 并锁上防事后诸葛亮门禁！）
    #
    # 🎬 两条真数据慢动作回放：
    # • 案例 A（'2026-08-27' 财报跳空）：announcement_et='2026-08-26 16:20 ET'，move_start_et='2026-08-27 09:30 ET'
    #   -> 公告在前一晚盘后，早于次日开盘异动，announcement_et > move_start_et 为 False -> 走 else（顺向因果通过！）
    # • 案例 B（'2026-11-05' 放量大跌）：move_start_et='2026-11-05 09:30 ET'，announcement_et='2026-11-05 14:45 ET'
    #   -> 早盘 09:30 就开始放量下跌，午后 14:45 才出卖方简报！announcement_et > move_start_et 为 True！
    #   -> 触发防倒果为因预警，强制提醒右侧 Agent“单凭该午后消息无法解释早盘前半段下跌”！
    #
    # ✍️ 温暖中文分步提示（删掉下方 NotImplementedError 后填入）：
    #   1) 判断两者非空且公告晚于异动起点：
    #      if announcement_et and move_start_et and announcement_et > move_start_et:
    #   2) 缩进写预警结论：
    #          timing_note = f"⚠️ 防倒果为因预警：公告发布({announcement_et})晚于异动起点({move_start_et})，单凭该公告无法解释前半段走势！"
    #   3) 否则分支：
    #      else:
    #   4) 缩进写通过结论：
    #          timing_note = "✅ 时间线核验通过：未发现盘中滞后消息强行解释早盘异动。"
    #   5) 调现成拼装器固定附带证伪之问：
    #      user_content = build_pin_prompt_body(pin, timing_note, falsify_heading="什么会改变这个判断？")
    #   6) 返回标准双角色消息列表：
    #      return [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_content}]
    # -----------------------------------------------------------------
    if announcement_et and move_start_et and announcement_et >move_start_et:
        timing_note=f"⚠️ 防倒果为因预警：公告发布{announcement_et}晚于异动起点({move_start_et}),单凭该公告无法解释前半段走势!"
    else:
        timing_note="✅ 时间线核验通过：未发现盘中滞后消息强行解释早盘异动。"
    user_content=build_pin_prompt_body(pin,timing_note,falsify_heading="什么会改变这个判断？")
    return [{"role":"system","content":system_prompt},{"role":"user","content":user_content}]


def _build_local_preview_chunks(pin: dict[str, Any], timing_late: bool) -> list[str]:
    """未配置付费 Key 时提供的透明本地确定性归因预览流（严格遵循同一三段结构）."""
    facts = pin.get("facts") or {}
    if facts.get("is_future_catalyst"):
        track_zh = "固定日历 0-Token 直通" if facts.get("curation_track") == "deterministic_calendar" else "CatalystCurator 子代理严选"
        return [
            "> 💡 *当前为免 Key 本地前瞻预览流；点击右上角 `🔑 连接中心` 填入 DeepSeek / Qwen Key 即可切换真大模型推演！*\n\n",
            f"### 1. 量价与复权客观事实\n- 前瞻路标 `{pin.get('raw_timestamp')}`（距最新 K 线约 `{facts.get('trading_days_away')}` 个交易日）：**{pin.get('badge')} {pin.get('title')}**。\n- 策展来源：`{track_zh}` | 确定性分级：`{facts.get('confidence')}` | 证据出处：`{facts.get('source_url')}`。\n\n",
            f"### 2. 催化归因与时间线核验\n- {pin.get('summary')}\n- ⚠️ **风控空间提示**：若你的买前计划持仓窗口（如 `T+5`）横跨该节点，需警惕事件前后流动性跳空导致常规止损单滑点。\n\n",
            "### 什么会改变这个判断？\n"
            "- **日程证伪**：若公司 IR 或国会委员会发布改期公告（由 `◇预期` 转为延期或取消），该窗口波动溢价将提前消退。\n"
            "- **量价证伪**：若事件落地前已连续放量突破前20日 P90 量能带上沿，需防范“买预期、卖事实（Sell the News）”反转。",
        ]

    ann_et = facts.get("announcement_et") or "无关联盘中公告时间戳"
    start_et = facts.get("move_start_et") or f"{pin.get('bar_time')} 09:30 ET"
    causal_line = (
        f"⚠️ **防倒果为因拦截生效**：关联消息发布于 `{ann_et}`，晚于价格异动起点 `{start_et}`！"
        f"单凭该午后/尾盘消息**无法解释早盘开启的前半段波动**，前半段更可能源于开盘机构调仓或板块共振。\n\n"
        if timing_late
        else f"✅ **时间线核验通过**：事件披露时间（`{ann_et}`）早于或同步于交易反应起点（`{start_et}`），满足顺向因果关系。\n\n"
    )

    vol_txt = ""
    if "p10_vol_20d" in facts and "p90_vol_20d" in facts:
        vol_txt = (
            f"当日成交量 `{facts['volume']:,}`（前20周期均量 `{facts['avg_vol_20d']:,}`，量比 `{facts['vol_ratio']}x`），"
            f"对比前20周期 P10~P90 参考带 `{facts['p10_vol_20d']:,} ~ {facts['p90_vol_20d']:,}`"
            f"（历史覆盖率 `{facts['band_coverage_pct']}%`）。"
        )
    else:
        vol_txt = f"{pin.get('summary', '')}（复权口径：{facts.get('adj_basis', '前复权')}）。"

    return [
        "> 💡 *当前为免 Key 本地规则预览流；点击右上角 `🔑 连接中心` 填入 DeepSeek / Qwen Key 即可无缝切换真大模型流式推理！*\n\n",
        f"### 1. 量价与复权客观事实\n- 标的 `{pin.get('symbol')}` 在 `{pin.get('bar_time')}` 触发 **[{pin.get('category')}] {pin.get('title')}**。\n- {vol_txt}\n\n",
        f"### 2. 催化归因与时间线核验\n- {causal_line}",
        "### 什么会改变这个判断？\n"
        "- **量价证伪**：若随后 2~3 个常规交易日（`16:00 ET` 收盘口径）反向吞没跳空缺口且成交量跌回 P50 中位线以下，则单日脉冲失效。\n"
        "- **证据证伪**：若后续 SEC 8-K / 10-Q 正式文件披露更早的盘前实质性合同或指引变更，则需更新归因时间链。",
    ]


def _extract_usage_summary(usage: dict[str, Any]) -> dict[str, Any]:
    """解析 OpenRouter / DeepSeek / Gemini 返回的 Token 明细、Prompt Cache 命中率与实时费用."""
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    details = usage.get("prompt_tokens_details") or {}
    cached_tokens = int(details.get("cached_tokens") or 0)
    cache_hit_pct = round(cached_tokens / prompt_tokens * 100, 1) if prompt_tokens > 0 else 0.0
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": int(usage.get("total_tokens") or (prompt_tokens + completion_tokens)),
        "cached_tokens": cached_tokens,
        "cache_hit_pct": cache_hit_pct,
        "cache_discount": float(usage.get("cache_discount") or 0.0),
        "cost": float(usage.get("cost") or 0.0),
    }


def iter_openai_compatible_events(
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    session_id: str = "",
    transport: httpx.BaseTransport | None = None,
) -> Iterator[dict[str, Any]]:
    """向 OpenRouter / DeepSeek / Gemini / Qwen 发起流式请求，实时产出增量 token 与末尾缓存命中 usage."""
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
        "temperature": 0.2,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if session_id and "openrouter.ai" in base_url:
        payload["session_id"] = session_id

    with httpx.Client(transport=transport, timeout=45.0) as client:
        with client.stream("POST", endpoint, headers=headers, json=payload) as resp:
            if resp.status_code >= 400:
                body_preview = resp.read().decode("utf-8", errors="replace")[:240]
                raise RuntimeError(f"模型接口返回 HTTP {resp.status_code}: {body_preview}")

            sent_thinking = False
            for raw_line in resp.iter_lines():
                line = raw_line.strip()
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                packet = json.loads(data_str)
                choices = packet.get("choices") or []
                if choices:
                    delta = choices[0].get("delta") or {}
                    piece = delta.get("content")
                    if piece:
                        yield {"event": "token", "data": {"text": str(piece)}}
                    elif delta.get("reasoning") and not sent_thinking:
                        sent_thinking = True
                        yield {"event": "thinking", "data": {"model": model}}
                if packet.get("usage"):
                    yield {"event": "usage", "data": _extract_usage_summary(packet["usage"])}


def iter_openai_compatible_tokens(
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    transport: httpx.BaseTransport | None = None,
) -> Iterator[str]:
    """兼容纯文本片段迭代接口."""
    for pkt in iter_openai_compatible_events(base_url, api_key, model, messages, transport=transport):
        if pkt["event"] == "token":
            yield pkt["data"]["text"]


def stream_pin_attribution(
    pin: dict[str, Any],
    llm_cfg: dict[str, Any],
    session_id: str = "",
    transport: httpx.BaseTransport | None = None,
) -> Iterator[dict[str, Any]]:
    """统一产出图钉归因 SSE 事件字典序列：trace -> token* -> [usage] -> done."""
    messages = prepare_pin_attribution_messages(pin)
    timing_late = "防倒果为因预警" in messages[1]["content"]
    raw_key = (llm_cfg.get("api_key") or "").strip()
    model_name = llm_cfg.get("model", "deepseek-chat") if raw_key else "local-rule-preview"

    yield {
        "event": "trace",
        "data": {
            "mode": "live_llm" if raw_key else "local_preview",
            "provider": llm_cfg.get("provider", "deepseek"),
            "model": model_name,
            "playbook": "abnormal_gap_and_event_v1",
            "timing_guard_triggered": timing_late,
            "privacy_logged_endpoint": model_name.endswith(":free"),
        },
    }

    if not raw_key:
        for chunk in _build_local_preview_chunks(pin, timing_late=timing_late):
            yield {"event": "token", "data": {"text": chunk}}
        yield {"event": "done", "data": {"ok": True, "mode": "local_preview"}}
        return

    try:
        for pkt in iter_openai_compatible_events(
            base_url=llm_cfg["base_url"],
            api_key=raw_key,
            model=llm_cfg["model"],
            messages=messages,
            session_id=session_id,
            transport=transport,
        ):
            yield pkt
        yield {"event": "done", "data": {"ok": True, "mode": "live_llm"}}
    except Exception as exc:
        yield {
            "event": "error",
            "data": {"message": f"调用大模型失败（请检查右上角 🔑 连接中心 Key 或限流状态）：{exc}"},
        }


def format_sse_event(event: str, data: dict[str, Any]) -> str:
    """将事件名与字典编码为浏览器标准 SSE (Server-Sent Events) 帧文本."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def stream_isolated_followup(
    symbol: str,
    timeframe: str,
    sheet_name: str,
    user_query: str,
    isolated_history: list[dict[str, str]],
    bridged_sheets: list[str],
    selected_pin: dict[str, Any] | None,
    llm_cfg: dict[str, Any],
    attachments: list[dict[str, str]] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> Iterator[dict[str, Any]]:
    """在当前工作表专属隔离会话内流式回答多轮追问（支持文本 + 图像 + 视频/音频多模态附件输入）."""
    raw_key = (llm_cfg.get("api_key") or "").strip()
    valid_atts = [a for a in (attachments or []) if a.get("data_url")]
    pin_ctx = (
        f"当前聚焦节点：[{selected_pin.get('badge')}] {selected_pin.get('raw_timestamp')} {selected_pin.get('title')} | facts={json.dumps(selected_pin.get('facts', {}), ensure_ascii=False)}"
        if selected_pin
        else "当前未单点图钉，基于画布整体走势回答。"
    )
    sys_msg = (
        f"{get_attribution_system_prompt()}\n"
        f"【工作表级上下文物理隔离锁】：当前会话仅绑定工作表『{sheet_name}』标的 `{symbol}`（周期 `{timeframe}`）。"
        f"严禁臆造其他未显式 @引用 标的的价格或结论。\n{pin_ctx}"
    )

    has_video = False
    has_audio = False
    if valid_atts:
        prompt_text = (
            user_query.strip()
            or f"请结合当前工作表标的 `{symbol}` ({timeframe}) 的客观量价背景，详细解读我上传的附件内容，并在末尾给出『### 什么会改变这个判断？』。"
        )
        content_parts: list[dict[str, Any]] = [{"type": "text", "text": prompt_text}]
        for att in valid_atts:
            mime = str(att.get("mime_type") or "").lower()
            data_url = str(att.get("data_url") or "")
            if mime.startswith("video/"):
                has_video = True
                content_parts.append({"type": "video_url", "video_url": {"url": data_url}})
            elif mime.startswith("audio/"):
                has_audio = True
                raw_b64 = data_url.split(",", 1)[-1]
                fmt = "wav" if "wav" in mime else "mp3"
                content_parts.append({"type": "input_audio", "input_audio": {"data": raw_b64, "format": fmt}})
            else:
                content_parts.append({"type": "image_url", "image_url": {"url": data_url}})
        user_msg_content: str | list[dict[str, Any]] = content_parts
    else:
        user_msg_content = user_query

    target_model = llm_cfg.get("model", "deepseek-chat")
    base_url = llm_cfg.get("base_url", "")
    # 多模态自动护航：若当前选在纯文本模型上却发了图片/音视频，在 OpenRouter 通道下自动无缝路由至多模态模型
    if valid_atts and "openrouter.ai" in base_url:
        low_m = target_model.lower()
        if has_audio and "omni" not in low_m:
            target_model = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"
        elif not any(k in low_m for k in ("vl", "omni", "gemini", "particle-1", "gpt-4o", "claude")):
            target_model = "nvidia/nemotron-3.5-super-vl:free"

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": sys_msg},
        *isolated_history,
        {"role": "user", "content": user_msg_content},
    ]

    yield {
        "event": "trace",
        "data": {
            "mode": "live_llm" if raw_key else "local_preview",
            "model": target_model if raw_key else "local-rule-preview",
            "isolated_sheet": sheet_name,
            "isolated_symbol": symbol,
            "history_turns": len(isolated_history),
            "bridged_sheets": bridged_sheets,
            "attachment_count": len(valid_atts),
            "timing_guard_triggered": False,
        },
    }

    if not raw_key:
        bridge_note = (
            f"（已按需只读桥接跨表摘要：`@{', @'.join(bridged_sheets)}`）"
            if bridged_sheets
            else "（已与其它工作表 100% 物理隔离，零跨股串味）"
        )
        att_note = f"\n- 📎 已接收多模态附件 `{len(valid_atts)}` 份（{', '.join(a.get('name', '媒体') for a in valid_atts)}）。" if valid_atts else ""
        preview = (
            f"> 🔒 **上下文隔离确认**：当前仅在工作表 **`{sheet_name}` (`{symbol} · {timeframe}`)** 专属会话内作答{bridge_note}。\n\n"
            f"- 收到提问：「{user_query or '解读上传附件'}」{att_note}\n"
            f"- 结合本会话已记录的 `{len(isolated_history)}` 条上下文与当前聚焦节点 `{selected_pin.get('bar_time') if selected_pin else symbol}`，"
            f"填入右上角 `🔑 连接中心` Key 后，此处将实时流式输出多模态深度推演与证伪条件。"
        )
        yield {"event": "token", "data": {"text": preview}}
        yield {"event": "done", "data": {"ok": True, "mode": "local_preview"}}
        return

    try:
        for pkt in iter_openai_compatible_events(
            base_url=base_url,
            api_key=raw_key,
            model=target_model,
            messages=messages,
            transport=transport,
        ):
            yield pkt
        yield {"event": "done", "data": {"ok": True, "mode": "live_llm"}}
    except Exception as exc:
        yield {"event": "error", "data": {"message": f"追问调用失败：{exc}"}}
