# Hugging Face Docker Space

选择 Docker SDK、免费 CPU，复制仓库根 Dockerfile 与其 COPY 输入。在 Space README 的 YAML 头写 sdk: docker 和 app_port: 7860，Variables 设置 PORT=7860、PUBLIC_DEMO_MODE=1。不要上传本地数据库或密钥。免费实例休眠后首次打开可能等待唤醒，临时磁盘重启后可清空。访问 /healthz 验证。 [官方说明](https://huggingface.co/docs/hub/spaces-sdks-docker)
