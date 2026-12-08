"""Stage 02 · 本地密钥保险箱与多模型预设路由表：API Key 本地隔离、.env 读取与单向掩码保护.

设计铁律（对齐 docs/ARCHITECTURE.md 与 Open-Core 安全原则）：
1. 本地物理落盘隔离：所有 API Key 仅保存在受 .gitignore 保护的 .env 或本地 SQLite 表中，绝不写入公开代码仓。
2. 单向脱敏回显：前端查询配置接口永远只收到掩码后的字符串（如 'sk-or****9f5f'），原始明文 Key 仅在后端发起大模型调用那一刻在内存读取。
3. 免费端点隐私分级：针对后缀为 ':free' 的公开日志记录端点自动标记 privacy_logged=True，仅允许处理公开行情与新闻，后续 Stage 09 严禁将私人实盘持仓发往 ':free' 端点。
"""

from __future__ import annotations

from contextlib import closing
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
    "openrouter_deepseek_flash": {
        "label": "DeepSeek V4.1 Flash（文本 · 思考链）",
        "group": "builtin",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "deepseek/deepseek-v4.1-flash",
    },
    "openrouter_nemotron_ultra_free": {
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
    "openrouter_nemotron_free": {
        "label": "Nemotron 3.5 Lightning 30B（文本 · 极速）",
        "group": "builtin",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "nvidia/nemotron-3.5-lightning:free",
    },
    "openrouter_nemotron_omni_free": {
        "label": "Nemotron 3 Nano Omni 30B（文本 / 图像 / 音频）",
        "group": "builtin",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    },
    "openrouter_ernie_flash_free": {
        "label": "ERNIE 5.5 Flash（文本 · 极速）",
        "group": "builtin",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "baidu/ernie-5.5-flash-preview:free",
    },
    "openrouter_particle1_free": {
        "label": "Particle-1（文本 / 图像）",
        "group": "builtin",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "particle-ai/particle-1:free",
    },

    # ---------- 自带 API Key 直连（用户自己的账号）----------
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
        "model": str(raw_map.get("SUBAGENT_MODEL") or "nvidia/nemotron-3.5-lightning:free"),
        "poll_seconds": poll_sec,
        "max_rpm": max_rpm,
        "isolated_session": True,
        "suppress_token": "HEARTBEAT_OK",
    }
