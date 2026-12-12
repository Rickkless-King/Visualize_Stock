"""公开演示的按请求配置、健康检查与单进程 IP 滑动窗口."""
from __future__ import annotations

from collections import Counter, deque
from contextvars import ContextVar
from functools import wraps
from math import ceil
import os
from time import monotonic

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from storage.cloud_workspace import guest_cookie, guest_id
from storage.secret_vault import PROVIDER_PRESETS, resolve_active_provider

# None 表示本地请求；空字符串表示公网免 Key 预览。
_request_key: ContextVar[str | None] = ContextVar("demo_request_key", default=None)


def with_public_request_config(local_reader):
    @wraps(local_reader)
    def read(db_path, include_raw_key=False):
        key = _request_key.get()
        if key is None:
            return local_reader(db_path, include_raw_key=include_raw_key)
        # 为什么这里也要过一道 resolve：线上 LLM_PROVIDER 现在就是 Muse Ember，
        # 免费期结束后如果只改前端下拉、不改这条公网默认路由，站点仍会按付费价调用。
        provider = resolve_active_provider(os.getenv("LLM_PROVIDER", "deepseek"))
        preset = PROVIDER_PRESETS[provider]
        if not key and os.getenv("SITE_OPENROUTER_KEY"):
            if preset["base_url"] != "https://openrouter.ai/api/v1" or not preset["model"].endswith(":free"):
                raise ValueError("站点模型必须是 OpenRouter 免费模型")
            key = os.environ["SITE_OPENROUTER_KEY"]
        config = dict(
            provider=provider,
            provider_label=preset["label"],
            model=preset["model"],
            base_url=preset["base_url"],
            has_key=bool(key),
            # 公开站绝不回传任何 key 片段（哪怕是掩码后几位）。
            # 这里放一句说明，前端那句「已配置 (...)」就不会变成空括号让人以为配置坏了。
            masked_key="服务器保险箱" if key else "",
            privacy_logged=preset["model"].endswith(":free"),
        )
        if include_raw_key:
            config["api_key"] = key
        return config

    return read


def install_public_guard(app: FastAPI) -> None:
    enabled = os.getenv("PUBLIC_DEMO_MODE", "0") == "1"
    if enabled and os.getenv("LLM_PROVIDER", "deepseek") not in PROVIDER_PRESETS:
        raise ValueError("公网演示的 LLM_PROVIDER 必须是已注册的服务商")
    cloud = os.getenv("CLOUD_WORKSPACES") == "1"
    secret = os.getenv("WORKSPACE_SIGNING_SECRET", "")
    if cloud and (not enabled or len(secret) < 32):
        raise ValueError("Cloud workspaces require public mode and a stable signing secret")
    if os.getenv("SITE_OPENROUTER_KEY") and not cloud:
        raise ValueError("A site model key requires isolated cloud workspaces")

    arrivals: deque[tuple[float, str]] = deque()
    counts: Counter[str] = Counter()
    # 行情接口限流单独一套：Agent 一次问答要 20–60 秒且会打 LLM，20/min 合理；
    # /api/bars 是纯读接口但会触发取数与重采样，放开到 120/min，防止单个脚本刷爆单实例。
    bar_arrivals: deque[tuple[float, str]] = deque()
    bar_counts: Counter[str] = Counter()

    def _allow(request: Request, arrivals_, counts_, limit: int) -> tuple[bool, int]:
        ip = request.client.host if request.client else "unknown"
        now = monotonic()
        while arrivals_ and arrivals_[0][0] <= now - 60:
            _, expired = arrivals_.popleft()
            counts_[expired] -= 1
            if not counts_[expired]:
                del counts_[expired]
        if counts_[ip] >= limit:
            first = next(ts for ts, host in arrivals_ if host == ip)
            return False, max(1, ceil(first + 60 - now))
        counts_[ip] += 1
        arrivals_.append((now, ip))
        return True, 0

    @app.get("/healthz")
    @app.get("/api/healthz")
    def health():
        return {"ok": True, "public_demo_mode": enabled, "version": "0.3.0"}

    if not enabled:
        return

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path.rstrip("/")
        if path == "/api/llm/config" and request.method == "POST":
            return JSONResponse(
                {"detail": "公网演示模式已锁定服务器保险箱，支持免 Key 预览或使用临时请求头自备 Key"},
                403,
            )
        if path.startswith("/api/agent/") or path == "/api/chat/stream":
            ok, retry = _allow(request, arrivals, counts, 20)
            if not ok:
                return JSONResponse(
                    {"detail": "请求过于频繁，请稍后再试"}, 429, headers={"Retry-After": str(retry)}
                )
        elif path in ("/api/bars", "/api/market/feed") or path.startswith("/api/catalysts/"):
            ok, retry = _allow(request, bar_arrivals, bar_counts, 120)
            if not ok:
                return JSONResponse(
                    {"detail": "行情请求过于频繁，请稍后再试"}, 429, headers={"Retry-After": str(retry)}
                )

        token = _request_key.set(request.headers.get("X-Demo-API-Key", "").strip())
        guest_token = None
        try:
            cookie = ""
            if cloud:
                uid, cookie = guest_cookie(request.cookies.get("__Host-fin_guest"), secret)
                guest_token = guest_id.set(uid)
            response = await call_next(request)
            if cloud:
                response.headers["Cache-Control"] = "private, no-store"
                if request.cookies.get("__Host-fin_guest") != cookie:
                    response.set_cookie(
                        "__Host-fin_guest",
                        cookie,
                        secure=True,
                        httponly=True,
                        samesite="lax",
                        path="/",
                        max_age=31536000,
                    )
            return response
        finally:
            if guest_token is not None:
                guest_id.reset(guest_token)
            _request_key.reset(token)
