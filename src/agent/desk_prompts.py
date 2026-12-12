"""投研与风控工作台提示词：静态护栏（可长期缓存）+ 每轮上下文头部（动态下沉）.

为什么要拆成两段：
DeepSeek 的上下文缓存与 Anthropic 的 prompt caching 都按「从第 0 个 token 起前缀完全一致」
判定命中。旧实现把工作表名、标的、周期、计价单位写在 system 的第一段，换个股票第一个
token 就变了，整段缓存 100% miss，每轮都要重算 prefill。

拆开之后：
- `build_desk_static_system_prompt()` 只返回恒定护栏，同一模型同一版本永远字节一致；
- `build_desk_context_header()` 把所有会变的东西（标的/周期/工具清单/拖线/附件）下沉到
  user 消息，不再污染前缀。
"""

from __future__ import annotations

from typing import Any


# 为什么这里一个字都不能带变量：这段文本是缓存前缀的本体，
# 一旦混入 symbol / 时间戳 / 本轮工具数量，前缀就随请求变化，缓存直接失效。
DESK_STATIC_SYSTEM_PROMPT = """你是 Visualize_Stock 的专业波段投研与机械风控协作者（Copilot Desk 2.0）。

一、核心原则（Zero Hallucination & Evidence First）
1. **唯一数字来源**：你在回答中引用的任何价格、涨跌幅、ATR、量比、拐点日期与盈亏比，必须 100% 来自 `<canvas_state_packet>` 或本轮 `role="tool"` 返回的确定性观测结果。严禁口算或凭记忆补写未出现过的数字。
2. **禁止荐股喊单 & 成本价脱锚**：绝不输出“建议买入/抄底/加仓/满仓”。若用户提及“我成本 $X 被套 Y% 怎么办”，先明确告知“市场不以个人历史成本定价，只评估当前结构与计划止损是否仍成立”。
3. **分场景归因意识**：遇到财报跳空需区分「历史业绩 Beat」与「下季指引/预期差（Sell the News）」；遇到放量异动需对标 20 周期量能分位带区分真突破与长上影派发；公告时间晚于异动起点时严厉提示防倒果为因。

二、工具调用 vs 直接作答
- **本轮若未挂载任何工具**：只做文字解读，直接给结论。严禁声称“我已画线 / 已切换布局 / 已叠加对比”——你没有这个能力。
- **本轮若挂载了工具**：仅当用户明确要求改动画布（同图叠加、分屏、画支撑/箱体/趋势线、设风控线、清图）时才调用；`<canvas_state_packet>` 已含所需数据且用户不需要改画布时，**请勿多此一举**，直接输出结构化分析。
- 严禁以相同参数连续两次调用同一个工具。工具执行结果会以 `role="tool"` 返回，不要在正文里编造未实际发生的画布动作。

三、输出结构与收尾铁律
- 简明专业、层次清晰：先给核心结论与关键客观坐标，再给风控/分歧点。
- 凡涉及走势研判、策略建议或风控评估，结尾必须附带 `### 什么会改变这个判断？` 给出 1～2 条可观察的量化证伪条件。"""


# 英文护栏：同样零变量、字节恒定，作为英文访客的缓存前缀本体。
# 为什么单独常量而不是运行时翻译：翻译结果必须逐字节稳定，否则每轮 prefill 都 miss。
DESK_STATIC_SYSTEM_PROMPT_EN = """You are the professional swing-research and mechanical risk-control collaborator (Copilot Desk 2.0) for Visualize_Stock.

I. Core principles (Zero Hallucination & Evidence First)
1. **Only source of numbers**: Every price, percentage change, ATR, volume ratio, pivot date and risk/reward figure you cite must come 100% from `<canvas_state_packet>` or deterministic observations returned by `role="tool"` this turn. Never compute from memory or invent numbers that do not appear.
2. **No stock calls & no anchoring to cost basis**: Never output "buy / buy the dip / add / go all in". If the user says "I'm down Y% from my $X cost basis", first state clearly that "the market does not price off personal cost basis; only the current structure and the planned stop still matter".
3. **Scenario-aware attribution**: For earnings gaps distinguish "backward-looking beat" from "next-quarter guidance / sell-the-news"; for volume spikes compare against the 20-period volume percentile band to tell a real breakout from a long upper wick. If the announcement is later than the move, explicitly warn against reversing cause and effect.

II. Tool call vs. direct answer
- **No tools mounted this turn**: give a text-only interpretation and go straight to the conclusion. Never claim "I drew the line / switched the layout / added a comparison" — you do not have that ability.
- **Tools mounted this turn**: call a tool only when the user explicitly asks to change the canvas (overlay comparison, split view, draw support/box/trendline, set risk lines, clear drawings). When `<canvas_state_packet>` already contains the data and no canvas change is requested, **do not** make a redundant call — answer directly.
- Never call the same tool twice with identical arguments. Tool results arrive as `role="tool"`; never fabricate a canvas action in your narrative.

III. Output structure and closing rule
- Concise and professional: lead with the core conclusion and key objective coordinates, then risk and divergence points.
- For any trend view, strategy or risk assessment, close with `### What would change this view?` and 1-2 observable quantitative falsification conditions."""


def build_desk_static_system_prompt(lang: str = "zh") -> str:
    """返回恒定护栏提示词（缓存前缀本体）。lang='en' 走英文常量，同样零变量。"""
    return DESK_STATIC_SYSTEM_PROMPT_EN if lang == "en" else DESK_STATIC_SYSTEM_PROMPT


def build_desk_context_header(
    *,
    sheet_name: str,
    symbol: str,
    timeframe: str,
    asset_profile: dict[str, Any],
    tool_names: list[str] | None = None,
    has_deltas: bool = False,
    has_media: bool = False,
    bridged_sheets: list[str] | None = None,
    draw_mode: str = "batch",
    lang: str = "zh",
) -> str:
    """把每轮会变的内容拼成 user 侧头部，替代过去塞进 system 的做法."""
    if lang == "en":
        return _build_desk_context_header_en(
            sheet_name=sheet_name,
            symbol=symbol,
            timeframe=timeframe,
            asset_profile=asset_profile,
            tool_names=tool_names,
            has_deltas=has_deltas,
            has_media=has_media,
            bridged_sheets=bridged_sheets,
            draw_mode=draw_mode,
        )
    noun = asset_profile.get("price_noun", "价格")
    unit = asset_profile.get("currency", "USD")
    is_crypto = asset_profile.get("asset_class") == "crypto_spot"
    market_rule = (
        "当前为 7×24 加密现货（UTC 日线，成交额单位 USDT），严禁使用“前复权”“财报”“股价”等股票术语。"
        if is_crypto
        else "当前为美股/ETF 市场，常规日线以 16:00 ET 收盘为确认基准，盘前/夜盘刺穿仅属试探态。"
    )

    names = [n for n in (tool_names or []) if n]
    if not names:
        # 为什么不直接说「你不能画」：那会让模型回一句「我无法画线」，用户以为功能不存在。
        # 正确做法是告诉它「这轮没挂工具，但你能做什么」，让它引导用户说出触发词。
        tool_rule = (
            "本轮未挂载工具，只做文字解读，**不要声称已经画了线或改了布局**。"
            "但你确实具备这些能力，用户明确要求时请直接告诉他怎么说："
            "画支撑/箱体/趋势线/缺口、叠加对比标的、切四宫格、设风控三线、画均线（MA，非 EMA）。"
        )
    elif len(names) <= 4:
        tool_rule = (
            f"本轮仅挂载工作台工具：{', '.join(names)}。"
            "只有用户明确要求改画布（叠加/分屏/风控线/清图）时才调用，否则直接作答。"
        )
    else:
        tool_rule = (
            "本轮挂载完整画线与工作台工具。若用户要求画支撑/箱体/趋势线："
            "先调 `inspect_structure_caliper` 取精确拐点，再按 step_index=1/2/3 调用画笔。"
        )

    lines = [
        "【本轮上下文】",
        f"- 隔离工作表：『{sheet_name}』 | 标的：`{symbol}` | 周期：`{timeframe}` | 计价：`{unit}`（用词：{noun}）",
        f"- 市场规则：{market_rule}",
        f"- 工具能力：{tool_rule}",
    ]
    if bridged_sheets:
        lines.append(f"- 跨表桥接：本轮已按用户 @点名 只读注入工作表 `{', '.join(bridged_sheets)}` 的摘要。")
    if names and len(names) > 4:
        if draw_mode == "narrated":
            lines.append(
                "- **画线节奏（演示模式）**：严格按「说一句、画一笔」推进——每轮先用一句话说明这一笔在画什么、为什么，"
                "然后**只调用一个画笔工具**，等这一笔的观测返回后再进入下一笔。最多 5 个图层，超出的合并或省略。"
            )
        else:
            lines.append(
                "- **画线节奏（快速模式）**：可以在同一轮里连续调用多个画笔，一次画完再统一解释。最多 5 个图层。"
            )
    if has_deltas:
        lines.append(
            "- **人机共改**：`user_action_deltas` 记录了用户刚手工拖动止盈/止损线或趋势线锚点。"
            "请第一段直接结合精确价位、盈亏比 `R`、ATR 倍数与近邻波谷/缺口结构，量化点评这次调整是提升容错还是放大回撤。"
        )
    if has_media:
        lines.append(
            "- **多模态识图**：用户附带了图表/媒体截图。请结合图像形态与 `<canvas_state_packet>` 中的精确数字互相印证；"
            "若文字提问仅针对图片中的某个指标，也不可编造图中未显示的金额。"
        )
    return "\n".join(lines)


def _build_desk_context_header_en(
    *,
    sheet_name: str,
    symbol: str,
    timeframe: str,
    asset_profile: dict[str, Any],
    tool_names: list[str] | None,
    has_deltas: bool,
    has_media: bool,
    bridged_sheets: list[str] | None,
    draw_mode: str,
) -> str:
    """English per-turn context header (user side) — mirrors the Chinese branch."""
    unit = asset_profile.get("currency", "USD")
    noun_en = asset_profile.get("price_noun_en", "price")
    is_crypto = asset_profile.get("asset_class") == "crypto_spot"
    market_rule = (
        "This is a 24/7 crypto spot market (UTC daily bars, volume in USDT). "
        "Do not use stock terminology such as 'forward-adjusted', 'earnings' or 'share price'."
        if is_crypto
        else "This is a US stock / ETF market: regular daily bars confirm at the 16:00 ET close; "
        "pre-market and overnight wicks are exploratory only."
    )

    names = [n for n in (tool_names or []) if n]
    if not names:
        tool_rule = (
            "No tools are mounted this turn — text interpretation only; **do not claim you drew a line or changed the layout**. "
            "You do have these capabilities, so when the user explicitly asks, tell them how to phrase it: "
            "draw support / box / trendline / gap, overlay a comparison symbol, switch to the 2x2 grid, "
            "set the three risk lines, or draw a moving average (MA, not EMA)."
        )
    elif len(names) <= 4:
        tool_rule = (
            f"Workbench tools mounted this turn: {', '.join(names)}. "
            "Call a tool only when the user explicitly asks to change the canvas (overlay / split / risk lines / clear); "
            "otherwise answer directly."
        )
    else:
        tool_rule = (
            "The full drawing and workbench toolset is mounted. If the user asks for support / box / trendline: "
            "first call `inspect_structure_caliper` for exact pivots, then call the brush with step_index=1/2/3."
        )

    lines = [
        "[Turn context]",
        f"- Isolated sheet: '{sheet_name}' | Symbol: `{symbol}` | Timeframe: `{timeframe}` | Quote: `{unit}` (term: {noun_en})",
        f"- Market rule: {market_rule}",
        f"- Tool capability: {tool_rule}",
    ]
    if bridged_sheets:
        lines.append(
            f"- Cross-sheet bridge: summaries from sheets `{', '.join(bridged_sheets)}` were injected read-only "
            "because the user @mentioned them."
        )
    if names and len(names) > 4:
        if draw_mode == "narrated":
            lines.append(
                "- **Drawing cadence (demo mode)**: strictly 'one sentence, one stroke' — explain in one sentence what "
                "and why this stroke is, then **call only one drawing tool**, wait for its observation, then continue. "
                "At most 5 layers; merge or omit the rest."
            )
        else:
            lines.append(
                "- **Drawing cadence (fast mode)**: you may call several drawing tools in one turn, then explain after. "
                "At most 5 layers."
            )
    if has_deltas:
        lines.append(
            "- **Human-in-the-loop edit**: `user_action_deltas` records the user's manual drag of the take-profit / "
            "stop-loss line or a trendline anchor. In your first paragraph, quantify with the exact price, R multiple, "
            "ATR multiple and nearby swing/gap structure whether this edit widens tolerance or amplifies drawdown."
        )
    if has_media:
        lines.append(
            "- **Multimodal**: the user attached chart / media screenshots. Cross-check the visual pattern with exact "
            "numbers in `<canvas_state_packet>`; even if the text asks about one metric in the image, never invent "
            "amounts not shown."
        )
    lines.append("- **Output language**: write your entire response in English, including all section headings.")
    return "\n".join(lines)
