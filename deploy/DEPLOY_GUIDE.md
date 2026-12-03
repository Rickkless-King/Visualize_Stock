# FastAPI 公网演示部署

Railway 的服务根目录选仓库根，在配置文件路径填写 `/deploy/railway.json`；若服务不支持旧版配置文件，在面板选择根 Dockerfile 并填写健康路径 /healthz。免费额度与账户方案有关，上线前核对用量。Spaces 可选免费 CPU，见 [Docker Space 设置](hf_spaces_dockerfile_notes.md)。

### 手机 4G 验收

- 关闭 Wi-Fi，记录从打开域名到第一根 K 线可见的秒数，分别记录冷启动与刷新。
- 点财报图钉，观察右侧首段和结束状态，记录首段耗时和是否标明免 Key 预览。
- 确认 /healthz 显示 public_demo_mode=true；在连接中心不填凭据尝试保存，确认返回 403 和保险箱锁定提示。

部署包含本套件的提交。仓库根目录是 Docker 构建上下文。学习分支的 Stage 03 留有盲写题；上线画笔功能前在完成盲写的发布版本验证。Docker 构建只带应用、公开剧本和样例 CSV。

| 平台 | 操作 |
|---|---|
| Render | New → Blueprint，选择自己的仓库和发布分支，确认根目录的 render.yaml，点击 Apply。平台提供 PORT，健康检查已设置。 |
| Railway | New Project → Deploy from GitHub repo，选择含 Dockerfile 的发布分支。在 Networking 生成域名，在 Healthcheck 配置 /healthz。服务监听平台注入的 PORT。 |
| Hugging Face Spaces | 创建 Docker Space，把构建上下文放在 Space 根目录。在其 README 顶部的 YAML 元数据设置 sdk: docker 和 app_port: 7860，在 Variables 设置 PORT=7860，推送触发构建。容器以 UID 1000 运行。 |

| 环境变量 | 用途 |
|---|---|
| PUBLIC_DEMO_MODE | 镜像默认 1，锁定共享模型配置，按请求选择预览或临时凭据。本地 Python 默认 0。 |
| PORT | 默认 8000。反向代理连接到此端口。 |
| DB_DIR | 默认 /app/data/state。目录须对 UID 1000 可写。需保存工作表时把可写持久卷挂到此目录；Spaces 有持久存储时可设为 /data。免费实例的临时磁盘可被重置。 |
| LLM_PROVIDER | 公网临时凭据的固定目的地，默认 deepseek，可用 google_ai_studio 等已有预设。前端页面默认走免 Key 预览。 |
| FORWARDED_ALLOW_IPS | 仅填写平台实际受信的反向代理地址或网段。未配置可信代理时，多名访客可能共用一个出口限额。 |

启动后访问 /healthz 核对版本和 public_demo_mode，再点 /api/bars?symbol=NVDA。公开请求可在 HTTPS 下按次发送 X-Demo-API-Key，仅发给所选预设的模型服务商。不要把凭据放进 URL、页面或代理日志。免 Key 请求不会借用服务器保险箱。限流范围是 /api/agent/* 和对应的 /api/chat/stream 别名，每 IP 每分钟 20 次，429 带 Retry-After。配置以单实例单 worker 为基线，多实例部署应在入口共享限额。演示工作表与聊天仍使用共享库，公开演示仅使用可公开的样例内容。

本地验镜像可运行 `docker build -t visualize-stock .` 和 `docker run --rm -p 8000:8000 visualize-stock`。

[Render Blueprint](https://render.com/docs/blueprint-spec) · [Railway Dockerfile](https://docs.railway.com/builds/dockerfiles) · [Spaces Docker](https://huggingface.co/docs/hub/spaces-sdks-docker)
