def walk_forward_splits(n_bars, train_size, test_size) -> list[dict]:
    """Stage 06-lite 的滚动样本外切分；契约仅到数据边界。

    契约：每项含 train_start、train_end、test_start、test_end，均为左闭右开索引。
    数据结构：固定训练窗，测试紧随其后，以 test_size 为步长滚动。
    边界：只返回完整训练和测试窗，尾段不足丢弃，训练与同折测试不得相交。非正窗口或负 n_bars 抛 ValueError。
    """
    raise NotImplementedError("Stage 06-lite：请依据契约独立实现")
