# Visualize_Stock

一张人和 AI 共用的美股研究画布。

我想解决一个具体问题：当我亲手把策略窗口从 50 个交易日拖到 30 个（或挪动一条支撑线锚点）时，工作台能否由固定代码重算结果，并让 AI 准确指出哪个信号变了、为什么变，以及这套方法放到全市场其他股票上是否依然成立？

[![Python](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

**免责声明**：本项目仅用于个人金融工程学习、数据可视化研究与交易纪律记录，不构成任何证券投资咨询或买卖建议。

---

## 当前进展

- **已验证（可本地运行测试与启动页面 · `14 passed`）**：
  - **多周期平行重采样与合成溯源**（`src/engine/resampler.py`）：支持 `NVDA`、`AAPL` 从单一权威日线平行合成 `1D / 1W / 1M / 1Q`，附带底层构成交易日明细（`source_days` / `source_bars`），覆盖美股节假日短周、跨年跨月周与成交量累加守恒验证（`tests/test_resampler.py`）。
  - **SQLite 幂等防重存储与交易日历/23x5 时段对齐**（`src/storage/bars_store.py`、`src/providers/us_equity.py`）：基于 `(symbol, time)` 联合主键防止重复导入导致周/月成交量翻倍；区分 NYSE 法定全天休市日与漏采缺口；对齐 2026-12-06 美股 `23/5` 交易制度（`America/New_York` 冬夏令时切换、`20:00–21:00 ET` 清算停盘窗与 `21:00–24:00 ET` 夜盘跨交易日归属，`tests/test_us_23x5_session.py`）。
  - **FastAPI 多周期看盘与溯源工作台**（`src/app/server.py`、`src/app/static/index.html`）：支持浏览器切换标的与 `1D / 1W / 1M / 1Q` 周期、一键防重同步体检，以及点击任意周期 K 线展开核对底层构成日线（`tests/test_stage01_pipeline.py`）。
- **交互原型（本地验证）**：拖动策略区间重算、多标的 `0%` 同起点比较、追问改动原因与历史逐根盲测回放。
- **正在开发（Stage 02）**：关键事件图钉（`E / S / D / !` 休市顺延对齐与前 20 日量能分位数参考带）及右侧 AI 归因助手接入。

---

## 快速验证

```powershell
# 1. 创建并激活虚拟环境（Python 3.12+）
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. 安装依赖
pip install -r requirements.txt

# 3. 运行全部自动化测试
pytest -x

# 4. 启动本地 Web 工作台（浏览器访问 http://127.0.0.1:8000）
uvicorn app.server:app --reload --app-dir src
```
