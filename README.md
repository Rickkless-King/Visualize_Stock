# Visualize_Stock

一张人和 AI 共用的美股研究画布。

我想解决一个具体问题：当我亲手把策略窗口从 50 个交易日拖到 30 个（或挪动一条支撑线锚点）时，工作台能否由固定代码重算结果，并让 AI 准确指出哪个信号变了、为什么变，以及这套方法放到全市场其他股票上是否依然成立？

[![Python](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

**免责声明**：本项目仅用于个人金融工程学习、数据可视化研究与交易纪律记录，不构成任何证券投资咨询或买卖建议。

---

## 当前进展

- **已验证（可本地运行测试）**：`NVDA`、`AAPL` 日线按自然周与自然月平行聚合（`src/engine/resampler.py`），含美股法定节假日短周、跨年跨月周与成交量守恒测试（`tests/test_resampler.py`）。
- **交互原型（本地验证）**：拖动策略区间重算、多标的 `0%` 同起点比较、追问改动原因与历史逐根盲测回放。
- **正在开发（Stage 01）**：接入本地 SQLite 日线防重存储、缺口校验与 FastAPI 多周期切换页面（支持点击周 K 核对底层构成日线）。

---

## 快速验证

```powershell
# 1. 创建并激活虚拟环境（Python 3.12+）
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. 安装依赖
pip install -r requirements.txt

# 3. 运行单元测试
pytest -x
```
