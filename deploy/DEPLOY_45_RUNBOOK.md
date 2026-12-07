# 45 只观察池上线手册（fin.wyx-ai.com）

> **执行状态：2026-12-07 已完成上线**，实测结果见文末「上线结果」。
>
> 记录时间：2026-12-07。目标：让线上从「只认桶里 19 只、其余 404」变成「45 只全部可用」，
> 并把实时报价链路（QuoteHub + SSE）部署上去，同时保住常驻实例。
>
> 顺序不能颠倒：**先把数据补进桶，再切服务**。反过来会出现 26 只 404 的白板期。

---

## 现状基线（2026-12-07 实测）

| 项 | 现状 |
|---|---|
| 线上可用标的 | **19 / 45**，缺 26 只，返回 `{"detail":"该标的尚未发布行情"}` (404) |
| 缺失清单 | PANW CRWD NET ANT USO BE IREN NBIS CRWV GEV OKLO VEEV MSTR TEM KO DRAM IGV MUU GFS NOK CBRS DELL GLW XLV XLF LITE |
| 服务配置 | Cloud Run `workbench` · us-central1 · min-instances **0** · max 2 · 512Mi · 1 CPU · 并发 20 |
| 环境变量 | `PUBLIC_DEMO_MODE=1`、`CLOUD_WORKSPACES=1`、`MARKET_BUCKET=visualizestock-market-data`、`LLM_PROVIDER=openrouter_nemotron_free` |
| 密钥 | `WORKSPACE_SIGNING_SECRET=workbench-session:latest`、`SITE_OPENROUTER_KEY=SITE_OPENROUTER_KEY:latest` |
| 刷新任务 | Cloud Run Job `market-refresh`（标的清单写死在 Job 参数里，不在代码里） |
| 定时器 | Cloud Scheduler `market-daily`，Asia/Shanghai 06:00 |

---

## Step 0 · 先看清 Job 当前是怎么跑的

**不要跳过这步。** Job 的符号清单在 GCP 里，不在仓库里，改之前必须先确认它的 command / args 形态。

```bash
gcloud run jobs describe market-refresh --region=us-central1 \
  --format="yaml(spec.template.template.containers[0].command, spec.template.template.containers[0].args, spec.template.template.containers[0].env)"
```

把输出贴出来，再决定下一步用哪种写法。两种可能：

- 若 args 形如 `["-m","storage.market_cloud","visualizestock-market-data","US:AAPL",...]`
  → 直接按 Step 1 的 A 方案整体替换。
- 若 args 里带 `--app-dir` 或其他自定义入口 → 按 B 方案只追加参数，别整体重写。

---

## Step 1 · 把 45 只发布进桶

### A 方案（推荐）：用 `--watchlist` 与 App 共用同一份清单

`src/storage/market_cloud.py` 已支持两个新参数：

| 参数 | 作用 |
|---|---|
| `--watchlist` | 发布 `providers/quote_hub.py` 里的 `WATCHLIST` 全量（45 只），与应用报价枢纽共用一份清单，杜绝两边漂移 |
| `--include-crypto` | 额外发布 `OKX:` 现货对，避免原有加密快照因参数替换而停止更新 |

```bash
gcloud run jobs update market-refresh --region=us-central1 \
  --args="-m,storage.market_cloud,visualizestock-market-data,--watchlist,--include-crypto"
```

> 若 Step 0 显示 Job 依赖 `PYTHONPATH` 或 `--app-dir`，补上：
> `--set-env-vars=PYTHONPATH=/app/src`（注意 env 是整体替换，见下方「已知坑」）。

### B 方案：保留原参数，只把缺的标的追加进去

```bash
gcloud run jobs update market-refresh --region=us-central1 \
  --args="<原参数原样保留>,"US:PANW","US:CRWD",...   # 逐个补 26 只
```

### 执行并等结果

```bash
gcloud run jobs execute market-refresh --region=us-central1 --wait
gcloud run jobs executions list --job=market-refresh --region=us-central1 --limit=1
```

期望：退出码 0，日志末尾打印 `完成 45/45`（或 45+加密对）。任一只失败会打印 `FAILED <sym>:` 并在结尾汇总，退出码为 1。

---

## Step 2 · 验证桶已齐（此时还没动服务，线上仍是旧行为）

```bash
python scripts/verify_live_symbols.py
```

- 输出 `全部就位，可以切流量。` 才继续
- 仍缺的标的会列出清单，回到 Step 1 排查该标的为何抓不到（Yahoo 无数据 / 代码写错）

> 注意：这一步验证的是「桶里有没有」，不是「服务能不能读」——桶是服务的数据源，桶齐了服务才会回应。

---

## Step 3 · 部署新代码 + 常驻实例

```bash
gcloud run deploy workbench --source . --region=us-central1 \
  --min-instances=1 --max-instances=2 --memory=512Mi --cpu=1 --concurrency=20 \
  --set-env-vars=PUBLIC_DEMO_MODE=1,CLOUD_WORKSPACES=1,MARKET_BUCKET=visualizestock-market-data,LLM_PROVIDER=openrouter_nemotron_free,QUOTE_HUB_INFLIGHT=3,QUOTE_HUB_MIN_INTERVAL=0.32 \
  --set-secrets=WORKSPACE_SIGNING_SECRET=workbench-session:latest,SITE_OPENROUTER_KEY=SITE_OPENROUTER_KEY:latest
```

关键点：

- `--min-instances=1`：**必须**。min 为 0 时实例闲置会被回收，报价枢纽线程随之消失，下个访客要等冷启动 2–5 秒。
- `QUOTE_HUB_INFLIGHT` / `QUOTE_HUB_MIN_INTERVAL`：报价枢纽的并发度与提交间隔，**可随时改环境变量调参，无需重建镜像**。
- `--set-env-vars` 与 `--set-secrets` 都是**整体替换**，必须把上面所有项一次列全，否则会丢配置（历史上 `--set-secrets` 漏写曾导致启动直接崩溃）。

---

## Step 4 · 实测并发上限，再决定调多快

### 看枢纽状态

```bash
curl -s https://fin.wyx-ai.com/api/market/ticks | python -m json.tool | head -40
```

重点看 `stats.last_latency_s`（上游单轮往返）。本地绕跨境是 1.2 秒，us-central1 直连预计 0.2–0.4 秒。

### 按 RTT 调参

| 实测 RTT | 建议 `QUOTE_HUB_INFLIGHT` | 建议 `QUOTE_HUB_MIN_INTERVAL` | 预期刷新间隔 |
|---|---|---|---|
| > 1.0s | 3 | 0.32 | ~0.4s |
| 0.4–1.0s | 4–6 | 0.20 | ~0.15s |
| < 0.4s | 6–8 | 0.12 | ~0.05s |

```bash
gcloud run services update workbench --region=us-central1 \
  --update-env-vars=QUOTE_HUB_INFLIGHT=6,QUOTE_HUB_MIN_INTERVAL=0.20
```

调完观察 30 分钟 `stats.errors` 是否仍为 0、有无 429。出现错误就退回上一档。

### 端到端验收

```bash
# SSE 推送是否通
curl -N "https://fin.wyx-ai.com/api/market/stream?symbols=US:NVDA,US:PLTR" --max-time 5
```

期望每秒能看到 `event: ticks` 帧；若 5 秒内一帧都没有，检查 Cloud Run 是否缓冲了流式响应。

---

## 已知坑（都是踩过的）

1. **`--set-env-vars` / `--set-secrets` 是整体替换**，不是追加。漏一项就丢一项，密钥丢失会导致启动校验直接崩。
2. **`/healthz` 被 Google 前端拦截**，健康检查要用 `/api/healthz`。
3. **min-instances=0 会杀掉常驻枢纽**，这是唯一会让「线上比本地更慢」的配置项。
4. **SSE 占 Cloud Run 并发额度**：并发 20 意味着同时最多 20 个浏览器挂着推送流。人多时要么调大 `--concurrency`，要么把 SSE 降级成轮询。
5. **公开演示模式限流**只作用于 `/api/agent/*` 与 `/api/chat/stream`（每 IP 每分钟 20 次），行情接口不受影响。
6. **换域名映射**用 `gcloud beta run domain-mappings delete --domain=fin.wyx-ai.com --region=us-central1`，必须带 `--domain=`，位置参数会报错。

---

## 回滚

```bash
gcloud run revisions list --service=workbench --region=us-central1 --limit=3
gcloud run services update-traffic workbench --region=us-central1 --to-revisions=<上一个修订版>=100
```

数据侧无需回滚：`publish()` 写入是增量合并（按交易日去重后整篇覆盖），只会变全不会变残。

---

## 上线结果（2026-12-07 实测）

| 项 | 结果 |
|---|---|
| 发布标的 | **62 只**（56 美股 + 6 加密对），Job `market-refresh-6jsq5` 成功，耗时 1m16s |
| 桶内文件 | 66 个（62 新增 + 4 个历史遗留） |
| 线上覆盖 | **45 / 45 可用**，全部 `as_of=2026-12-04` |
| 服务修订版 | `workbench-00011-55b`（min-instances=1，timeout=1800） |
| 上游 RTT | **0.079 s**（本地绕跨境是 1.2 s，快 15 倍） |
| 推送频率 | SSE **141 帧/分**，中位间隔 **418 ms** |
| 枢纽刷新 | **146 轮/分**，7×24 后台运行，0 错误 |

### 关键发现：上游会「软限流」

用 Cloud Run 的环境做了一组压测，结论很明确——**响应变慢而非报错**，所以只看错误码会被骗：

| 配置 | RTT | 刷新率 | 判断 |
|---|---|---|---|
| 3 路 / 0.32s | 0.106 s | 186 轮/分 | 可用，但压过之后会被降速 |
| **2 路 / 0.40s** | **0.079 s** | **146 轮/分** | ✅ **生产采用** |
| 3 路 / 0.15s | 3.35 s | 41 轮/分 | ❌ 被降速 |
| 4 路 / 0.12s | 5.50 s | 41 轮/分 | ❌ 被降速，且惩罚持续约 5 分钟 |

**教训**：`QUOTE_HUB_INFLIGHT × (1 / QUOTE_HUB_MIN_INTERVAL)` 超过约 4 次/秒后，CNBC 不返回 429，而是把单次响应从 0.1 秒拖到 3–5 秒，**实际吞吐反而掉到原来的 1/4**。调参必须同时看 `stats.last_latency_s`，不能只看 `stats.errors`。

### 关于「更快」的天花板

夜盘实测 NVDA 约 20 秒才成交出一个新价，PLTR/PANW/SPY 经常整分钟不动。当前 146 轮/分的刷新速度已经是源端更新速度的 **约 50 倍**，继续提频只会放大空转与限流风险。要真正进到毫秒级，只能换逐笔行情源（Polygon / Alpaca / 富途 OpenAPI）。

### 无客户端时枢纽是否停摆

`min-instances=1` + 默认 CPU 节流下，实测静置 25 秒仍有 78 轮完成——空闲实例获得的基线 CPU 足够驱动这个轻量循环，不会冻结。
