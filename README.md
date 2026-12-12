# Visualize_Stock

**一张人和 AI 共用的美股研究画布。**

在图上拖一根支撑线、把策略窗口从 50 个交易日缩到 30 个，工作台会重算全部指标，AI 紧跟着指出**哪个信号变了、为什么变**，并把结论画回同一张图上。

**简体中文** · [English](README.en.md)

[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Tests](https://img.shields.io/badge/tests-57%20passed-brightgreen)](tests/)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Live](https://img.shields.io/badge/live-fin.wyx--ai.com-ff6b35)](https://fin.wyx-ai.com)

---

## 演示（73 秒）

[![Visualize_Stock 演示：打开标签、看 1D 走势、让 Agent 边说边画](assets/video/poster_zh.png)](assets/video/visualize_stock_demo_zh.mp4)

▶ 点击封面在 GitHub 播放页观看，或直接下载 [`visualize_stock_demo_zh.mp4`](assets/video/visualize_stock_demo_zh.mp4)（1440×900 · 68 秒 · H.264）。

<!--
为什么用「封面图 + 链接」而不是 <video> 标签：
GitHub 的 README 渲染只会把 user-attachments/assets/... 这类上传到 GitHub 自己的视频
渲染成内嵌播放器；指向仓库内文件的 <video src="assets/..."> 不会出画面（CSP 也会拦）。
要让视频在 README 里直接内嵌播放，需在 GitHub 网页编辑 README 时把 mp4 拖进编辑框，
拿到 https://github.com/user-attachments/assets/xxxx 之后替换掉下面这段即可。
-->


> 在线体验：**[https://fin.wyx-ai.com](https://fin.wyx-ai.com)** · 打开即用，内置免费模型，无需配置 Key。

---

## 这个项目想解决什么

大多数行情软件能画线，但画完就停在图上：改一个参数，你得目测判断信号变没变；问 AI「为什么」，它只能给通用财经套话，因为它看不见你图上的东西。

这里换了个方向——**让 AI 和用户在同一个坐标系里工作**：

1. **数字由代码算，不由模型猜。** 拐点、箱体、缺口、量能分位、风控盈亏比全部是确定性算法（`src/engine/`），模型只负责解释和决策调用哪个工具。
2. **AI 画的每一笔都是可寻址对象。** 每条线有 ID，讲解段落与图层 1:1 绑定，点哪句话高亮哪组线。
3. **改参数之后 AI 知道变了什么。** 拖线产生结构化差量（`action_deltas`），模型拿到的是「旧值→新值」而不是一张新截图。

---

## 核心能力

### 图与数据

- **多周期平行重采样**（`src/engine/resampler.py`）：日线为唯一权威源，平行合成 `1D / 1W / 1M / 1Q`，保留 `source_days / source_bars` 构成明细，跨节假日短周与跨年周成交量守恒。
- **美股 23/5 交易制度对齐**（`src/providers/us_equity.py`）：按 `America/New_York` 自动切冬夏令时，五段切分（夜盘 / 盘前 / 常规 / 盘后 / 清算窗）；夜盘成交按 SEC、DTCC 规则归属**下一交易日**，不生成周日 K 线。
- **分时图的诚实画法**：相邻点间隔超过 6 分钟即视为断档，连续段连线、断档段只画散点——避免把「没数据」误读成「暴跌」。
- **事件图钉与前瞻时间轨**（`src/engine/pin_detector.py`）：财报 `E`、拆股 `S`、分红 `D`、跳空异动 `!` 跨假日顺延吸附；未来催化事件等比映射到右侧时间轴。
- **量能分位带**：前 20 周期 `P10~P90` 参考带与落带覆盖率。
- **全市场检索**：518 只核心池带中文名、10,338 只全市场代码（SEC + S&P 500 + Nasdaq 100 交叉验证），`NVDA / 英伟达 / BRK-B` 任意输入毫秒归一。

### 人机协同

- **边说边画**（`src/agent/orchestrator.py`）：标准 ReAct 闭环（Reason → Act → Observe → 循环），模型先读结构卡尺，再分步调用几何画笔，每轮产出增量推给前端，**首字延迟 0.1 秒级**。
- **意图裁剪工具集**：纯解读 0 个工具、工作台操作 4 个、画线复盘 10 个。少挂一个 schema 就少一段每轮重算的 prefill，也避免模型「为了用而用」多跑一轮。
- **任务化 Run**（`src/storage/run_store.py`）：生成放后台线程，断线（切标签、刷新）不丢答案，回来按序号续订阅；正在看的那条会被提到队首。
- **会话物理隔离**：不同工作表绑定独立 `thread_id`，切到「AAPL 分析」绝不串入「NVDA 分析」的上下文。
- **多模态附件**：图片 / 视频 / 音频走模型能力路由，缺能力的模型不会被硬塞。
- **密钥保险箱**（`src/storage/secret_vault.py`）：API Key 只落 `.env` 或本地 SQLite，前端永远只收掩码；公网站点锁定为服务端保险箱，`/api/llm/config` 的写接口直接 403。

### 地区自适应

- **中英双语界面**（`src/app/locale.py` + `src/app/static/i18n.js`）：按 Cloudflare `CF-IPCountry` 判定地区，中国大陆默认简体、其余默认英文；`?lang=zh|en` 可手动覆盖并写 Cookie 记住。

---

## 技术栈

| 层 | 选型 |
|---|---|
| 后端 | FastAPI + Uvicorn，38 个路由，SSE 流式 |
| 前端 | 原生 HTML/CSS/Canvas，无框架、无构建步骤 |
| 存储 | SQLite（本地）/ Firestore（云端访客工作区） |
| 模型 | OpenAI 兼容协议，支持 OpenRouter / DeepSeek / 智谱 / Kimi / MiniMax / Qwen / Gemini 一键切换 |
| 部署 | Docker → Cloud Run，单实例常驻 + 0% 预览分流 |

---

## 目录结构

```
src/
├── agent/        编排器、工具 schema、提示词、催化剂策展
├── app/          FastAPI 入口、地区语言层、公网守卫、静态前端
├── engine/       重采样、结构卡尺、图钉检测、风控计算
├── providers/    行情取数、报价池、LLM 网关
└── storage/      SQLite 存储、会话仓库、密钥保险箱、Run 注册表
tests/            57 条自动化测试（pytest）
assets/video/     演示视频与封面
```

---

## 快速开始

```bash
# 1. 环境（Python 3.12+）
python -m venv .venv
source .venv/bin/activate        # Windows: .\.venv\Scripts\Activate.ps1

# 2. 依赖
pip install -r requirements.txt

# 3. 配置模型（可选：不配也能跑本地确定性预览）
cp .env.example .env             # 填入自己的 Key

# 4. 测试
pytest -x

# 5. 启动（浏览器打开 http://127.0.0.1:8000）
uvicorn app.server:app --reload --app-dir src
```

---

## 当前进展

| 状态 | 内容 |
|---|---|
| **已验证** | 重采样守恒、23/5 时段归属、图钉顺延、会话隔离、密钥掩码、SSE 流式、任务化 Run、地区语言、全市场检索（`57 passed`） |
| **交互原型** | 拖区间重算、多标的同起点比较、拖线差量归因、历史逐根回放 |
| **在研** | 趋势线锚点分歧对比、跨标的相对强弱共振检测 |

---

## 免责声明

本项目仅用于个人金融工程学习、数据可视化研究与交易纪律记录，**不构成任何证券投资咨询或买卖建议**。行情数据来自公开接口，可能存在延迟或缺失；据此做出的任何决策由使用者自行承担。

## License

[Apache-2.0](LICENSE)
