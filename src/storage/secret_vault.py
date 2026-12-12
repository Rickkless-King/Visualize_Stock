"""Stage 02 · 本地密钥保险箱与多模型预设路由表：API Key 本地隔离、.env 读取与单向掩码保护.

设计铁律（对齐 docs/ARCHITECTURE.md 与 Open-Core 安全原则）：
1. 本地物理落盘隔离：所有 API Key 仅保存在受 .gitignore 保护的 .env 或本地 SQLite 表中，绝不写入公开代码仓。
2. 单向脱敏回显：前端查询配置接口永远只收到掩码后的字符串（如 'sk-or****9f5f'），原始明文 Key 仅在后端发起大模型调用那一刻在内存读取。
3. 免费端点隐私分级：针对后缀为 ':free' 的公开日志记录端点自动标记 privacy_logged=True，仅允许处理公开行情与新闻，后续 Stage 09 严禁将私人实盘持仓发往 ':free' 端点。
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
from typing import Any

from dotenv import dotenv_values

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"
DEFAULT_VAULT_DB = PROJECT_ROOT / "data" / "market_bars.sqlite3"

PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    # ---------- 内置免费：打开网站就能用，不需要自己配 Key ----------
    # 只保留三个：纯文本最强、视觉专用、全模态（限时）。
    # 为什么 key 仍叫 openrouter_nemotron_free：线上 LLM_PROVIDER 用的就是这个名字，
    # 改名会让 public_guard 的预设校验直接抛错，所以保留 key、只升级 model。
    "openrouter_nemotron_free": {
        "label": "Nemotron 3 Ultra 550B（文本）",
        "group": "builtin",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "nvidia/nemotron-3-ultra-550b-a55b:free",
    },
    "openrouter_nemotron_vl_free": {
        "label": "Nemotron 3.5 Super VL 120B（文本 / 图像 / 视频）",
        "group": "builtin",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "nvidia/nemotron-3.5-super-vl:free",
    },
    "openrouter_muse_ember_free": {
        # 限时免费：OpenRouter 上 meta/muse-ember-1.1:free 目前定价 0，活动期结束后需复核。
        # 它是三个里唯一同时支持音频的，附件含语音时会被自动路由到它。
        "label": "Muse Ember 1.1（文本 / 图像 / 视频 / 音频 · 限时免费）",
        "group": "builtin",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "meta/muse-ember-1.1:free",
    },

    # ---------- 自带 API Key 直连（用户自己的账号）----------
    "openrouter_deepseek_flash": {
        "label": "DeepSeek V4.1 Flash（自带 Key）",
        "group": "byok",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "deepseek/deepseek-v4.1-flash",
    },
    "deepseek": {
        "label": "DeepSeek",
        "group": "byok",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-chat",
    },
    "zhipu_glm": {
        "label": "智谱 GLM",
        "group": "byok",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4-flash",
    },
    "kimi": {
        "label": "Kimi（Moonshot）",
        "group": "byok",
        "base_url": "https://api.moonshot.cn/v1",
        "model": "moonshot-v1-8k",
    },
    "minimax": {
        "label": "MiniMax",
        "group": "byok",
        "base_url": "https://api.minimax.chat/v1",
        "model": "abab6.5s-chat",
    },
    "qwen": {
        "label": "通义千问 Qwen",
        "group": "byok",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
    },
    "openai": {
        "label": "OpenAI",
        "group": "byok",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
    },
    "google_ai_studio": {
        "label": "Google Gemini",
        "group": "byok",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.5-flash",
    },
}


# 为什么是"截止时刻"而不是"定时任务"：Muse Ember 1.1 在 OpenRouter 的限时免费只到
# 2026-12-15 00:00（北京时间）。凌晨没人值守，靠人去改配置必然漏（12-09 就漏过一次）。
# 这里写成代码常量，部署一次后由进程在每次请求时自我判定：过了这个点就自动下架，
# 不依赖任何外部调度，也不会因为忘改而继续按付费价调用。
MUSE_EMBER_FREE_UNTIL = datetime(2026, 12, 15, 0, 0, 0, tzinfo=timezone(timedelta(hours=8)))
MUSE_EMBER_PRESET_KEY = "openrouter_muse_ember_free"


def muse_ember_free_until() -> datetime:
    """读取实际生效的截止时刻：支持 env 覆盖，便于预览环境把时间拨到过去做验证."""
    raw = os.getenv("FIN_MUSE_EMBER_FREE_UNTIL", "").strip()
    if raw:
        try:
            dt = datetime.fromisoformat(raw)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return MUSE_EMBER_FREE_UNTIL


def is_muse_ember_available(now: datetime | None = None) -> bool:
    """Muse Ember 1.1 是否仍处于限时免费期（默认到 2026-12-15 00:00 +08:00 为止）."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment < muse_ember_free_until()


def available_presets(now: datetime | None = None) -> dict[str, dict[str, str]]:
    """返回当前对外的模型预设表：免费期结束后自动剔除 Muse Ember 条目."""
    if is_muse_ember_available(now):
        return dict(PROVIDER_PRESETS)
    return {k: v for k, v in PROVIDER_PRESETS.items() if k != MUSE_EMBER_PRESET_KEY}


def resolve_active_provider(provider: str, now: datetime | None = None) -> str:
    """把已过期的 Muse Ember 路由自动降级到免费 Nemotron，避免活动结束后继续计费."""
    if provider == MUSE_EMBER_PRESET_KEY and not is_muse_ember_available(now):
        return "openrouter_nemotron_free"
    return provider


def mask_api_key(raw_key: str) -> str:
    """将明文 API Key 脱敏为安全掩码字符串（如 'sk-de****cdef'），防止前端页面或截图泄露."""
    clean = (raw_key or "").strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "****"
    return f"{clean[:5]}****{clean[-4:]}"


def init_vault_table(db_path: str | Path) -> None:
    """确保本地 SQLite 中存在 llm_vault 配置表."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS llm_vault (
                slot_id  TEXT PRIMARY KEY,
                provider TEXT NOT NULL,
                base_url TEXT NOT NULL,
                model    TEXT NOT NULL,
                api_key  TEXT NOT NULL
            )
            """
        )
        conn.commit()


def _read_env_defaults(db_path: str | Path) -> dict[str, str]:
    """当使用正式本地工作区数据库时，自动读取项目根目录 .env 作为初始兜底配置（测试临时库隔离不串扰）."""
    file_vals: dict[str, str] = {}
    if Path(db_path).resolve() == DEFAULT_VAULT_DB.resolve() and DEFAULT_ENV_PATH.exists():
        raw_map = dotenv_values(DEFAULT_ENV_PATH)
        file_vals = {k: str(v).strip() for k, v in raw_map.items() if v is not None}

    provider = file_vals.get("LLM_PROVIDER") or os.getenv("LLM_PROVIDER", "deepseek")
    preset = PROVIDER_PRESETS.get(provider, PROVIDER_PRESETS["deepseek"])
    base_url = (file_vals.get("MODEL_BASE_URL") or os.getenv("MODEL_BASE_URL") or preset["base_url"]).strip().rstrip("/")
    model = (file_vals.get("MODEL_NAME") or os.getenv("MODEL_NAME") or preset["model"]).strip()
    # 免费期结束后，若配置仍指向 Muse Ember，就地降级到免费 Nemotron（连带改模型名），
    # 否则过期后每次调用都会按付费价走。
    resolved = resolve_active_provider(provider)
    if resolved != provider:
        provider = resolved
        preset = PROVIDER_PRESETS[resolved]
        base_url = preset["base_url"].strip().rstrip("/")
        model = preset["model"].strip()

    # 若切换到了 Google 直连且配了 GEMINI_API_KEY，优先匹配对应通道 Key
    if provider == "google_ai_studio":
        raw_key = file_vals.get("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY", "")
    elif provider == "zhipu_glm":
        raw_key = file_vals.get("ZHIPU_API_KEY") or os.getenv("ZHIPU_API_KEY", "")
    elif provider == "deepseek" and (file_vals.get("DEEPSEEK_API_KEY") or os.getenv("DEEPSEEK_API_KEY")):
        raw_key = file_vals.get("DEEPSEEK_API_KEY") or os.getenv("DEEPSEEK_API_KEY", "")
    else:
        raw_key = file_vals.get("MODEL_API_KEY") or os.getenv("MODEL_API_KEY", "")

    return {
        "provider": provider,
        "base_url": base_url,
        "model": model,
        "api_key": raw_key.strip(),
    }


def save_llm_config(
    db_path: str | Path,
    provider: str = "deepseek",
    api_key: str = "",
    base_url: str = "",
    model: str = "",
    clear_key: bool = False,
) -> dict[str, Any]:
    """保存或更新大模型连接配置；若未重填 api_key 且非清空操作，则自动复用库内或 .env 已有 Key."""
    init_vault_table(db_path)
    preset = PROVIDER_PRESETS.get(provider, PROVIDER_PRESETS["deepseek"])
    resolved_url = (base_url or preset["base_url"]).strip().rstrip("/")
    resolved_model = (model or preset["model"]).strip()

    existing = load_llm_config(db_path, include_raw_key=True)
    if clear_key:
        final_key = ""
    elif api_key.strip():
        final_key = api_key.strip()
    else:
        final_key = existing.get("api_key", "")

    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO llm_vault (slot_id, provider, base_url, model, api_key)
            VALUES ('default', ?, ?, ?, ?)
            """,
            (provider, resolved_url, resolved_model, final_key),
        )
        conn.commit()

    return load_llm_config(db_path, include_raw_key=False)


def load_llm_config(db_path: str | Path, include_raw_key: bool = False) -> dict[str, Any]:
    """读取当前大模型连接配置（默认仅返回掩码，仅后端网关传 include_raw_key=True 取明文）."""
    init_vault_table(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        row = conn.execute(
            "SELECT provider, base_url, model, api_key FROM llm_vault WHERE slot_id = 'default'"
        ).fetchone()

    if row:
        provider, base_url, model, raw_key = row[0], row[1], row[2], row[3]
        # 已存配置也要过闸门：否则 Muse 免费期结束后，本地/自带 Key 用户只要
        # 之前选过 Muse，就会一直按付费价调用，等于绕开了下架。
        resolved = resolve_active_provider(provider)
        if resolved != provider:
            provider = resolved
            preset = PROVIDER_PRESETS[resolved]
            base_url = preset["base_url"].strip().rstrip("/")
            model = preset["model"].strip()
    else:
        env_cfg = _read_env_defaults(db_path)
        provider = env_cfg["provider"]
        base_url = env_cfg["base_url"]
        model = env_cfg["model"]
        raw_key = env_cfg["api_key"]

    result: dict[str, Any] = {
        "provider": provider,
        "provider_label": PROVIDER_PRESETS.get(provider, {}).get("label", provider),
        "base_url": base_url,
        "model": model,
        "has_key": bool(raw_key),
        "masked_key": mask_api_key(raw_key),
        "privacy_logged": model.endswith(":free"),
    }
    if include_raw_key:
        result["api_key"] = raw_key
    return result


def load_heartbeat_subagent_config() -> dict[str, Any]:
    """读取后台两级分频呼吸门卫 Subagent 配置（Python 30s 0-Token 增量去重 + Nemotron 免费层 <=15 RPM 保护）."""
    raw_map = dotenv_values(DEFAULT_ENV_PATH) if DEFAULT_ENV_PATH.exists() else {}
    poll_sec = max(15, int(raw_map.get("HEARTBEAT_POLL_SECONDS") or os.getenv("HEARTBEAT_POLL_SECONDS", "30")))
    max_rpm = min(20, int(raw_map.get("HEARTBEAT_MAX_RPM") or os.getenv("HEARTBEAT_MAX_RPM", "15")))
    return {
        "base_url": str(raw_map.get("SUBAGENT_BASE_URL") or "https://openrouter.ai/api/v1").rstrip("/"),
        "model": str(raw_map.get("SUBAGENT_MODEL") or "nvidia/nemotron-3-ultra-550b-a55b:free"),
        "poll_seconds": poll_sec,
        "max_rpm": max_rpm,
        "isolated_session": True,
        "suppress_token": "HEARTBEAT_OK",
    }
