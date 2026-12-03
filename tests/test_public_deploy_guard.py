import httpx
from fastapi.testclient import TestClient

from app import public_guard
from app.server import create_app


def client(tmp_path, monkeypatch, enabled):
    monkeypatch.setenv("PUBLIC_DEMO_MODE", str(int(enabled)))
    return TestClient(create_app(tmp_path / "test.sqlite3"))


def test_local_config_is_writable_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("PUBLIC_DEMO_MODE", raising=False)
    local = TestClient(create_app(tmp_path / "test.sqlite3"))
    assert local.get("/healthz").json() == {"ok": True, "public_demo_mode": False, "version": "0.3.0"}
    assert local.post("/api/llm/config", json={"model": "offline-test"}).status_code == 200


def test_public_config_is_locked_and_request_scoped(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    demo = client(tmp_path, monkeypatch, True)
    assert demo.get("/healthz").json()["public_demo_mode"] is True
    response = demo.post("/api/llm/config", json={"model": "forbidden"})
    assert response.status_code == 403
    assert "保险箱" in response.json()["detail"]
    # Dummy header exercises request scoping without contacting any provider.
    transient = demo.get("/api/llm/config", headers={"X-Demo-API-Key": "unit-test-placeholder"})
    assert transient.json()["config"]["has_key"] is True
    assert "unit-test-placeholder" not in transient.text
    assert demo.get("/api/llm/config").json()["config"]["has_key"] is False
    assert not (tmp_path / "test.sqlite3").exists()


def test_agent_window_expires_and_covers_chat_alias(tmp_path, monkeypatch):
    demo = client(tmp_path, monkeypatch, True)
    now = [100.0]
    monkeypatch.setattr(public_guard, "monotonic", lambda: now[0])
    for _ in range(20):
        assert demo.post("/api/chat/stream", json={"lookback": "bad"}).status_code == 422
    response = demo.get("/api/agent/threads", headers={"X-Forwarded-For": "198.51.100.2"})
    assert response.status_code == 429 and response.headers["Retry-After"] == "60"
    assert demo.get("/healthz").status_code == 200
    now[0] += 60
    assert demo.post("/api/chat/stream", json={"lookback": "bad"}).status_code == 422


def test_temporary_header_only_reaches_one_mock_model_request(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLIC_DEMO_MODE", "1")
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    seen = []

    def model(request):
        seen.append((request.url.host, request.headers["authorization"]))
        return httpx.Response(200, text="data: [DONE]\n\n")

    app = create_app(tmp_path / "workspace.sqlite3", httpx.MockTransport(model))
    demo = TestClient(app)
    pin = {"pin": {"symbol": "US:NVDA", "facts": {}}}
    path = "/api/agent/pin-stream"
    for headers in ({"X-Demo-API-Key": "demo-placeholder"}, {}):
        reply = demo.post(path, json=pin, headers=headers)
        assert reply.status_code == 200 and "event: done" in reply.text
        assert "demo-placeholder" not in reply.text
    assert seen == [("api.deepseek.com", "Bearer demo-placeholder")]
