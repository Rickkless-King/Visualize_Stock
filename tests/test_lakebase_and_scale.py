"""Comprehensive verification tests for ReAct SSE Streaming, Public/Quota Guard, Lakebase, 23/5 precision, and Auth."""
from __future__ import annotations

import asyncio
from datetime import datetime
import json
import time

from fastapi.testclient import TestClient
import httpx

from agent.orchestrator import stream_desk_copilot
from app import public_guard
from app.server import create_app
from engine.series_aligner import build_normalized_overlays
from providers.market_feed import _split_closed_and_active_day
from providers.quote_hub import QuoteHub
from providers.us_equity import NY_TZ, classify_us_session
from storage import market_lake, model_budget


def test_us_early_close_half_day_and_night_trade_date():
    # Thanksgiving Day After: 2026-11-27 closes at 13:00 ET
    dt_open = datetime(2026, 11, 27, 12, 30, tzinfo=NY_TZ)
    dt_closed = datetime(2026, 11, 27, 13, 15, tzinfo=NY_TZ)
    assert classify_us_session(dt_open.timestamp()) == "regular"
    assert classify_us_session(dt_closed.timestamp()) == "after_hours"

    # 21:30 ET night session belongs to next trading day T+1
    bars = [
        {"time": "2026-12-03", "open": 100, "high": 102, "low": 99, "close": 101, "volume": 1000},
        {"time": "2026-12-04", "open": 101, "high": 104, "low": 100, "close": 103, "volume": 1200},
    ]
    night_et = datetime(2026, 12, 3, 21, 30, tzinfo=NY_TZ)
    closed, active = _split_closed_and_active_day(bars, "US:NVDA", True, now_ts=night_et.timestamp())
    assert len(closed) == 1 and closed[0]["time"] == "2026-12-03"
    assert active is not None and active["time"] == "2026-12-04"


def test_quotehub_delta_ring_clearing_and_pubsub():
    hub = QuoteHub(record_ticks=False)
    loop = asyncio.new_event_loop()
    try:
        ev = hub.subscribe(loop)
        with hub._lock:  # noqa: SLF001 - intentional unit probe on ring buffer
            hub._snapshot["NVDA"] = {"ticker": "NVDA", "last_price": 135.5, "fetched_at": int(time.time()), "source": "cnbc"}
            hub._commit_changes_locked(["NVDA"])
        v1, delta1, frame1 = hub.delta_since(-1)
        assert v1 == 1 and "NVDA" in delta1 and frame1 is None

        with hub._lock:  # noqa: SLF001
            hub._snapshot["NVDA"] = {"ticker": "NVDA", "last_price": 135.5, "fetched_at": int(time.time()), "source": "cnbc"}
            hub._commit_changes_locked(["NVDA"])
        v_same, delta_same, _ = hub.delta_since(v1)
        assert v_same == v1 and delta_same is None

        with hub._lock:  # noqa: SLF001
            hub._snapshot["NVDA"] = {"ticker": "NVDA", "last_price": 136.25, "fetched_at": int(time.time()), "source": "cnbc"}
            hub._commit_changes_locked(["NVDA"])
        v2, delta2, frame2 = hub.delta_since(v1)
        assert v2 == 2 and delta2["NVDA"]["last_price"] == 136.25 and frame2 is not None and b"event: ticks" in frame2
        hub.unsubscribe(loop, ev)
    finally:
        loop.close()


def test_lakebase_parquet_asof_sandbox_and_sql_injection(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_DIR", str(tmp_path))
    bars_a = [
        {"time": f"2026-01-{i+1:02d}", "open": 100 + i, "high": 102 + i, "low": 99 + i, "close": 101 + i, "volume": 10000 + i * 100}
        for i in range(30)
    ]
    bars_b = [
        {"time": f"2026-01-{i+1:02d}", "open": 200 + i * 0.5, "high": 203 + i * 0.5, "low": 198 + i * 0.5, "close": 201 + i * 0.5, "volume": 20000}
        for i in range(0, 30, 2)
    ]
    market_lake.upsert_lake_daily_bars("US:NVDA", bars_a)
    market_lake.upsert_lake_daily_bars("OKX:BTC-USDT", bars_b)
    market_lake.register_symbols_meta(
        [
            {"symbol": "US:NVDA", "ticker": "NVDA", "sector": "Technology", "is_xlk_holding": True, "approx_market_cap_b": 3200.0},
            {"symbol": "OKX:BTC-USDT", "ticker": "BTC-USDT", "sector": "Crypto", "is_xlk_holding": False},
        ]
    )
    flushed = market_lake.flush_lake_parquet(tmp_path / "lake")
    assert "daily_bars" in flushed and (tmp_path / "lake" / "daily_bars.parquet").is_file()

    ok_res = market_lake.execute_readonly_semantic_sql(
        "SELECT symbol, COUNT(*) AS n, MAX(close) AS max_c FROM daily_bars GROUP BY symbol ORDER BY max_c DESC"
    )
    assert ok_res["ok"] is True and ok_res["row_count"] >= 2

    for bad_sql in [
        "SELECT * FROM read_parquet('/etc/passwd')",
        "ATTACH '/tmp/x.db' AS x",
        "SELECT 1; DROP TABLE daily_bars",
        "COPY daily_bars TO '/tmp/leak.csv'",
    ]:
        bad_res = market_lake.execute_readonly_semantic_sql(bad_sql)
        assert bad_res["ok"] is False

    audit = market_lake.audit_strategy_across_lake(short_win=3, long_win=8, lookback_days=25)
    assert audit["symbols_evaluated"] >= 2 and isinstance(audit["sector_breakdown"], list)

    aligned = build_normalized_overlays("US:NVDA", bars_a, {"OKX:BTC-USDT": bars_b})
    assert aligned["overlays"][0]["corr_with_primary"] is not None


def test_multitenant_auth_and_lakebase_apis(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_DIR", str(tmp_path))
    monkeypatch.setenv("PUBLIC_DEMO_MODE", "0")
    app = create_app(tmp_path / "market_bars.sqlite3")
    client = TestClient(app)

    r1 = client.post("/api/auth/register", json={"email": "alice@example.com", "password": "secret123", "display_name": "Alice"})
    assert r1.status_code == 200 and r1.json()["ok"] is True
    assert client.get("/api/auth/me").json()["is_authenticated"] is True

    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/auth/me").json()["is_authenticated"] is False
    r_login = client.post("/api/auth/login", json={"email": "alice@example.com", "password": "secret123"})
    assert r_login.status_code == 200 and r_login.json()["user"]["email"] == "alice@example.com"

    scr = client.get("/api/screener/query?limit=10")
    assert scr.status_code == 200 and "items" in scr.json()
    lake = client.post("/api/lake/query", json={"mode": "strategy_audit", "short_win": 5, "long_win": 20})
    assert lake.status_code == 200 and "symbols_evaluated" in lake.json()

    intra_us = client.get("/api/market/intraday?symbol=US:NVDA")
    assert intra_us.status_code == 200 and "points" in intra_us.json()
    intra_btc = client.get("/api/market/intraday?symbol=OKX:BTC-USDT")
    assert intra_btc.status_code == 200 and "points" in intra_btc.json()


def test_progressive_react_sse_streaming_and_tool_delta_assembly(tmp_path):
    bars = [
        {"time": f"2026-01-{i+1:02d}", "open": 100.0, "high": 104.0, "low": 98.0, "close": 102.0, "volume": 1_000_000}
        for i in range(25)
    ]
    call_round = 0
    secret_key = "sk-secret-stream-test-key"

    def _sse_mock(request: httpx.Request) -> httpx.Response:
        nonlocal call_round
        call_round += 1
        if call_round == 1:
            sse_body = (
                'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1","function":{"name":"set_risk_plan_lines","arguments":"{\\"entry_price\\": 102"}}]}}]}\n\n'
                'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":", \\"stop_price\\": 96, \\"target_price\\": 115}"}}]}}]}\n\n'
                "data: [DONE]\n\n"
            )
        else:
            sse_body = (
                'data: {"choices":[{"delta":{"content":"结"}}]}\n\n'
                'data: {"choices":[{"delta":{"content":"构"}}]}\n\n'
                'data: {"choices":[{"delta":{"content":"复"}}]}\n\n'
                'data: {"choices":[{"delta":{"content":"盘"}}]}\n\n'
                "data: [DONE]\n\n"
            )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=sse_body)

    events = list(
        stream_desk_copilot(
            db_path=tmp_path / "stream.sqlite3",
            symbol="US:NVDA",
            timeframe="1D",
            sheet_name="StreamTest",
            bars=bars,
            user_query="设风控线并简述结构",
            isolated_history=[],
            bridged_sheets=[],
            llm_cfg={"api_key": secret_key, "base_url": "https://api.deepseek.com", "model": "deepseek-chat"},
            transport=httpx.MockTransport(_sse_mock),
        )
    )
    ws_acts = [e for e in events if e["event"] == "workspace_action"]
    token_chunks = [e["data"]["text"] for e in events if e["event"] == "token"]
    done_ev = [e for e in events if e["event"] == "done"][-1]

    assert len(ws_acts) == 1 and ws_acts[0]["data"]["type"] == "set_risk_plan"
    assert token_chunks == ["结", "构", "复", "盘"]
    assert done_ev["data"]["ok"] is True and done_ev["data"]["mode"] == "live_desk_react"
    assert secret_key not in json.dumps(events, ensure_ascii=False)


def test_public_guard_quota_byok_bypass_payload_limit_and_proxy_ip(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLIC_DEMO_MODE", "1")
    monkeypatch.setenv("CLOUD_WORKSPACES", "1")
    monkeypatch.setenv("WORKSPACE_SIGNING_SECRET", "s" * 40)
    monkeypatch.setenv("LLM_PROVIDER", "openrouter_nemotron_free")
    monkeypatch.setenv("SITE_OPENROUTER_KEY", "sk-or-site-shared-placeholder-123456")
    monkeypatch.setenv("TRUST_PROXY_HEADERS", "1")
    monkeypatch.setenv("DB_DIR", str(tmp_path))

    reserve_calls = 0

    def _fake_reserve():
        nonlocal reserve_calls
        reserve_calls += 1
        if reserve_calls >= 2:
            raise RuntimeError("网站共享模型额度已用完，请稍后再试或填入个人临时 Key")

    monkeypatch.setattr(model_budget, "reserve", _fake_reserve)

    def _model(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text='data: {"choices":[{"delta":{"content":"OK"}}]}\n\ndata: [DONE]\n\n')

    app = create_app(tmp_path / "guard.sqlite3", httpx.MockTransport(_model))
    client = TestClient(app)

    # 1) Shared key triggers reserve() on call 1, hits quota block on call 2 without leaking SITE_OPENROUTER_KEY
    r_ok = client.post("/api/agent/pin-stream", json={"pin": {"symbol": "US:NVDA", "facts": {}}})
    assert r_ok.status_code == 200 and "event: done" in r_ok.text
    assert r_ok.headers["X-Content-Type-Options"] == "nosniff"

    r_quota = client.post("/api/agent/pin-stream", json={"pin": {"symbol": "US:NVDA", "facts": {}}})
    assert r_quota.status_code == 200 and "event: error" in r_quota.text and "额度已用完" in r_quota.text
    assert "sk-or-site-shared" not in r_quota.text

    # 2) User BYOK header bypasses reserve() cleanly
    r_byok = client.post(
        "/api/chat/stream",
        json={"symbol": "US:NVDA", "timeframe": "1D", "message": "分析结构"},
        headers={"X-Demo-API-Key": "sk-user-byok-key-999"},
    )
    assert r_byok.status_code == 200 and '"ok": true' in r_byok.text and "sk-user-byok-key" not in r_byok.text

    # 3) Payload size guard (>8MB -> 413)
    r_big = client.post(
        "/api/chat/stream",
        content=b"{}",
        headers={"Content-Type": "application/json", "Content-Length": str(9 * 1024 * 1024)},
    )
    assert r_big.status_code == 413

    # 4) Proxy IP rate-limit isolation & /api/auth/login brute-force cap (10 req/60s)
    now = [200.0]
    monkeypatch.setattr(public_guard, "monotonic", lambda: now[0])
    for _ in range(10):
        res = client.post("/api/auth/login", json={"email": "nobody@example.com", "password": "wrong"}, headers={"CF-Connecting-IP": "203.0.113.10"})
        assert res.status_code == 401
    blocked = client.post("/api/auth/login", json={"email": "nobody@example.com", "password": "wrong"}, headers={"CF-Connecting-IP": "203.0.113.10"})
    assert blocked.status_code == 429
    # Different CF-Connecting-IP is isolated and allowed
    other_ip = client.post("/api/auth/login", json={"email": "nobody@example.com", "password": "wrong"}, headers={"CF-Connecting-IP": "203.0.113.11"})
    assert other_ip.status_code == 401
