"""Stage 04–09 契约考卷的收集与红区状态感知。

为什么需要这个文件：
1. 考卷文件名以 `contract_` 开头，必须在 `pyproject.toml` 的 `python_files` 登记才会被收集；
2. 红区仍是桩（函数体 `raise NotImplementedError`）时，断言必然失败。这里自动给这些用例打上
   `xfail(raises=NotImplementedError)`，让全量套件与 CI 保持绿，避免"考卷存在但没人跑"；
3. 一旦本人盲写完成，桩标记自动消失，断言立刻变成真实门禁——写错就红，不会被静默放过。

设计要点：只按"目标红区模块是否仍为桩"判断，不改动任何考卷文件本身，
因此考卷的原始断言与边界条件完全保留给盲写者自己面对。
"""

from __future__ import annotations

import importlib
import inspect
from pathlib import Path

import pytest

# 考卷文件 → 它考核的红区模块
CONTRACT_TO_RED_ZONE = {
    "contract_stage04.py": "engine.strategy_runner",
    "contract_stage05.py": "engine.screener",
    "contract_stage06_lite.py": "engine.ml_signal_lab",
    "contract_stage07.py": "engine.risk_calc",
    "contract_stage08.py": "engine.replay_window",
    "contract_stage09_lite.py": "providers.broker_gateway",
}


def _still_stub(module_name: str) -> bool:
    """判断目标红区模块里是否还有未实现的桩函数。

    只看本模块自己定义的函数与方法（用 __module__ 过滤），避免把 import 进来的
    其他模块函数误判成桩；必须连类方法一起扫，否则像 `LocalPaperBroker` 这种
    以类形式给出的红区会被漏判（实测漏判会让考卷直接变红）。导入失败也按桩处理，
    保证考卷不会因环境问题变红。
    """
    try:
        mod = importlib.import_module(module_name)
    except Exception:
        return True

    candidates = []
    for obj in vars(mod).values():
        if getattr(obj, "__module__", "") != module_name:
            continue
        if inspect.isfunction(obj):
            candidates.append(obj)
        elif inspect.isclass(obj):
            for member in vars(obj).values():
                if inspect.isfunction(member):
                    candidates.append(member)

    for func in candidates:
        try:
            source = inspect.getsource(func)
        except (OSError, TypeError):
            continue
        if "NotImplementedError" in source:
            return True
    return False


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    stub_cache: dict[str, bool] = {}
    for item in items:
        module_name = CONTRACT_TO_RED_ZONE.get(Path(str(item.fspath)).name)
        if module_name is None:
            continue
        if module_name not in stub_cache:
            stub_cache[module_name] = _still_stub(module_name)
        if stub_cache[module_name]:
            item.add_marker(
                pytest.mark.xfail(
                    raises=NotImplementedError,
                    reason=f"{module_name} 红区待盲写（桩未实现）",
                    strict=False,
                )
            )
