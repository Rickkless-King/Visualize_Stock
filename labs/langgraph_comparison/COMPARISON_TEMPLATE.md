# 手写 orchestrator 与 LangGraph 观察表

运行 `python labs/langgraph_comparison/langgraph_react_demo.py`。本实验用固定决策函数代替远程模型，工具循环由 StateGraph 实际执行。

| 观察问题 | 手写版的运行证据 | LangGraph 的运行证据 | 我会怎样选择，为什么 |
|---|---|---|---|
| 消息状态由谁更新？ | | | |
| 如何声明并验证工具输入？ | | | |
| 工具结果如何交给下一轮？ | | | |
| 何时结束，异常由谁处理？ | | | |
| 如何观察、复现和测试一次执行？ | | | |
