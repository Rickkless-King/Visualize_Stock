"""Stage 02 · 多租户加密密钥保险箱与多模型预设路由表 (SQLite WAL + mtime 缓存 .env + 单向掩码)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

from app.auth_context import decrypt_secret, encrypt_secret, get_current_user_id
from storage.db_pool import db_write, get_connection

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"
DEFAULT_VAULT_DB = PROJECT_ROOT / "data" / "market_bars.sqlite3"

_ENV_CACHE: tuple[int, dict[str, str]] | None = None

PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "openrouter_nemotron_ultra_free": {
        "label": "OpenRouter · Nemotron 3 Ultra 550B (免费榜#1 · 金融#22 旗舰推理)",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "nvidia/nemotron-3-ultra-550b-a55b:free",
    },
    "openrouter_nemotron_vl_free": {
        "label": "OpenRouter · Nemotron 3.5 Super VL 120B (免费榜#3 · 文本/图像/视频多模态)",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "nvidia/nemotron-3.5-super-vl:free",
    },
    "openrouter_nemotron_free": {
        "label": "OpenRouter · Nemotron 3.5 Lightning 30B (免费榜#6 · 极速纯文本门卫)",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "nvidia/nemotron-3.5-lightning:free",
    },
    "openrouter_nemotron_omni_free": {
        "label": "OpenRouter · Nemotron 3 Nano Omni 30B (免费榜#7 · 图/视/音频全模态)",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    },
    "openrouter_ernie_flash_free": {
        "label": "OpenRouter · ERNIE 5.5 Flash (免费榜#2 · >200 tok/s 极速)",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "baidu/ernie-5.5-flash-preview:free",
    },
    "openrouter_particle1_free": {
        "label": "OpenRouter · Particle-1 (免费榜#4 · 文本+图像高效Agent)",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "particle-ai/particle-1:free",
    },
    "openrouter_deepseek_v4": {
        "label": "OpenRouter · DeepSeek V4 Flash (极速高性价比)",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "deepseek/deepseek-v4-flash",
    },
    "openrouter_glm53_flash": {
        "label": "OpenRouter · 智谱 GLM 5.3 FlashX",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "z-ai/glm-5.3-flashx",
    },
    "openrouter_gemini_flash": {
        "label": "OpenRouter · Google Gemini Flash Latest",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "google/gemini-flash-latest",
    },
    "google_ai_studio": {
        "label": "Google AI Studio 直连 (享 Google AI Pro 每月$10赠金)",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.5-flash",
    },
    "deepseek": {
        "label": "DeepSeek 官方直连",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-chat",
    },
    "zhipu_glm": {
        "label": "智谱 BigModel 官方直连",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4-flash",
    },
    "qwen": {
        "label": "通义千问 Qwen (阿里云百炼兼容)",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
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
    get_connection(db_path)


def _cached_env_map() -> dict[str, str]:
    global _ENV_CACHE
    if not DEFAULT_ENV_PATH.exists():
        return {}
    mtime_ns = DEFAULT_ENV_PATH.stat().st_mtime_ns
    if _ENV_CACHE is not None and _ENV_CACHE[0] == mtime_ns:
        return _ENV_CACHE[1]
    raw_map = dotenv_values(DEFAULT_ENV_PATH)
    parsed = {k: str(v).strip() for k, v in raw_map.items() if v is not None}
    _ENV_CACHE = (mtime_ns, parsed)
    return parsed


def _read_env_defaults(db_path: str | Path) -> dict[str, str]:
    """当使用正式本地工作区数据库时，自动读取项目根目录 .env 作为初始兜底配置（测试临时库隔离不串扰）."""
    file_vals: dict[str, str] = {}
    if Path(db_path).resolve() == DEFAULT_VAULT_DB.resolve():
        file_vals = _cached_env_map()

    provider = file_vals.get("LLM_PROVIDER") or os.getenv("LLM_PROVIDER", "deepseek")
    preset = PROVIDER_PRESETS.get(provider, PROVIDER_PRESETS["deepseek"])
    base_url = (file_vals.get("MODEL_BASE_URL") or os.getenv("MODEL_BASE_URL") or preset["base_url"]).strip().rstrip("/")
    model = (file_vals.get("MODEL_NAME") or os.getenv("MODEL_NAME") or preset["model"]).strip()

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


def _slot_id_for(uid: str) -> str:
    return "default" if uid == "local" else f"{uid}:default"


def save_llm_config(
    db_path: str | Path,
    provider: str = "deepseek",
    api_key: str = "",
    base_url: str = "",
    model: str = "",
    clear_key: bool = False,
) -> dict[str, Any]:
    """按当前用户物理隔离保存并静态加密大模型连接配置."""
    uid = get_current_user_id()
    slot_id = _slot_id_for(uid)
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

    stored_cipher = encrypt_secret(final_key)
    with db_write(db_path) as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO llm_vault (slot_id, user_id, provider, base_url, model, api_key)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (slot_id, uid, provider, resolved_url, resolved_model, stored_cipher),
        )
        conn.commit()

    return load_llm_config(db_path, include_raw_key=False)


def load_llm_config(db_path: str | Path, include_raw_key: bool = False) -> dict[str, Any]:
    """读取当前用户的大模型连接配置（默认仅返回掩码，include_raw_key=True 时透明解密）."""
    uid = get_current_user_id()
    slot_id = _slot_id_for(uid)
    conn = get_connection(db_path)
    row = conn.execute(
        "SELECT provider, base_url, model, api_key FROM llm_vault WHERE slot_id = ?",
        (slot_id,),
    ).fetchone()

    if row:
        provider, base_url, model, raw_key = row[0], row[1], row[2], decrypt_secret(row[3])
    else:
        env_cfg = _read_env_defaults(db_path) if uid == "local" else {
            "provider": os.getenv("LLM_PROVIDER", "deepseek"),
            "base_url": PROVIDER_PRESETS.get(os.getenv("LLM_PROVIDER", "deepseek"), PROVIDER_PRESETS["deepseek"])["base_url"],
            "model": PROVIDER_PRESETS.get(os.getenv("LLM_PROVIDER", "deepseek"), PROVIDER_PRESETS["deepseek"])["model"],
            "api_key": "",
        }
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
