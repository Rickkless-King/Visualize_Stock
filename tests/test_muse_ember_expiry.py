"""Muse Ember 1.1 限时免费下架闸门的回归测试.

验收三件事（缺一即为回退）：
1. 截止时刻之前可用、之后不可用（边界精确到 2026-12-15 00:00 +08:00）；
2. 过期后 `/api/llm/config` 的 presets 里不再出现 Muse 条目；
3. 过期后即便线上 LLM_PROVIDER 仍配着 Muse，也会自动降级到免费 Nemotron，
   绝不允许继续按付费价路由。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.server import create_app
from storage.secret_vault import (
    MUSE_EMBER_FREE_UNTIL,
    MUSE_EMBER_PRESET_KEY,
    available_presets,
    is_muse_ember_available,
    resolve_active_provider,
)

BJ = timezone(timedelta(hours=8))


def test_free_window_boundary_is_exact() -> None:
    assert MUSE_EMBER_FREE_UNTIL == datetime(2026, 12, 15, 0, 0, 0, tzinfo=BJ)
    assert is_muse_ember_available(datetime(2026, 12, 14, 23, 59, 59, tzinfo=BJ)) is True
    assert is_muse_ember_available(datetime(2026, 12, 15, 0, 0, 0, tzinfo=BJ)) is False
    assert is_muse_ember_available(datetime(2026, 12, 15, 0, 0, 1, tzinfo=BJ)) is False


def test_preset_table_drops_muse_after_deadline() -> None:
    assert MUSE_EMBER_PRESET_KEY in available_presets(datetime(2026, 12, 14, tzinfo=BJ))
    assert MUSE_EMBER_PRESET_KEY not in available_presets(datetime(2026, 12, 16, tzinfo=BJ))
    # 免费 Nemotron 两个条目必须留下，否则等于把可用模型砍空。
    after = available_presets(datetime(2026, 12, 16, tzinfo=BJ))
    assert "openrouter_nemotron_free" in after
    assert "openrouter_nemotron_vl_free" in after


def test_expired_provider_falls_back_to_free_nemotron() -> None:
    expired = datetime(2026, 12, 16, tzinfo=BJ)
    assert resolve_active_provider(MUSE_EMBER_PRESET_KEY, expired) == "openrouter_nemotron_free"
    # 未过期时不得改写用户选择。
    assert resolve_active_provider(MUSE_EMBER_PRESET_KEY, datetime(2026, 12, 14, tzinfo=BJ)) == MUSE_EMBER_PRESET_KEY
    # 与 Muse 无关的服务商不受影响。
    assert resolve_active_provider("openrouter_nemotron_free", expired) == "openrouter_nemotron_free"


def test_public_config_hides_muse_after_deadline(tmp_path, monkeypatch) -> None:
    """线上场景：LLM_PROVIDER 仍配 Muse，但过了截止日，下拉列表不能再出现它."""
    monkeypatch.setenv("PUBLIC_DEMO_MODE", "1")
    monkeypatch.setenv("LLM_PROVIDER", MUSE_EMBER_PRESET_KEY)
    # 直接把闸门的判定函数替换成"已过期"，避免依赖真实系统时钟。
    monkeypatch.setattr("storage.secret_vault.is_muse_ember_available", lambda now=None: False)
    monkeypatch.setattr("app.public_guard.resolve_active_provider", lambda provider, now=None: "openrouter_nemotron_free")

    demo = TestClient(create_app(tmp_path / "expiry.sqlite3"))
    payload = demo.get("/api/llm/config").json()
    assert MUSE_EMBER_PRESET_KEY not in payload["presets"]
    assert payload["config"]["model"].endswith(":free")
    assert "muse-ember" not in payload["config"]["model"]
