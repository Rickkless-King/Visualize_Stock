"""公开演示的按请求配置与单进程 IP 滑动窗口。"""
from __future__ import annotations

from collections import Counter, deque
from contextvars import ContextVar
from functools import wraps
from math import ceil
import os
from time import monotonic

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from storage.secret_vault import PROVIDER_PRESETS


# None 表示本地请求；空字符串表示公网免 Key 预览。
_request_key: ContextVar[str | None] = ContextVar("demo_request_key", default=None)


def with_public_request_config(local_reader):
    @wraps(local_reader)
    def read(db_path, include_raw_key=False):
        key = _request_key.get()
        if key is None:
            return local_reader(db_path, include_raw_key=include_raw_key)
        provider = os.getenv("LLM_PROVIDER", "deepseek")
        preset = PROVIDER_PRESETS[provider]
        config = dict(provider=provider, provider_label=preset["label"],
                      model=preset["model"], base_url=preset["base_url"],
                      has_key=bool(key), masked_key="", privacy_logged=preset["model"].endswith(":free"))
        if include_raw_key:
            config["api_key"] = key
        return config
    return read


def install_public_guard(app: FastAPI) -> None:
    enabled = os.getenv("PUBLIC_DEMO_MODE", "0") == "1"
    if enabled and os.getenv("LLM_PROVIDER", "deepseek") not in PROVIDER_PRESETS:
        raise ValueError("公网演示的 LLM_PROVIDER 必须是已注册的服务商")
    arrivals: deque[tuple[float, str]] = deque()
    counts: Counter[str] = Counter()

    @app.get("/healthz")
    def health():
        return {"ok": True, "public_demo_mode": enabled, "version": "0.3.0"}

    if not enabled:
        return

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path.rstrip("/")
        if path == "/api/llm/config" and request.method == "POST":
            return JSONResponse({"detail": "公网演示模式已锁定服务器保险箱，支持免 Key 预览或使用临时请求头自备 Key"}, 403)
        if path.startswith("/api/agent/") or path == "/api/chat/stream":
            ip = request.client.host if request.client else "unknown"
            now = monotonic()
            # 同一事件循环内检查和登记之间不 await。队列仅保留最近一分钟的已接纳请求。
            while arrivals and arrivals[0][0] <= now - 60:
                _, expired = arrivals.popleft()
                counts[expired] -= 1
                if not counts[expired]:
                    del counts[expired]
            if counts[ip] >= 20:
                first = next(ts for ts, host in arrivals if host == ip)
                return JSONResponse({"detail": "请求过于频繁，请稍后再试"}, 429,
                                    headers={"Retry-After": str(max(1, ceil(first + 60 - now)))})
            counts[ip] += 1
            arrivals.append((now, ip))
        token = _request_key.set(request.headers.get("X-Demo-API-Key", "").strip())
        try:
            return await call_next(request)
        finally:
            _request_key.reset(token)
