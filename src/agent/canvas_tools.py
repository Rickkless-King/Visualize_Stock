"""Stage 03 · Agent 2.0 标准几何画笔注册表与坐标吸附执行器 (Function Calling Tools).

设计铁律（对齐 docs/ARCHITECTURE.md 第四.3节）：
1. 显式 JSON Schema 工具注册 (CANVAS_TOOLS_SCHEMA)：完整遵循 OpenAI Function Calling 规范，供大模型自主决策调用：
   - 第 0 把侦察工具：`inspect_structure_caliper`（先向 Python 索要精确波峰波谷、缺口与 MM 卡尺坐标，严禁盲画）；
   - 5 把标准几何画笔：`set_context_banner`、`draw_zone`、`draw_trendline`、`draw_measured_move`、`draw_arrow_mark`。
2. 针尖级防穿模硬约束：即使大模型传入的价格存在微小偏差，执行器也会强制将端点吸附至卡尺锚点 (H1/L1...) 或对应 K 线的真实最高/最低针尖，100% 杜绝趋势线悬空穿模！
"""

from __future__ import annotations

from typing import Any

from engine.structure_detector import calc_measured_move_levels

CANVAS_TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "inspect_structure_caliper",
            "description": "在动笔画任何图形前优先调用：调用 Python 几何卡尺提取当前窗口内的精确局部波峰(H1..Hn)、局部波谷(L1..Ln)、缺口带(GAP)、主震荡箱体(TR_01)与等距测算位(MM_01)。",
            "parameters": {
                "type": "object",
                "properties": {
                    "lookback": {
                        "type": "integer",
                        "description": "回看 K 线根数，默认 68（约近三个月交易日）",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_context_banner",
            "description": "画笔 1：在左图顶部挂载跨周期/当前阶段定调横幅（如 Context: 高位宽幅箱体震荡后破位）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "顶部背景定调短句"},
                    "step_index": {"type": "integer", "description": "所属分步讲解序号 (1 / 2 / 3)"},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "draw_zone",
            "description": "画笔 2：在左图绘制半透明矩形价格带（如 spike to TR 震荡箱体或未回补跳空缺口带 GAP）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "图层唯一 ID，如 zone_tr_01 或 zone_gap_01"},
                    "start_time": {"type": "string", "description": "左边界 K 线日期 YYYY-MM-DD"},
                    "end_time": {"type": "string", "description": "右边界 K 线日期 YYYY-MM-DD"},
                    "high_price": {"type": "number", "description": "矩形上沿价格"},
                    "low_price": {"type": "number", "description": "矩形下沿价格"},
                    "fill_color": {"type": "string", "description": "RGBA 填充色"},
                    "label": {"type": "string", "description": "区域标签，如 TR 宽幅震荡箱体"},
                    "step_index": {"type": "integer", "description": "所属分步讲解序号 (1 / 2 / 3)"},
                },
                "required": ["id", "start_time", "end_time", "high_price", "low_price", "label"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "draw_trendline",
            "description": "画笔 3：连接两个真实局部拐点针尖绘制趋势线/支撑线（支持传入 anchor_p1_id='L1', anchor_p2_id='L2' 自动锁定针尖坐标）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "趋势线唯一 ID，如 tl_support_01"},
                    "anchor_p1_id": {"type": "string", "description": "起点拐点编号，如 L1 或 H1"},
                    "anchor_p2_id": {"type": "string", "description": "终点拐点编号，如 L2 或 H2"},
                    "p1": {
                        "type": "object",
                        "properties": {"time": {"type": "string"}, "price": {"type": "number"}},
                    },
                    "p2": {
                        "type": "object",
                        "properties": {"time": {"type": "string"}, "price": {"type": "number"}},
                    },
                    "extend_right": {"type": "boolean", "description": "是否向右延伸至最新 K 线"},
                    "style": {"type": "string", "enum": ["solid", "dashed"]},
                    "color": {"type": "string", "description": "线条颜色十六进制码"},
                    "label": {"type": "string", "description": "趋势线文字说明"},
                    "step_index": {"type": "integer", "description": "所属分步讲解序号 (1 / 2 / 3)"},
                },
                "required": ["id", "label"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "draw_measured_move",
            "description": "画笔 4：绘制等距目标测算尺，自动计算并标出 0% / 50% / 100% MM 三条水平目标线。",
            "parameters": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "MM 尺唯一 ID，如 mm_target_01"},
                    "anchor_start": {
                        "type": "object",
                        "properties": {"time": {"type": "string"}, "price": {"type": "number"}},
                        "required": ["time", "price"],
                    },
                    "anchor_end": {
                        "type": "object",
                        "properties": {"time": {"type": "string"}, "price": {"type": "number"}},
                        "required": ["time", "price"],
                    },
                    "label": {"type": "string", "description": "测算尺标签，默认 MM"},
                    "step_index": {"type": "integer", "description": "所属分步讲解序号 (1 / 2 / 3)"},
                },
                "required": ["id", "anchor_start", "anchor_end"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "draw_arrow_mark",
            "description": "画笔 5：在关键突破柱(BO)或二次入场柱(H1/H2)上下方绘制箭头批注标记。",
            "parameters": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "箭头唯一 ID，如 arrow_bo_01"},
                    "bar_time": {"type": "string", "description": "目标 K 线日期 YYYY-MM-DD"},
                    "price": {"type": "number", "description": "锚定价格"},
                    "direction": {"type": "string", "enum": ["up", "down"]},
                    "color": {"type": "string", "description": "箭头颜色"},
                    "text": {"type": "string", "description": "简短批注文字，如 BO 跌破确认"},
                    "step_index": {"type": "integer", "description": "所属分步讲解序号 (1 / 2 / 3)"},
                },
                "required": ["id", "bar_time", "direction", "text"],
            },
        },
    },
]


def _snap_point_to_needle(
    raw_pt: dict[str, Any] | None,
    anchor_id: str | None,
    caliper: dict[str, Any],
    bar_by_time: dict[str, dict[str, Any]],
    fallback_pt: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """将趋势线端点强制吸附到真实拐点针尖或当日最高/最低价，彻底消灭大模型悬空画线."""
    anchors = caliper.get("anchors_by_id") or {}
    if anchor_id and anchor_id in anchors:
        a = anchors[anchor_id]
        return {"time": str(a["time"]), "price": round(float(a["price"]), 2), "anchor_id": anchor_id}

    candidate = raw_pt or fallback_pt or {}
    t_str = str(candidate.get("time") or "")
    raw_p = float(candidate.get("price") or 0.0)
    if t_str in bar_by_time:
        b = bar_by_time[t_str]
        lo, hi = float(b["low"]), float(b["high"])
        snapped_p = lo if abs(raw_p - lo) <= abs(raw_p - hi) else hi
        return {"time": t_str, "price": round(snapped_p, 2)}

    if fallback_pt:
        return {"time": str(fallback_pt["time"]), "price": round(float(fallback_pt["price"]), 2)}
    return {"time": t_str, "price": round(raw_p, 2)}


def _upsert_drawing(drawings: list[dict[str, Any]], primitive: dict[str, Any]) -> None:
    for idx, existing in enumerate(drawings):
        if existing.get("id") == primitive.get("id"):
            drawings[idx] = primitive
            return
    drawings.append(primitive)


def execute_canvas_tool(
    tool_name: str,
    args: dict[str, Any],
    caliper: dict[str, Any],
    bars: list[dict[str, Any]],
    drawings: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """执行单次 Function Calling 工具调用，返回 (给大模型的 tool observation 字典, 新增的前端画笔对象)."""
    bar_by_time = {str(b["time"]): b for b in bars}

    if tool_name == "inspect_structure_caliper":
        summary_obs = {
            "ok": True,
            "symbol": caliper.get("symbol"),
            "window_start": caliper.get("window_start"),
            "window_end": caliper.get("window_end"),
            "context_summary": caliper.get("context_summary"),
            "swing_highs": caliper.get("swing_highs", []),
            "swing_lows": caliper.get("swing_lows", []),
            "gaps": caliper.get("gaps", [])[:2],
            "trading_range": caliper.get("trading_range"),
            "support_pair": caliper.get("support_pair"),
            "breakout_bar": caliper.get("breakout_bar"),
            "measured_move": caliper.get("measured_move"),
        }
        return summary_obs, None

    if tool_name == "set_context_banner":
        prim = {
            "id": "ctx_banner_01",
            "type": "context_banner",
            "tool": "set_context_banner",
            "text": str(args.get("text") or caliper.get("context_summary") or "Context: 结构复盘"),
            "step_index": int(args.get("step_index") or 1),
        }
        _upsert_drawing(drawings, prim)
        return {"ok": True, "drawing_id": prim["id"], "text": prim["text"]}, prim

    if tool_name == "draw_zone":
        hi = round(max(float(args["high_price"]), float(args["low_price"])), 2)
        lo = round(min(float(args["high_price"]), float(args["low_price"])), 2)
        start_t = str(args["start_time"])
        end_t = str(args["end_time"])
        if start_t not in bar_by_time and bars:
            start_t = next((b["time"] for b in bars if b["time"] >= start_t), bars[0]["time"])
        if end_t not in bar_by_time and bars:
            end_t = next((b["time"] for b in reversed(bars) if b["time"] <= end_t), bars[-1]["time"])
        prim = {
            "id": str(args.get("id") or f"zone_{len(drawings) + 1:02d}"),
            "type": "zone",
            "tool": "draw_zone",
            "start_time": start_t,
            "end_time": end_t,
            "high_price": hi,
            "low_price": lo,
            "fill_color": str(args.get("fill_color") or "rgba(168, 85, 247, 0.14)"),
            "border_color": str(args.get("border_color") or "rgba(192, 132, 252, 0.72)"),
            "label": str(args.get("label") or "震荡箱体 TR"),
            "step_index": int(args.get("step_index") or 1),
        }
        _upsert_drawing(drawings, prim)
        return {"ok": True, "drawing_id": prim["id"], "bounds": [lo, hi]}, prim

    if tool_name == "draw_trendline":
        sup_pair = caliper.get("support_pair") or []
        fb1 = sup_pair[0] if len(sup_pair) >= 1 else (bars[0] if bars else {"time": "", "price": 0.0})
        fb2 = sup_pair[1] if len(sup_pair) >= 2 else (bars[-1] if bars else {"time": "", "price": 0.0})
        p1 = _snap_point_to_needle(args.get("p1"), args.get("anchor_p1_id"), caliper, bar_by_time, fb1)
        p2 = _snap_point_to_needle(args.get("p2"), args.get("anchor_p2_id"), caliper, bar_by_time, fb2)
        if p1["time"] > p2["time"]:
            p1, p2 = p2, p1
        prim = {
            "id": str(args.get("id") or "tl_support_01"),
            "type": "trendline",
            "tool": "draw_trendline",
            "p1": p1,
            "p2": p2,
            "extend_right": bool(args.get("extend_right", True)),
            "style": str(args.get("style") or "solid"),
            "color": str(args.get("color") or "#38bdf8"),
            "label": str(args.get("label") or "AI 波谷支撑线"),
            "is_user_fork": False,
            "step_index": int(args.get("step_index") or 2),
        }
        _upsert_drawing(drawings, prim)
        return {"ok": True, "drawing_id": prim["id"], "snapped_p1": p1, "snapped_p2": p2}, prim

    if tool_name == "draw_measured_move":
        mm_ref = caliper.get("measured_move") or {}
        a_start = args.get("anchor_start") or mm_ref.get("anchor_start") or {"time": bars[0]["time"], "price": bars[0]["low"]}
        a_end = args.get("anchor_end") or mm_ref.get("anchor_end") or {"time": bars[-1]["time"], "price": bars[-1]["high"]}
        levels_map = calc_measured_move_levels(float(a_start["price"]), float(a_end["price"]))
        prim = {
            "id": str(args.get("id") or "mm_target_01"),
            "type": "measured_move",
            "tool": "draw_measured_move",
            "anchor_start": {"time": str(a_start["time"]), "price": levels_map["0%"]},
            "anchor_end": {"time": str(a_end["time"]), "price": levels_map["100%"]},
            "levels": [0.0, 0.5, 1.0],
            "levels_detail": levels_map,
            "label": str(args.get("label") or "MM"),
            "step_index": int(args.get("step_index") or 3),
        }
        _upsert_drawing(drawings, prim)
        return {"ok": True, "drawing_id": prim["id"], "levels_detail": levels_map}, prim

    if tool_name == "draw_arrow_mark":
        b_time = str(args.get("bar_time") or "")
        if b_time not in bar_by_time and bars:
            b_time = next((b["time"] for b in bars if b["time"] >= b_time), bars[-1]["time"])
        direction = str(args.get("direction") or "down")
        b_obj = bar_by_time.get(b_time, bars[-1] if bars else {"high": 0.0, "low": 0.0})
        snapped_price = round(float(b_obj["low"] if direction == "up" else b_obj["high"]), 2)
        prim = {
            "id": str(args.get("id") or "arrow_bo_01"),
            "type": "arrow_mark",
            "tool": "draw_arrow_mark",
            "bar_time": b_time,
            "price": snapped_price,
            "direction": direction,
            "color": str(args.get("color") or ("#10b981" if direction == "up" else "#f43f5e")),
            "text": str(args.get("text") or "BO"),
            "step_index": int(args.get("step_index") or 3),
        }
        _upsert_drawing(drawings, prim)
        return {"ok": True, "drawing_id": prim["id"], "bar_time": b_time, "price": snapped_price}, prim

    return {"ok": False, "error": f"未知画笔工具: {tool_name}"}, None


def build_deterministic_tool_calls_from_caliper(caliper: dict[str, Any]) -> list[dict[str, Any]]:
    """根据 Python 几何卡尺生成标准 5 把几何画笔工具调用参数（供免 Key ReAct 演练与兜底对齐）."""
    calls: list[dict[str, Any]] = [
        {
            "name": "set_context_banner",
            "arguments": {"text": caliper.get("context_summary", "Context: 价格行为结构复盘"), "step_index": 1},
        }
    ]
    tr = caliper.get("trading_range")
    if tr:
        calls.append(
            {
                "name": "draw_zone",
                "arguments": {
                    "id": "zone_tr_01",
                    "start_time": tr["start_time"],
                    "end_time": tr["end_time"],
                    "high_price": tr["high_price"],
                    "low_price": tr["low_price"],
                    "fill_color": "rgba(168, 85, 247, 0.13)",
                    "label": f"TR 震荡箱体 (${tr['low_price']}~${tr['high_price']})",
                    "step_index": 1,
                },
            }
        )
    gaps = caliper.get("gaps") or []
    if gaps:
        g0 = gaps[0]
        calls.append(
            {
                "name": "draw_zone",
                "arguments": {
                    "id": "zone_gap_01",
                    "start_time": g0["start_time"],
                    "end_time": g0["end_time"],
                    "high_price": g0["high_price"],
                    "low_price": g0["low_price"],
                    "fill_color": "rgba(34, 211, 238, 0.14)",
                    "border_color": "rgba(34, 211, 238, 0.72)",
                    "label": f"{g0['id']} 缺口带 (${g0['low_price']}~${g0['high_price']})",
                    "step_index": 1,
                },
            }
        )
    sup = caliper.get("support_pair") or []
    if len(sup) >= 2:
        p1, p2 = sup[0], sup[1]
        calls.append(
            {
                "name": "draw_trendline",
                "arguments": {
                    "id": "tl_support_01",
                    "anchor_p1_id": p1.get("id"),
                    "anchor_p2_id": p2.get("id"),
                    "p1": {"time": p1["time"], "price": p1["price"]},
                    "p2": {"time": p2["time"], "price": p2["price"]},
                    "extend_right": True,
                    "style": "solid",
                    "color": "#38bdf8",
                    "label": f"AI 支撑线 ({p1.get('id', 'L1')}→{p2.get('id', 'L2')})",
                    "step_index": 2,
                },
            }
        )
    bo = caliper.get("breakout_bar")
    if bo:
        calls.append(
            {
                "name": "draw_arrow_mark",
                "arguments": {
                    "id": "arrow_bo_01",
                    "bar_time": bo["bar_time"],
                    "price": bo["price"],
                    "direction": bo["direction"],
                    "color": "#10b981" if bo["direction"] == "up" else "#f43f5e",
                    "text": bo["text"],
                    "step_index": 3,
                },
            }
        )
    mm = caliper.get("measured_move")
    if mm:
        calls.append(
            {
                "name": "draw_measured_move",
                "arguments": {
                    "id": "mm_target_01",
                    "anchor_start": mm["anchor_start"],
                    "anchor_end": mm["anchor_end"],
                    "label": "MM",
                    "step_index": 3,
                },
            }
        )
    return calls
