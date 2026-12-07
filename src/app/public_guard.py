"""公开演示的按请求配置、健康检查、真实 IP 滑动窗口与多租户身份解析."""
from __future__ import annotations

from collections import Counter, deque
from contextvars import ContextVar
from functools import wraps
from math import ceil
import os
from time import monotonic

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.auth_context import (
    PrincipalContext,
    SESSION_COOKIE_NAME,
    current_principal,
    verify_session_token,
)
from storage.cloud_workspace import guest_cookie, guest_id
from storage.db_pool import resolve_default_db_path
from storage.secret_vault import PROVIDER_PRESETS

# None 表示本地请求；空字符串表示公网免 Key 预览。
_request_key: ContextVar[str | None] = ContextVar("demo_request_key", default=None)
_MAX_TRACKED_ARRIVALS = 4096


def _extract_client_ip(request: Request) -> str:
    """Resolve real caller IP behind Cloud Run / Cloudflare while blocking XFF spoofing when direct."""
    peer = request.client.host if request.client else "unknown"
    if os.getenv("TRUST_PROXY_HEADERS") == "1" or (os.getenv("K_SERVICE") and peer != "testclient"):
        cf_ip = request.headers.get("CF-Connecting-IP", "").strip()
        if cf_ip:
            return cf_ip
        xff = request.headers.get("X-Forwarded-For", "").strip()
        if xff:
            first_hop = xff.split(",", 1)[0].strip()
            if first_hop:
                return first_hop
    return peer


def with_public_request_config(local_reader):
    @wraps(local_reader)
    def read(db_path, include_raw_key=False):
        principal = current_principal.get()
        key = _request_key.get()

        # 已登录账号优先读取个人加密 BYOK Key（跳过站点免费配额限制）
        if principal.is_authenticated and not key:
            byok = local_reader(db_path, include_raw_key=include_raw_key)
            if byok and byok.get("has_key"):
                return byok

        if key is None:
            return local_reader(db_path, include_raw_key=include_raw_key)

        provider = os.getenv("LLM_PROVIDER", "deepseek")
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
            masked_key="",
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
    auth_arrivals: deque[tuple[float, str]] = deque()
    auth_counts: Counter[str] = Counter()
    max_post_bytes = 8 * 1024 * 1024

    @app.get("/healthz")
    @app.get("/api/healthz")
    async def health():
        return {"ok": True, "public_demo_mode": enabled, "version": "0.3.0"}

    @app.middleware("http")
    async def auth_and_public_guard(request: Request, call_next):
        path = request.url.path.rstrip("/")

        # 无论本地或公网模式，统一解析可选的多租户登录态（无 Cookie 时保持 local / 访客隔离）
        raw_session = request.cookies.get(SESSION_COOKIE_NAME, "").strip()
        if not raw_session:
            auth_hdr = request.headers.get("Authorization", "")
            if auth_hdr.startswith("Bearer "):
                raw_session = auth_hdr[7:].strip()
        verified_principal = verify_session_token(raw_session) if raw_session else None
        principal_tok = None
        if verified_principal is not None:
            principal_tok = current_principal.set(verified_principal)

        if request.method == "POST" and (
            path.startswith("/api/agent/")
            or path == "/api/chat/stream"
            or path == "/api/lake/query"
            or path.startswith("/api/auth/")
        ):
            raw_len = request.headers.get("content-length")
            if raw_len is not None:
                try:
                    content_len = int(raw_len)
                except ValueError:
                    content_len = max_post_bytes + 1
                if content_len > max_post_bytes or content_len < 0:
                    if principal_tok is not None:
                        current_principal.reset(principal_tok)
                    return JSONResponse({"detail": "请求体过大（上限 8MB）"}, 413)

        if not enabled:
            try:
                return await call_next(request)
            finally:
                if principal_tok is not None:
                    current_principal.reset(principal_tok)

        if path == "/api/llm/config" and request.method == "POST":
            if not current_principal.get().is_authenticated:
                if principal_tok is not None:
                    current_principal.reset(principal_tok)
                return JSONResponse(
                    {"detail": "公网演示模式已锁定服务器保险箱，支持免 Key 预览、账号 BYOK 或临时请求头自备 Key"},
                    403,
                )

        if path in ("/api/auth/login", "/api/auth/register") and request.method == "POST":
            ip = _extract_client_ip(request)
            now = monotonic()
            while auth_arrivals and (auth_arrivals[0][0] <= now - 60 or len(auth_arrivals) >= _MAX_TRACKED_ARRIVALS):
                _, expired = auth_arrivals.popleft()
                auth_counts[expired] -= 1
                if auth_counts[expired] <= 0:
                    del auth_counts[expired]
            if auth_counts[ip] >= 10:
                first = next(ts for ts, host in auth_arrivals if host == ip)
                if principal_tok is not None:
                    current_principal.reset(principal_tok)
                return JSONResponse(
                    {"detail": "认证尝试过于频繁，请稍后再试"},
                    429,
                    headers={"Retry-After": str(max(1, ceil(first + 60 - now)))},
                )
            auth_counts[ip] += 1
            auth_arrivals.append((now, ip))

        is_expensive_catalyst = (
            path.startswith("/api/catalysts/")
            and (request.query_params.get("force", "").lower() == "true" or path == "/api/catalysts/refresh")
        )
        if (
            path.startswith("/api/agent/")
            or path == "/api/chat/stream"
            or path == "/api/lake/query"
            or is_expensive_catalyst
        ):
            ip = _extract_client_ip(request)
            now = monotonic()
            while arrivals and (arrivals[0][0] <= now - 60 or len(arrivals) >= _MAX_TRACKED_ARRIVALS):
                _, expired = arrivals.popleft()
                counts[expired] -= 1
                if counts[expired] <= 0:
                    del counts[expired]
            if counts[ip] >= 20:
                first = next(ts for ts, host in arrivals if host == ip)
                if principal_tok is not None:
                    current_principal.reset(principal_tok)
                return JSONResponse(
                    {"detail": "请求过于频繁，请稍后再试"},
                    429,
                    headers={"Retry-After": str(max(1, ceil(first + 60 - now)))},
                )
            counts[ip] += 1
            arrivals.append((now, ip))

        header_key = (
            request.headers.get("X-Demo-API-Key", "").strip()
            or request.headers.get("X-User-API-Key", "").strip()
        )
        token = _request_key.set(header_key)
        guest_token = None
        try:
            cookie = ""
            if cloud:
                uid, cookie = guest_cookie(request.cookies.get("__Host-fin_guest"), secret)
                guest_token = guest_id.set(uid)
                if verified_principal is None and principal_tok is None:
                    principal_tok = current_principal.set(
                        PrincipalContext(user_id=f"guest:{uid}", auth_type="guest", is_authenticated=False)
                    )
            response = await call_next(request)
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
            response.headers.setdefault("Referrer-Policy", "no-referrer")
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
            if principal_tok is not None:
                current_principal.reset(principal_tok)
            _request_key.reset(token)
