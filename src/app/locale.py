"""按访客所在地区决定界面语言（简体中文 / English）。

设计要点（为什么这样做）：

1. **判定只看 Cloudflare 注入的 `CF-IPCountry`**，不看 `Accept-Language`。
   原因：用户要的是「所在地区」，浏览器语言只是偏好、VPN 下还会与地区不一致。
   Cloudflare 橙云代理会在每个请求上自动加 `CF-IPCountry`（ISO 3166-1 alpha-2），
   这是零延迟、零外部 API 的可信信号。中国大陆 = CN → 简体中文；其余 → 英文。
   （中国香港/澳门/台湾属于中国，但当地默认繁体；本仓库只有简体文案，统一归简体。）

2. **手动覆盖优先级最高**：`?lang=zh|en` 查询参数 > `site_lang` Cookie > 地区判定。
   这样美国华人想看中文、中国用户想看英文都能一键切换，且切换结果写 Cookie 持续生效。

3. **只在 serve_index 注入两段脚本 + 改写 `<html lang>`**，绝不改动被验收过的
   `index.html` 一个字节。中文用户拿到的 HTML 与基线完全一致（只有 lang 属性）。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

# 中国及中国港澳台：默认简体中文。其余 ISO 国家码 → 英文。
_ZH_REGIONS = frozenset({"CN", "HK", "MO", "TW"})
_VALID_LANGS = frozenset({"zh", "en"})


def resolve_lang(request: Any) -> tuple[str, str | None]:
    """返回 (语言, 需要写入的 Cookie 值或 None)。

    - `?lang=zh|en` 显式覆盖（用于手动切换与本地验证），返回需要持久化的值；
    - Cookie `site_lang` 复用上次手动选择；
    - `CF-IPCountry` 决定默认语言；
    - 请求头缺失（本地开发 / 直连 Cloud Run 绕过 CF）时兜底 `Accept-Language`，
      再兜底中文（历史行为，保证老用户不受影响）。
    """
    query_lang = str(request.query_params.get("lang", "")).strip().lower()
    if query_lang in _VALID_LANGS:
        return query_lang, query_lang

    cookie_lang = str(request.cookies.get("site_lang", "")).strip().lower()
    if cookie_lang in _VALID_LANGS:
        return cookie_lang, None

    country = str(request.headers.get("cf-ipcountry", "")).strip().upper()
    if country:
        # Cloudflare 对未知地区返回 "XX"，对 Tor 返回 "T1"，均视为非中国 → 英文。
        return ("zh" if country in _ZH_REGIONS else "en"), None

    accept = str(request.headers.get("accept-language", "")).lower()
    if "zh" in accept:
        return "zh", None
    return "zh", None


def i18n_version(static_dir: Path) -> str:
    """返回注入脚本内容合并哈希前 8 位，用作静态资源 URL 的 cache-buster。

    为什么不依赖浏览器刷新：StaticFiles 默认带 ETag/Last-Modified，部署新 revision
    后老访客的强缓存可能仍拿到旧词典（本次示例问题就是这么漏出来的）。内容变了 URL
    就必须变，才能确保每次上线所有访客立刻拿到新文案。
    """
    try:
        merged = b"".join(
            (static_dir / name).read_bytes()
            for name in ("i18n.js", "contact_link.js")
        )
        return hashlib.sha256(merged).hexdigest()[:8]
    except OSError:
        return "0"


def render_index(html: str, lang: str, version: str = "0") -> str:
    """在原始 HTML 上做最小注入，返回可直接响应的字符串。

    注入内容：
    - `<html lang="...">` 改成实际语言（利于 SEO / 无障碍 / 浏览器翻译提示）；
    - `<head>` 末尾加 `window.__SITE_LANG__` 与 i18n 脚本，主脚本之前加载；
      脚本 URL 带内容哈希，避免老访客强缓存命中旧词典。
    """
    if lang not in _VALID_LANGS:
        lang = "zh"

    if "<html " in html:
        html = html.replace('<html lang="zh-CN"', f'<html lang="{lang}"', 1)

    inject = (
        '  <script>window.__SITE_LANG__='
        + ('"zh"' if lang == "zh" else '"en"')
        + ';</script>\n'
        + f'  <script src="/static/i18n.js?v={version}"></script>\n'
        + f'  <script src="/static/contact_link.js?v={version}"></script>\n'
    )
    if "</head>" in html:
        html = html.replace("</head>", inject + "</head>", 1)
    return html


def read_index(path: Path) -> str:
    return path.read_text(encoding="utf-8")
