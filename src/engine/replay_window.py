def visible_bars_as_of(bars, as_of) -> list[dict]:
    """Stage 08 遮罩回放，只交付截止日期及以前的日线。

    契约：bars 按 ISO 交易日升序；as_of 为 ISO 日期，比较含当天。
    边界：早于首日或空数据返回 []；休市日截止无须补造 K 线。
    数据结构：结果按原顺序独立复制，不暴露后续日线或修改底图。
    """
    raise NotImplementedError("Stage 08：请依据契约独立实现")
