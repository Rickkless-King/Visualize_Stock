"""地区语言层验收：CN → 中文，非 CN → 英文，手动覆盖优先，且原始 HTML 不变."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.locale import read_index, render_index, resolve_lang
from app.server import create_app


class _Req:
    def __init__(self, headers: dict[str, str] | None = None, cookies: dict[str, str] | None = None,
                 query: dict[str, str] | None = None) -> None:
        self.headers = headers or {}
        self.cookies = cookies or {}
        self.query_params = query or {}


def test_country_decides_lang() -> None:
    assert resolve_lang(_Req(headers={"cf-ipcountry": "CN"}))[0] == "zh"
    assert resolve_lang(_Req(headers={"cf-ipcountry": "US"}))[0] == "en"
    assert resolve_lang(_Req(headers={"cf-ipcountry": "HK"}))[0] == "zh"
    assert resolve_lang(_Req(headers={"cf-ipcountry": "XX"}))[0] == "en"


def test_manual_override_beats_country() -> None:
    lang, cookie = resolve_lang(
        _Req(headers={"cf-ipcountry": "US"}, query={"lang": "zh"})
    )
    assert (lang, cookie) == ("zh", "zh")
    lang, cookie = resolve_lang(
        _Req(headers={"cf-ipcountry": "CN"}, query={"lang": "en"})
    )
    assert (lang, cookie) == ("en", "en")


def test_cookie_keeps_manual_choice() -> None:
    lang, cookie = resolve_lang(
        _Req(headers={"cf-ipcountry": "CN"}, cookies={"site_lang": "en"})
    )
    assert (lang, cookie) == ("en", None)


def test_render_index_minimal_injection() -> None:
    raw = read_index(Path(__file__).resolve().parents[1] / "src/app/static/index.html")
    zh = render_index(raw, "zh")
    en = render_index(raw, "en")
    assert '<html lang="zh"' in zh and '<html lang="en"' in en
    assert 'window.__SITE_LANG__="zh"' in zh
    assert 'window.__SITE_LANG__="en"' in en
    assert '/static/i18n.js?v=' in en
    assert '/static/contact_link.js?v=' in en
    assert 'x.com/Won58360661Wong' not in en  # 链接由注入脚本加载，源文件保持干净
    # 原始中文按钮仍在文件中 —— 翻译发生在浏览器运行时，源文件零改动。
    assert '>分时<' in en
    # 两个 locale 都只注入两段 script，正文行数一致（中文原文仍在源文件里）。
    assert en.count("<script") - raw.count("<script") == 3
    assert zh.count("<script") - raw.count("<script") == 3


def test_http_routes(tmp_path: Path) -> None:
    client = TestClient(create_app(db_path=tmp_path / "locale.sqlite3"))

    zh = client.get("/", headers={"cf-ipcountry": "CN"})
    assert zh.status_code == 200
    assert zh.headers["content-language"] == "zh"
    assert "window.__SITE_LANG__=\"zh\"" in zh.text

    en = client.get("/", headers={"cf-ipcountry": "US"})
    assert en.status_code == 200
    assert en.headers["content-language"] == "en"
    assert "window.__SITE_LANG__=\"en\"" in en.text

    override = client.get("/?lang=zh", headers={"cf-ipcountry": "US"})
    assert override.headers["content-language"] == "zh"
    assert "site_lang=zh" in override.headers.get("set-cookie", "")

    script = client.get("/static/i18n.js")
    assert script.status_code == 200
    assert "__I18N_READY__" in script.text

    contact = client.get("/static/contact_link.js")
    assert contact.status_code == 200
    assert "x.com/Won58360661Wong" in contact.text
    assert "__CONTACT_X_READY__" in contact.text
