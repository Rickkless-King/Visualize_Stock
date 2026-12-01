"""Stage 02 · 本地密钥保险箱：API Key 本地持久化与脱敏掩码保护.

设计铁律（对齐 docs/ARCHITECTURE.md 与 Open-Core 安全原则）：
1. 本地物理落盘隔离：所有 API Key 仅保存在受 .gitignore 保护的本地 SQLite 表中，绝不写入公开代码仓。
2. 单向脱敏回显：前端查询配置接口永远只收到掩码后的字符串（如 'sk-ab****7890'），原始明文 Key 仅在后端发起大模型调用那一刻在内存读取。
"""

from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import sqlite3
from typing import Any

PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "deepseek": {
        "label": "DeepSeek 官方",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-chat",
    },
    "qwen": {
        "label": "通义千问 Qwen (阿里云百炼兼容)",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
    },
    "openai_compat": {
        "label": "OpenAI 兼容 / 本地 Ollama",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
    },
}


def mask_api_key(raw_key: str) -> str:
    """将明文 API Key 脱敏为安全掩码字符串（如 'sk-ab****7890'），防止前端页面或日志泄露."""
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


def save_llm_config(
    db_path: str | Path,
    provider: str = "deepseek",
    api_key: str = "",
    base_url: str = "",
    model: str = "",
    clear_key: bool = False,
) -> dict[str, Any]:
    """保存或更新大模型连接配置；若未重填 api_key 且非清空操作，则自动保留库内已有 Key."""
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
        provider = "deepseek"
        preset = PROVIDER_PRESETS[provider]
        base_url = os.getenv("MODEL_BASE_URL", preset["base_url"]).strip().rstrip("/")
        model = os.getenv("MODEL_NAME", preset["model"]).strip()
        raw_key = os.getenv("MODEL_API_KEY", "").strip()

    result: dict[str, Any] = {
        "provider": provider,
        "provider_label": PROVIDER_PRESETS.get(provider, {}).get("label", provider),
        "base_url": base_url,
        "model": model,
        "has_key": bool(raw_key),
        "masked_key": mask_api_key(raw_key),
    }
    if include_raw_key:
        result["api_key"] = raw_key
    return result
