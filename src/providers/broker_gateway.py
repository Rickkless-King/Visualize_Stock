class LocalPaperBroker:
    """教学用长仓模拟账户；不连接真实券商。"""

    def __init__(self, initial_cash=100_000.0):
        """创建按实例隔离的本地模拟账户。

        契约：初始现金 initial_cash，持仓为空。
        边界：零现金允许创建账户。
        异常：负数或非有限初始金额抛 ValueError。
        """
        raise NotImplementedError("Stage 09-lite：请依据契约独立实现")

    def get_account_summary(self) -> dict:
        """返回 cash 与 positions 快照。

        契约：positions 为按 symbol 索引的整股数映射。
        边界：新账户的 positions 为空；每个实例独立。
        数据结构：修改返回的字典不应篡改账户状态。
        """
        raise NotImplementedError("Stage 09-lite：请依据契约独立实现")

    def submit_order_draft(self, draft, *, human_confirmed=False, risk_approved=False) -> dict:
        """接受含 symbol、side、quantity、price 的纸上订单草稿。

        契约：两个门禁必须均为布尔值 True，才允许执行模拟买卖；返回 approved 和 reason。
        边界：整股正数量、正有限价格、买入现金充足或卖出持仓充足；拒单时状态不变。
        异常：缺少人工确认、未过风控、无效方向或载荷都返回 approved=False，不发出任何真实订单。
        """
        raise NotImplementedError("Stage 09-lite：请依据契约独立实现")
