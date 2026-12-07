"""Stage 03 · Agent 2.0 标准几何画笔注册表与坐标吸附执行器 (Function Calling Tools).

设计铁律（对齐 docs/ARCHITECTURE.md 第四.3节）：
1. 显式 JSON Schema 工具注册 (CANVAS_TOOLS_SCHEMA)：完整遵循 OpenAI Function Calling 规范，供大模型自主决策调用：
   - 第 0 把侦察工具：`inspect_structure_caliper`（先向 Python 索要精确波峰波谷、缺口与 MM 卡尺坐标，严禁盲画）；
   - 5 把标准几何画笔：`set_context_banner`、`draw_zone`、`draw_trendline`、`draw_measured_move`、`draw_arrow_mark`。
2. 针尖级防穿模硬约束：即使大模型传入的价格存在微小偏差，执行器也会强制将端点吸附至卡尺锚点 (H1/L1...) 或对应 K 线的真实最高/最低针尖，100% 杜绝趋势线悬空穿模！
"""

from __future__ import annotations

from typing import Any, Callable

from engine.risk_calc import evaluate_interactive_risk_lines
from engine.structure_detector import calc_measured_move_levels
from providers.us_equity import get_symbol_meta, normalize_symbol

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

DESK_TOOLS_SCHEMA: list[dict[str, Any]] = [
    *CANVAS_TOOLS_SCHEMA,
    {
        "type": "function",
        "function": {
            "name": "overlay_compare_series",
            "description": "工作台工具：在不破坏当前底图走势的前提下，同图叠加最多 4 只对比股票/ETF/加密（自动切换可视起点 0.00% 收益率同轴对比），或清除对比。",
            "parameters": {
                "type": "object",
                "properties": {
                    "symbols": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "要叠加的标的列表，如 ['AMD', 'QQQ']",
                    },
                    "clear": {"type": "boolean", "description": "设为 true 则清空全部同图对比标的"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_workspace_grid",
            "description": "工作台工具：将画布切换为单图 (1x1)、双图 (1x2) 或四宫格 (2x2)，支持预设「当前股四周期共振」或「同业四股对比」。",
            "parameters": {
                "type": "object",
                "properties": {
                    "layout": {"type": "string", "enum": ["1x1", "1x2", "2x2"], "description": "分屏布局"},
                    "preset": {
                        "type": "string",
                        "enum": ["", "four_timeframes", "peer_leaders"],
                        "description": "快捷预设：four_timeframes 自动排当前股 1D/1W/1M/1Q；peer_leaders 排同业核心股",
                    },
                    "panes": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "symbol": {"type": "string"},
                                "timeframe": {"type": "string", "enum": ["1D", "1W", "1M", "1Q"]},
                            },
                        },
                        "description": "自定义子图列表，每项含 symbol 与 timeframe",
                    },
                },
                "required": ["layout"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_risk_plan_lines",
            "description": "工作台工具：在画布上设置或调整『入场 / 止损 / 止盈』三条交互式风控线，返回 Python 精确计算的盈亏比 R 与 ATR 倍数。",
            "parameters": {
                "type": "object",
                "properties": {
                    "entry_price": {"type": "number", "description": "参考入场价格"},
                    "stop_price": {"type": "number", "description": "参考止损价格"},
                    "target_price": {"type": "number", "description": "参考止盈目标价格"},
                    "enabled": {"type": "boolean", "description": "是否开启显示风控三线，默认 true"},
                },
                "required": ["entry_price", "stop_price", "target_price"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "clear_or_toggle_replay_layer",
            "description": "工作台工具：在不影响底图行情与用户风控线的前提下，清空或显隐 AI 复盘画笔图层。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["clear", "hide", "show"], "description": "clear 清空 / hide 隐藏 / show 显示"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screen_market_universe",
            "description": "工作台工具（DuckDB Lake）：按板块、最小区间收益率或最大回撤从全市场 45+ 标的湖仓中快速选股对比。",
            "parameters": {
                "type": "object",
                "properties": {
                    "sector": {"type": "string", "description": "板块筛选，如 'Technology' / 'Crypto' / 'Index'，可空"},
                    "min_return_pct": {"type": "number", "description": "最小区间涨跌幅（%），可空"},
                    "max_drawdown_pct": {"type": "number", "description": "最大允许收盘回撤（%），如 15，可空"},
                    "lookback_days": {"type": "integer", "description": "统计回看天数，默认 30"},
                    "limit": {"type": "integer", "description": "最多返回条数，默认 10"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_market_lake",
            "description": "工作台工具（Lakebase OLAP SQL）：在只读 DuckDB 行情湖仓上执行聚合/排行/ASOF跨市场联合查询（只支持 SELECT/WITH）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "sql": {"type": "string", "description": "DuckDB 只读 SELECT / WITH 查询语句，表名可用 daily_bars, symbols_meta"},
                },
                "required": ["sql"],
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
            "gaps": caliper.get("gaps", []),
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


def execute_desk_tool(
    tool_name: str,
    args: dict[str, Any],
    caliper: dict[str, Any],
    bars: list[dict[str, Any]],
    drawings: list[dict[str, Any]],
    *,
    symbol: str = "US:NVDA",
    timeframe: str = "1D",
    overlay_summarizer: Callable[[list[str]], list[dict[str, Any]]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]:
    """执行全工作台工具：返回 (tool observation 字典, 新增几何画笔或None, 工作台布局动作或None)."""
    if tool_name == "overlay_compare_series":
        clear_all = bool(args.get("clear", False))
        if clear_all:
            action = {"type": "overlay_compare", "symbols": [], "clear": True}
            return {"ok": True, "action": "cleared_overlays", "symbols": []}, None, action

        raw_list = args.get("symbols") or []
        norm_list: list[str] = []
        primary_norm, _ = normalize_symbol(symbol)
        for item in raw_list:
            ns, _ = normalize_symbol(str(item))
            if ns and ns != primary_norm and ns not in norm_list:
                norm_list.append(ns)
            if len(norm_list) >= 4:
                break
        metrics = overlay_summarizer(norm_list) if (overlay_summarizer and norm_list) else []
        action = {"type": "overlay_compare", "symbols": norm_list, "clear": False}
        return {
            "ok": True,
            "primary_symbol": primary_norm,
            "overlay_symbols": norm_list,
            "normalized_mode": "0_pct_anchored",
            "metrics": metrics,
        }, None, action

    if tool_name == "set_workspace_grid":
        layout = str(args.get("layout") or "2x2")
        if layout not in ("1x1", "1x2", "2x2"):
            layout = "2x2"
        preset = str(args.get("preset") or "")
        primary_norm, primary_tk = normalize_symbol(symbol)
        panes_out: list[dict[str, Any]] = []

        if layout == "1x1":
            panes_out = [{"symbol": primary_norm, "timeframe": timeframe}]
        elif preset == "four_timeframes":
            panes_out = [
                {"symbol": primary_norm, "timeframe": tf}
                for tf in ("1D", "1W", "1M", "1Q")
            ][: (2 if layout == "1x2" else 4)]
        elif preset == "peer_leaders":
            if primary_norm.startswith("OKX:"):
                peers = [primary_norm, "OKX:BTC-USDT", "OKX:ETH-USDT", "OKX:SOL-USDT"]
            elif primary_tk in ("NVDA", "AMD", "AVGO", "TSM", "MU"):
                peers = [primary_norm, "US:AMD", "US:AVGO", "US:QQQ"]
            else:
                peers = [primary_norm, "US:NVDA", "US:SPY", "US:QQQ"]
            dedup: list[str] = []
            for p in peers:
                if p not in dedup:
                    dedup.append(p)
            for p in ("US:AAPL", "US:MSFT", "US:SPY", "US:QQQ"):
                if len(dedup) >= 4:
                    break
                if p not in dedup:
                    dedup.append(p)
            panes_out = [{"symbol": sym, "timeframe": timeframe} for sym in dedup[: (2 if layout == "1x2" else 4)]]
        else:
            raw_panes = args.get("panes") or []
            for p in raw_panes[: (2 if layout == "1x2" else 4)]:
                ns, _ = normalize_symbol(str(p.get("symbol") or primary_norm))
                tf = str(p.get("timeframe") or timeframe)
                if tf not in ("1D", "1W", "1M", "1Q"):
                    tf = timeframe
                panes_out.append({"symbol": ns or primary_norm, "timeframe": tf})
            if not panes_out:
                tfs = ("1D", "1W", "1M", "1Q")
                target_n = 2 if layout == "1x2" else 4
                panes_out = [{"symbol": primary_norm, "timeframe": tfs[k]} for k in range(target_n)]

        for p in panes_out:
            p["meta"] = get_symbol_meta(p["symbol"])
        action = {"type": "set_grid", "layout": layout, "panes": panes_out, "sync_crosshair": True}
        return {"ok": True, "layout": layout, "panes": panes_out}, None, action

    if tool_name == "set_risk_plan_lines":
        enabled = bool(args.get("enabled", True))
        try:
            entry_p = float(args["entry_price"])
            stop_p = float(args["stop_price"])
            target_p = float(args["target_price"])
        except (KeyError, TypeError, ValueError):
            return {"ok": False, "error": "缺少有效的 entry_price / stop_price / target_price 数值"}, None, None
        eval_res = evaluate_interactive_risk_lines(bars, entry_p, stop_p, target_p)
        if not eval_res.get("ok"):
            return eval_res, None, None
        action = {
            "type": "set_risk_plan",
            "risk_plan": {
                "enabled": enabled,
                "entry": eval_res["entry_price"],
                "stop": eval_res["stop_price"],
                "target": eval_res["target_price"],
                "eval": eval_res,
            },
        }
        return eval_res, None, action

    if tool_name == "clear_or_toggle_replay_layer":
        act = str(args.get("action") or "clear")
        if act not in ("clear", "hide", "show"):
            act = "clear"
        if act == "clear":
            drawings.clear()
        return {"ok": True, "action": act}, None, {"type": "replay_layer_visibility", "action": act}

    if tool_name == "screen_market_universe":
        from storage.market_lake import screen_lake_universe

        try:
            res = screen_lake_universe(
                sector=args.get("sector"),
                min_return_pct=args.get("min_return_pct"),
                max_drawdown_pct=args.get("max_drawdown_pct"),
                lookback_days=int(args.get("lookback_days") or 30),
                limit=int(args.get("limit") or 10),
            )
            hits = res.get("items") or []
        except Exception as exc:
            return {"ok": False, "error": str(exc)}, None, None
        action = {"type": "screener_results", "hits": hits}
        return {"ok": True, "count": len(hits), "elapsed_ms": res.get("elapsed_ms", 0.0), "hits": hits}, None, action

    if tool_name == "query_market_lake":
        from storage.market_lake import execute_readonly_semantic_sql

        sql = str(args.get("sql") or "").strip()
        try:
            res = execute_readonly_semantic_sql(sql)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}, None, None
        return res, None, None

    obs, prim = execute_canvas_tool(tool_name, args, caliper, bars, drawings)
    return obs, prim, None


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
