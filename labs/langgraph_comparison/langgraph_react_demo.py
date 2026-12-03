"""Deterministic, offline StateGraph experiment. Run directly with Python 3.12."""
import json

try:
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langchain_core.tools import tool
    from langgraph.graph import START, MessagesState, StateGraph
    from langgraph.prebuilt import ToolNode, tools_condition
except ModuleNotFoundError as exc:
    raise SystemExit(f"缺少实验依赖 {exc.name}，请在独立环境运行 python -m pip install 'langgraph>=1,<2'")

# 固定的教学卡尺，避免复制主工程待盲写的算法。
ANCHORS = {"L1": {"date": "2025-12-01", "price": 173.68},
           "L2": {"date": "2025-12-03", "price": 179.11}}


@tool
def inspect_structure_caliper() -> dict:
    """Read the two illustrative points on the lab caliper."""
    return ANCHORS


@tool
def draw_trendline(first: str, second: str) -> dict:
    """Join two named points from the lab caliper."""
    return {"type": "trendline", "p1": ANCHORS[first], "p2": ANCHORS[second]}


def assistant(state: MessagesState):
    latest = state["messages"][-1]
    if isinstance(latest, HumanMessage):
        call = {"name": "inspect_structure_caliper", "args": {}, "id": "inspect-1"}
    elif isinstance(latest, ToolMessage) and latest.name == "inspect_structure_caliper":
        first, second = json.loads(latest.content)
        call = {"name": "draw_trendline", "args": {"first": first, "second": second}, "id": "draw-1"}
    else:
        line = json.loads(latest.content)
        return {"messages": [AIMessage(content=f"final_answer: 已连接 {line['p1']} 与 {line['p2']}")]}
    return {"messages": [AIMessage(content="", tool_calls=[call])]}


def main():
    graph = StateGraph(MessagesState)
    graph.add_node("assistant", assistant)
    graph.add_node("tools", ToolNode([inspect_structure_caliper, draw_trendline]))
    graph.add_edge(START, "assistant")
    graph.add_conditional_edges("assistant", tools_condition)
    graph.add_edge("tools", "assistant")
    result = graph.compile().invoke({"messages": [HumanMessage(content="读取卡尺并画线")]})
    for msg in result["messages"]:
        if isinstance(msg, ToolMessage):
            print(msg.name, msg.content)
    print(result["messages"][-1].content)


if __name__ == "__main__":
    main()
