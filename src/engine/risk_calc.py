def calc_position_size_and_rr(account_equity, entry_price, stop_price, target_price, max_risk_pct=0.02, min_rr=2.0) -> dict:
    """多头纸上情境，返回 approved、shares、rr 和 reason。

    契约：风险预算为净值乘风险比例；按每股风险反推整股数，同时以可用净值约束买入金额。rr 是收益空间/每股风险。
    边界：低于门槛或不足一股时 approved=False、shares=0；刚好达到门槛允许通过。
    异常：非正净值、无效价格、止损不低于入场或无效风险比例拒绝，说明原因，不能除零。
    """
    raise NotImplementedError("Stage 07：请依据契约独立实现")


def is_extended_session_probe(bar_session, close_price, channel_low) -> dict:
    """对已结束 K 线的收盘价做下轨状态分类。

    契约：返回 probe、confirmed 和 line_style。premarket、afterhours、overnight 严格跌破时只试探，用 dashed。
    边界：regular 严格跌破才确认，用 solid。等于或高于下轨两标记均 False，线型 none。
    异常：无法识别的时段抛 ValueError，禁止默认为常规时段。
    """
    raise NotImplementedError("Stage 07：请依据契约独立实现")
