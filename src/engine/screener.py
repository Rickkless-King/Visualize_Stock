def resolve_symbol_aliases(query, alias_items) -> list[dict]:
    """从元数据项中返回匹配项，按匹配途径排序。

    契约：代码（带或不带 US:）、英文名、中文名、拼音首字母依次优先；名称支持大小写无关子串，代码与首字母为精确匹配。
    边界：去掉首尾空白；空查询和无匹配返回 []。
    数据结构：返回原记录，每个 symbol 至多一条；同一优先级维持输入顺序。
    """
    raise NotImplementedError("Stage 05：请依据契约独立实现")


def calc_dual_drawdown(bars) -> dict:
    """输出百分数（10 表示 10%），时间序列为升序。

    契约：close_to_close_drawdown_pct 用截至该日的最高收盘价到当日收盘价；high_to_low_drawdown_pct 用截至该日的最高 high 到当日 low。
    边界：日内先高后低是假设的保守幅度上界，不能将日线当成交时间序列。后一天的峰值不能回填到前一天。
    异常：空输入两项均 0；非正价格或 high < low 抛 ValueError。
    """
    raise NotImplementedError("Stage 05：请依据契约独立实现")


def diff_screener_hits(prev_hits, cur_hits, failed_reasons) -> dict:
    """说明每日筛选结果进出，输入为标的代码序列。

    契约：added 为新入选代码，removed 为 {"symbol", "reason"} 字典列表。
    数据结构：各按对应输入顺序去重，failed_reasons 是代码到原因的映射。
    边界：持平返回空列表；淘汰原因缺失时返回“原因未提供”，保留退出记录。
    """
    raise NotImplementedError("Stage 05：请依据契约独立实现")
