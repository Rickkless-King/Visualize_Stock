"""Stage 01 · 第 1 站：美股日线行情取数器、全市场统一词典 (85+ 标的) 与 23/5 交易时段归属器."""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta
import json
from pathlib import Path
import threading
import time
from typing import Any
from zoneinfo import ZoneInfo

from engine.resampler import load_daily_csv
from providers.crypto_market import PAIRS as OKX_PAIRS, is_supported_okx_pair
from providers.http_pool import get_http_client
from storage.bars_store import US_EARLY_CLOSE_DATES, US_MARKET_HOLIDAYS
from storage.market_lake import register_symbols_meta

BarDict = dict[str, Any]
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SAMPLE_DIR = PROJECT_ROOT / "data" / "sample"
ALIASES_YAML_PATH = PROJECT_ROOT / "config" / "aliases_sectors.yaml"
NY_TZ = ZoneInfo("America/New_York")

# 高频美股 + 观察池 45 股中英文简称、全称、拼音首字母与品牌色词典
US_EQUITY_CATALOG: list[dict[str, Any]] = [
    {"ticker": "NVDA", "name_zh": "英伟达", "name_en": "NVIDIA Corp.", "pinyin_initials": "ywd", "color": "#76b900", "aliases": ("nvidia", "英伟达", "老黄")},
    {"ticker": "AAPL", "name_zh": "苹果", "name_en": "Apple Inc.", "pinyin_initials": "pg", "color": "#94a3b8", "aliases": ("apple", "苹果")},
    {"ticker": "GTLB", "name_zh": "GitLab", "name_en": "GitLab Inc.", "pinyin_initials": "gtlb", "color": "#fc6d26", "aliases": ("gitlab", "极狐")},
    {"ticker": "TSLA", "name_zh": "特斯拉", "name_en": "Tesla Inc.", "pinyin_initials": "tsl", "color": "#e31937", "aliases": ("tesla", "特斯拉")},
    {"ticker": "MSFT", "name_zh": "微软", "name_en": "Microsoft Corp.", "pinyin_initials": "wr", "color": "#00a4ef", "aliases": ("microsoft", "微软")},
    {"ticker": "GOOGL", "name_zh": "谷歌A", "name_en": "Alphabet Inc.", "pinyin_initials": "gg", "color": "#4285f4", "aliases": ("google", "alphabet", "谷歌", "googl")},
    {"ticker": "GOOG", "name_zh": "谷歌C", "name_en": "Alphabet Inc. Class C", "pinyin_initials": "ggc", "color": "#4285f4", "aliases": ("goog", "谷歌c")},
    {"ticker": "AMZN", "name_zh": "亚马逊", "name_en": "Amazon.com Inc.", "pinyin_initials": "ymx", "color": "#ff9900", "aliases": ("amazon", "亚马逊")},
    {"ticker": "META", "name_zh": "Meta", "name_en": "Meta Platforms", "pinyin_initials": "meta", "color": "#0668e1", "aliases": ("meta", "facebook", "脸书")},
    {"ticker": "AMD", "name_zh": "超威半导体", "name_en": "Advanced Micro Devices", "pinyin_initials": "cwbdt", "color": "#ed1c24", "aliases": ("amd", "超威", "苏妈")},
    {"ticker": "AVGO", "name_zh": "博通", "name_en": "Broadcom Inc.", "pinyin_initials": "bt", "color": "#cc092f", "aliases": ("broadcom", "博通")},
    {"ticker": "TSM", "name_zh": "台积电", "name_en": "Taiwan Semiconductor", "pinyin_initials": "tjd", "color": "#ef4444", "aliases": ("tsmc", "台积电")},
    {"ticker": "NFLX", "name_zh": "奈飞", "name_en": "Netflix Inc.", "pinyin_initials": "nf", "color": "#e50914", "aliases": ("netflix", "奈飞", "网飞")},
    {"ticker": "PLTR", "name_zh": "Palantir", "name_en": "Palantir Technologies", "pinyin_initials": "pltr", "color": "#38bdf8", "aliases": ("palantir", "帕兰提尔")},
    {"ticker": "COIN", "name_zh": "Coinbase", "name_en": "Coinbase Global", "pinyin_initials": "coin", "color": "#0052ff", "aliases": ("coinbase",)},
    {"ticker": "ORCL", "name_zh": "甲骨文", "name_en": "Oracle Corp.", "pinyin_initials": "jgw", "color": "#f80000", "aliases": ("oracle", "甲骨文")},
    {"ticker": "CRM", "name_zh": "赛富时", "name_en": "Salesforce Inc.", "pinyin_initials": "sfs", "color": "#00a1e0", "aliases": ("salesforce", "赛富时")},
    {"ticker": "SNOW", "name_zh": "Snowflake", "name_en": "Snowflake Inc.", "pinyin_initials": "snow", "color": "#29b5e8", "aliases": ("snowflake", "雪花")},
    {"ticker": "NOW", "name_zh": "ServiceNow", "name_en": "ServiceNow Inc.", "pinyin_initials": "now", "color": "#293e40", "aliases": ("servicenow",)},
    {"ticker": "CVLT", "name_zh": "康沃系统", "name_en": "Commvault Systems", "pinyin_initials": "kwxt", "color": "#ff4f64", "aliases": ("commvault", "康沃", "康沃系统")},
    {"ticker": "RBRK", "name_zh": "Rubrik", "name_en": "Rubrik Inc.", "pinyin_initials": "rbrk", "color": "#00b4a0", "aliases": ("rubrik",)},
    {"ticker": "ESTC", "name_zh": "Elastic", "name_en": "Elastic N.V.", "pinyin_initials": "estc", "color": "#fec514", "aliases": ("elastic", "elasticsearch")},
    {"ticker": "MDB", "name_zh": "MongoDB", "name_en": "MongoDB Inc.", "pinyin_initials": "mdb", "color": "#00ed64", "aliases": ("mongodb", "mongo")},
    {"ticker": "DDOG", "name_zh": "Datadog", "name_en": "Datadog Inc.", "pinyin_initials": "ddog", "color": "#632ca6", "aliases": ("datadog",)},
    {"ticker": "PANW", "name_zh": "派拓网络", "name_en": "Palo Alto Networks", "pinyin_initials": "ptwl", "color": "#fa582d", "aliases": ("palo alto", "派拓", "panw")},
    {"ticker": "CRWD", "name_zh": "CrowdStrike", "name_en": "CrowdStrike Holdings", "pinyin_initials": "crwd", "color": "#e01e5a", "aliases": ("crowdstrike", "众击")},
    {"ticker": "NET", "name_zh": "Cloudflare", "name_en": "Cloudflare Inc.", "pinyin_initials": "net", "color": "#f38020", "aliases": ("cloudflare",)},
    {"ticker": "BE", "name_zh": "Bloom能源", "name_en": "Bloom Energy Corp.", "pinyin_initials": "be", "color": "#10b981", "aliases": ("bloom", "bloom energy")},
    {"ticker": "IREN", "name_zh": "Iris能源", "name_en": "IREN Limited", "pinyin_initials": "iren", "color": "#38bdf8", "aliases": ("iris energy", "iren")},
    {"ticker": "NBIS", "name_zh": "Nebius", "name_en": "Nebius Group N.V.", "pinyin_initials": "nbis", "color": "#6366f1", "aliases": ("nebius",)},
    {"ticker": "CRWV", "name_zh": "CoreWeave", "name_en": "CoreWeave Inc.", "pinyin_initials": "crwv", "color": "#0ea5e9", "aliases": ("coreweave",)},
    {"ticker": "GEV", "name_zh": "GE Vernova", "name_en": "GE Vernova Inc.", "pinyin_initials": "gev", "color": "#14b8a6", "aliases": ("ge vernova", "通用能源")},
    {"ticker": "OKLO", "name_zh": "Oklo核能", "name_en": "Oklo Inc.", "pinyin_initials": "oklo", "color": "#f59e0b", "aliases": ("oklo", "微核能")},
    {"ticker": "VEEV", "name_zh": "Veeva系统", "name_en": "Veeva Systems Inc.", "pinyin_initials": "veev", "color": "#f59e0b", "aliases": ("veeva",)},
    {"ticker": "MSTR", "name_zh": "微策略", "name_en": "Strategy Inc.", "pinyin_initials": "wcl", "color": "#d9232e", "aliases": ("microstrategy", "微策略", "strategy")},
    {"ticker": "TEM", "name_zh": "Tempus AI", "name_en": "Tempus AI Inc.", "pinyin_initials": "tem", "color": "#8b5cf6", "aliases": ("tempus",)},
    {"ticker": "KO", "name_zh": "可口可乐", "name_en": "The Coca-Cola Company", "pinyin_initials": "kkkl", "color": "#f40009", "aliases": ("coca-cola", "coke", "可口可乐")},
    {"ticker": "GFS", "name_zh": "格芯", "name_en": "GlobalFoundries Inc.", "pinyin_initials": "gx", "color": "#f97316", "aliases": ("globalfoundries", "格芯")},
    {"ticker": "NOK", "name_zh": "诺基亚", "name_en": "Nokia Oyj", "pinyin_initials": "njy", "color": "#005aff", "aliases": ("nokia", "诺基亚")},
    {"ticker": "DELL", "name_zh": "戴尔科技", "name_en": "Dell Technologies", "pinyin_initials": "dekj", "color": "#007db8", "aliases": ("dell", "戴尔")},
    {"ticker": "GLW", "name_zh": "康宁", "name_en": "Corning Incorporated", "pinyin_initials": "kn", "color": "#0072ce", "aliases": ("corning", "康宁")},
    {"ticker": "LITE", "name_zh": "Lumentum", "name_en": "Lumentum Holdings", "pinyin_initials": "lite", "color": "#38bdf8", "aliases": ("lumentum",)},
    {"ticker": "ANT", "name_zh": "ANT", "name_en": "ANT Watchlist Ticker", "pinyin_initials": "ant", "color": "#64748b", "aliases": ()},
    {"ticker": "DRAM", "name_zh": "DRAM", "name_en": "DRAM Watchlist Ticker", "pinyin_initials": "dram", "color": "#64748b", "aliases": ()},
    {"ticker": "MUU", "name_zh": "2倍做多美光ETF", "name_en": "Direxion Daily MU Bull 2X", "pinyin_initials": "muu", "color": "#0072ce", "aliases": ()},
    {"ticker": "CBRS", "name_zh": "CBRS", "name_en": "CBRS Watchlist Ticker", "pinyin_initials": "cbrs", "color": "#64748b", "aliases": ()},
    {"ticker": "MU", "name_zh": "美光科技", "name_en": "Micron Technology", "pinyin_initials": "mgkj", "color": "#0072ce", "aliases": ("micron", "美光")},
    {"ticker": "ARM", "name_zh": "Arm", "name_en": "Arm Holdings", "pinyin_initials": "arm", "color": "#0091bd", "aliases": ("arm",)},
    {"ticker": "BABA", "name_zh": "阿里巴巴", "name_en": "Alibaba Group", "pinyin_initials": "albb", "color": "#ff6a00", "aliases": ("alibaba", "阿里巴巴", "阿里")},
    {"ticker": "PDD", "name_zh": "拼多多", "name_en": "PDD Holdings", "pinyin_initials": "pdd", "color": "#e02e24", "aliases": ("pinduoduo", "temu", "拼多多")},
    {"ticker": "SPY", "name_zh": "标普500ETF", "name_en": "SPDR S&P 500 ETF", "pinyin_initials": "bp500", "color": "#10b981", "aliases": ("sp500", "标普500", "标普"), "is_etf": True},
    {"ticker": "QQQ", "name_zh": "纳指100ETF", "name_en": "Invesco QQQ Trust", "pinyin_initials": "nz100", "color": "#8b5cf6", "aliases": ("nasdaq100", "纳斯达克", "纳指"), "is_etf": True},
    {"ticker": "USO", "name_zh": "美国原油ETF", "name_en": "United States Oil Fund", "pinyin_initials": "mgyy", "color": "#f59e0b", "aliases": ("oil", "原油"), "is_etf": True},
    {"ticker": "IGV", "name_zh": "北美软件ETF", "name_en": "iShares Expanded Tech-Software ETF", "pinyin_initials": "bmrj", "color": "#38bdf8", "aliases": ("software etf", "软件etf"), "is_etf": True},
    {"ticker": "XLV", "name_zh": "医疗保健ETF", "name_en": "Health Care Select Sector SPDR", "pinyin_initials": "ylbj", "color": "#10b981", "aliases": ("healthcare etf", "医疗etf"), "is_etf": True},
    {"ticker": "XLF", "name_zh": "金融行业ETF", "name_en": "Financial Select Sector SPDR", "pinyin_initials": "jrhy", "color": "#3b82f6", "aliases": ("financial etf", "金融etf"), "is_etf": True},
]

CRYPTO_CATALOG: list[dict[str, Any]] = [
    {"ticker": "BTC-USDT", "name_zh": "比特币", "name_en": "Bitcoin Spot", "pinyin_initials": "btb", "color": "#f7931a", "aliases": ("btc", "bitcoin", "比特币", "大饼")},
    {"ticker": "ETH-USDT", "name_zh": "以太坊", "name_en": "Ethereum Spot", "pinyin_initials": "ytf", "color": "#627eea", "aliases": ("eth", "ethereum", "以太坊")},
    {"ticker": "SOL-USDT", "name_zh": "Solana", "name_en": "Solana Spot", "pinyin_initials": "sol", "color": "#14f195", "aliases": ("sol", "solana", "索拉纳")},
    {"ticker": "XNVDA-USDT", "name_zh": "英伟达代币", "name_en": "NVIDIA Tokenized Stock", "pinyin_initials": "ywddb", "color": "#76b900", "aliases": ("xnvda",)},
    {"ticker": "XAAPL-USDT", "name_zh": "苹果代币", "name_en": "Apple Tokenized Stock", "pinyin_initials": "pgdb", "color": "#94a3b8", "aliases": ("xaapl",)},
    {"ticker": "XTSLA-USDT", "name_zh": "特斯拉代币", "name_en": "Tesla Tokenized Stock", "pinyin_initials": "tsldb", "color": "#e31937", "aliases": ("xtsla",)},
]


def _load_yaml_sector_items() -> list[dict[str, Any]]:
    """Zero-dependency fast parser for config/aliases_sectors.yaml."""
    if not ALIASES_YAML_PATH.is_file():
        return []
    items: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for raw_line in ALIASES_YAML_PATH.read_text(encoding="utf-8").splitlines():
        line = raw_line.rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        if line.startswith("  - "):
            if cur:
                items.append(cur)
            cur = {}
            line = "    " + line[4:]
        if cur is None or ":" not in line or not line.startswith("    "):
            continue
        k, v = line.strip().split(":", 1)
        k = k.strip()
        v = v.strip()
        if v.startswith('"') and v.endswith('"'):
            val: Any = v[1:-1]
        elif v == "true":
            val = True
        elif v == "false":
            val = False
        elif v == "null":
            val = None
        elif v.startswith("["):
            try:
                val = json.loads(v)
            except Exception:
                val = []
        elif v.startswith("{"):
            continue
        else:
            try:
                val = float(v) if "." in v else int(v)
            except ValueError:
                val = v
        cur[k] = val
    if cur:
        items.append(cur)
    return items


# Merge YAML 63-ticker universe with US_EQUITY_CATALOG
_MERGED_US_BY_TICKER: dict[str, dict[str, Any]] = {}
for _item in US_EQUITY_CATALOG:
    _MERGED_US_BY_TICKER[_item["ticker"]] = dict(_item)

for _y in _load_yaml_sector_items():
    _tk = str(_y.get("ticker") or "").upper().strip()
    if not _tk:
        continue
    existing = _MERGED_US_BY_TICKER.get(_tk)
    if existing:
        existing.setdefault("sector", _y.get("sector", ""))
        existing.setdefault("is_xlk_holding", bool(_y.get("is_xlk_holding", False)))
        existing.setdefault("themes", _y.get("themes") or [])
        existing.setdefault("approx_market_cap_b", _y.get("approx_market_cap_b"))
        if not existing.get("pinyin_initials") and _y.get("pinyin_initials"):
            existing["pinyin_initials"] = _y["pinyin_initials"]
    else:
        _MERGED_US_BY_TICKER[_tk] = {
            "ticker": _tk,
            "name_zh": str(_y.get("name_zh") or _tk),
            "name_en": str(_y.get("name_en") or _tk),
            "pinyin_initials": str(_y.get("pinyin_initials") or _tk.lower()),
            "color": "#3b82f6",
            "aliases": tuple(x for x in (str(_y.get("pinyin_initials") or "").lower(),) if x),
            "is_etf": _y.get("sector") == "ETF",
            "sector": str(_y.get("sector") or ""),
            "is_xlk_holding": bool(_y.get("is_xlk_holding", False)),
            "themes": _y.get("themes") or [],
            "approx_market_cap_b": _y.get("approx_market_cap_b"),
        }

UNIFIED_US_CATALOG: list[dict[str, Any]] = list(_MERGED_US_BY_TICKER.values())

_ALIAS_TO_META: dict[str, dict[str, Any]] = {}
for _item in UNIFIED_US_CATALOG:
    _t = _item["ticker"].lower()
    _ALIAS_TO_META[_t] = _item
    _ALIAS_TO_META[f"us:{_t}"] = _item
    _ALIAS_TO_META[_item["name_zh"].lower()] = _item
    _ALIAS_TO_META[_item["name_en"].lower()] = _item
    if _item.get("pinyin_initials"):
        _ALIAS_TO_META[_item["pinyin_initials"].lower()] = _item
    for _al in _item.get("aliases") or ():
        _ALIAS_TO_META[str(_al).lower()] = _item

_CRYPTO_ALIAS_TO_META: dict[str, dict[str, Any]] = {}
for _item in CRYPTO_CATALOG:
    _t = _item["ticker"].lower()
    _CRYPTO_ALIAS_TO_META[_t] = _item
    _CRYPTO_ALIAS_TO_META[f"okx:{_t}"] = _item
    _CRYPTO_ALIAS_TO_META[_item["name_zh"].lower()] = _item
    _CRYPTO_ALIAS_TO_META[_item["name_en"].lower()] = _item
    if _item.get("pinyin_initials"):
        _CRYPTO_ALIAS_TO_META[_item["pinyin_initials"].lower()] = _item
    for _al in _item.get("aliases") or ():
        _ALIAS = str(_al).lower()
        _CRYPTO_ALIAS_TO_META[_ALIAS] = _item

# Hydrate DuckDB Lake symbols_meta table once at import
try:
    register_symbols_meta(
        [
            *[
                {
                    "symbol": f"US:{it['ticker']}",
                    "ticker": it["ticker"],
                    "market": "US",
                    "asset_class": "etf" if it.get("is_etf") or it.get("sector") == "ETF" else "us_equity",
                    "name_zh": it.get("name_zh", ""),
                    "name_en": it.get("name_en", ""),
                    "pinyin_initials": it.get("pinyin_initials", ""),
                    "sector": it.get("sector") or ("ETF" if it.get("is_etf") else "Technology"),
                    "is_xlk_holding": bool(it.get("is_xlk_holding", False)),
                    "themes": it.get("themes") or [],
                    "approx_market_cap_b": it.get("approx_market_cap_b"),
                    "currency": "USD",
                }
                for it in UNIFIED_US_CATALOG
            ],
            *[
                {
                    "symbol": f"OKX:{it['ticker']}",
                    "ticker": it["ticker"],
                    "market": "OKX",
                    "asset_class": "crypto_spot",
                    "name_zh": it.get("name_zh", ""),
                    "name_en": it.get("name_en", ""),
                    "pinyin_initials": it.get("pinyin_initials", ""),
                    "sector": "Crypto",
                    "is_xlk_holding": False,
                    "themes": ["Crypto"],
                    "approx_market_cap_b": None,
                    "currency": "USDT",
                }
                for it in CRYPTO_CATALOG
            ],
        ]
    )
except Exception:
    pass


def get_unified_alias_items() -> list[dict[str, Any]]:
    """Return canonical list of symbol metadata dicts for screener / search / Lakebase."""
    out: list[dict[str, Any]] = []
    for it in UNIFIED_US_CATALOG:
        out.append(
            {
                "symbol": f"US:{it['ticker']}",
                "ticker": it["ticker"],
                "name_en": it.get("name_en", it["ticker"]),
                "name_zh": it.get("name_zh", it["ticker"]),
                "pinyin_initials": it.get("pinyin_initials", ""),
                "sector": it.get("sector") or ("ETF" if it.get("is_etf") else "Technology"),
                "is_xlk_holding": bool(it.get("is_xlk_holding", False)),
                "themes": it.get("themes") or [],
                "approx_market_cap_b": it.get("approx_market_cap_b"),
            }
        )
    return out


def normalize_symbol(symbol: str) -> tuple[str, str]:
    """统一标的标识：支持美股简称 ('NVDA'/'英伟达'/'ywd') 及 OKX 现货/股票代币 ('BTC-USDT'/'比特币')."""
    raw = (symbol or "").strip()
    if not raw:
        return "", ""
    low = raw.lower()
    if low in _CRYPTO_ALIAS_TO_META:
        tk = _CRYPTO_ALIAS_TO_META[low]["ticker"]
        return f"OKX:{tk}", tk
    if is_supported_okx_pair(raw):
        tk = raw.upper().removeprefix("OKX:").strip()
        return f"OKX:{tk}", tk
    if low in _ALIAS_TO_META:
        tk = _ALIAS_TO_META[low]["ticker"]
        return f"US:{tk}", tk
    for item in UNIFIED_US_CATALOG:
        if low == item["name_en"].split()[0].lower():
            tk = item["ticker"]
            return f"US:{tk}", tk
    clean = raw.upper()
    if ":" in clean:
        market, ticker = clean.split(":", 1)
        tk_clean = ticker.strip()
        tk_low = tk_clean.lower()
        if market == "OKX" or is_supported_okx_pair(tk_clean):
            return f"OKX:{tk_clean}", tk_clean
        if tk_low in _ALIAS_TO_META:
            tk = _ALIAS_TO_META[tk_low]["ticker"]
            return f"{market}:{tk}", tk
        return f"{market}:{tk_clean}", tk_clean
    return f"US:{clean}", clean


def get_asset_profile(symbol: str) -> dict[str, Any]:
    """根据资产类别返回严谨的市场语言口径、货币单位与防误导展示策略."""
    norm_sym, ticker = normalize_symbol(symbol)
    if not norm_sym:
        return {
            "symbol": "",
            "ticker": "",
            "market": "",
            "asset_class": "empty",
            "currency": "USD",
            "show_adj_label": False,
            "adj_label": "",
            "price_noun": "价格",
            "volume_unit": "shares",
            "volume_unit_zh": "股",
            "monogram": "--",
            "brand_color": "#64748b",
        }
    if norm_sym.startswith("OKX:"):
        is_tokenized = ticker.startswith("X") and "-USDT" in ticker
        hit = _CRYPTO_ALIAS_TO_META.get(ticker.lower()) or {}
        base_code = ticker.split("-", 1)[0][:2]
        return {
            "symbol": norm_sym,
            "ticker": ticker,
            "market": "OKX",
            "asset_class": "tokenized_stock" if is_tokenized else "crypto_spot",
            "currency": "USDT",
            "show_adj_label": False,
            "adj_label": "现货实时",
            "price_noun": "价格",
            "volume_unit": "USDT",
            "volume_unit_zh": "USDT",
            "monogram": base_code,
            "brand_color": hit.get("color", "#f59e0b"),
        }

    hit = _ALIAS_TO_META.get(ticker.lower()) or {}
    is_etf = bool(hit.get("is_etf")) or hit.get("sector") == "ETF" or ticker in {"SPY", "QQQ", "IWM", "DIA", "XLK", "SOXX", "USO", "IGV", "XLV", "XLF"}
    return {
        "symbol": norm_sym,
        "ticker": ticker,
        "market": "US",
        "asset_class": "etf" if is_etf else "us_equity",
        "currency": "USD",
        "show_adj_label": not is_etf,
        "adj_label": "基金净值" if is_etf else "前复权",
        "price_noun": "净值" if is_etf else "股价",
        "volume_unit": "shares",
        "volume_unit_zh": "股",
        "monogram": ticker[:2],
        "brand_color": hit.get("color", "#3b82f6"),
    }


def get_symbol_meta(symbol: str) -> dict[str, Any]:
    """返回标的展示元数据（代码、中英文名称、资产画像与公司 Logo/SVG 双字母兜底）."""
    norm_sym, ticker = normalize_symbol(symbol)
    profile = get_asset_profile(symbol)
    if not norm_sym:
        return {
            "symbol": "",
            "ticker": "",
            "name_zh": "新标签页",
            "name_en": "",
            "logo_url": "",
            "logo_fallback": "",
            "brand_color": "#64748b",
            "monogram": "--",
            "asset_class": "empty",
        }
    if norm_sym.startswith("OKX:"):
        hit = _CRYPTO_ALIAS_TO_META.get(ticker.lower())
        pair_meta = OKX_PAIRS.get(ticker)
        name_zh = hit["name_zh"] if hit else (pair_meta[0] if pair_meta else ticker)
        name_en = hit["name_en"] if hit else (pair_meta[1] if pair_meta else f"{ticker} Spot")
        return {
            "symbol": norm_sym,
            "ticker": ticker,
            "name_zh": name_zh,
            "name_en": name_en,
            "logo_url": "",
            "logo_fallback": "",
            "brand_color": profile["brand_color"],
            "monogram": profile["monogram"],
            "asset_class": profile["asset_class"],
        }

    logo_primary = f"https://assets.parqet.com/logos/symbol/{ticker}?format=png"
    logo_backup = f"https://financialmodelingprep.com/image-stock/{ticker}.png"
    hit = _ALIAS_TO_META.get(ticker.lower())
    if hit:
        return {
            "symbol": norm_sym,
            "ticker": hit["ticker"],
            "name_zh": hit["name_zh"],
            "name_en": hit["name_en"],
            "logo_url": logo_primary,
            "logo_fallback": logo_backup,
            "brand_color": profile["brand_color"],
            "monogram": profile["monogram"],
            "asset_class": profile["asset_class"],
        }
    return {
        "symbol": norm_sym,
        "ticker": ticker,
        "name_zh": ticker,
        "name_en": f"{ticker}.US",
        "logo_url": logo_primary,
        "logo_fallback": logo_backup,
        "brand_color": profile["brand_color"],
        "monogram": profile["monogram"],
        "asset_class": profile["asset_class"],
    }


def search_symbols(query: str = "", limit: int = 8) -> list[dict[str, Any]]:
    """按代码、中文名、英文名、拼音首字母跨市场搜索候选美股、ETF 与加密现货列表."""
    q = (query or "").strip()
    if not q:
        defaults = [get_symbol_meta(item["ticker"]) for item in UNIFIED_US_CATALOG[: max(1, limit - 2)]]
        defaults.extend(get_symbol_meta(item["ticker"]) for item in CRYPTO_CATALOG[:2])
        return defaults[:limit]
    q_low = q.lower()
    matches: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in [*UNIFIED_US_CATALOG, *CRYPTO_CATALOG]:
        haystack = [
            item["ticker"].lower(),
            item["name_zh"].lower(),
            item["name_en"].lower(),
            str(item.get("pinyin_initials") or "").lower(),
            *[str(a).lower() for a in (item.get("aliases") or ())],
        ]
        if any(q_low in h for h in haystack if h):
            seen.add(item["ticker"])
            matches.append(get_symbol_meta(item["ticker"]))
            if len(matches) >= limit:
                break
    clean_upper = q.upper().replace("US:", "").replace("OKX:", "").strip()
    if is_supported_okx_pair(clean_upper) and clean_upper not in seen:
        matches.append(get_symbol_meta(f"OKX:{clean_upper}"))
    elif clean_upper.isalpha() and 1 <= len(clean_upper) <= 6 and clean_upper not in seen:
        matches.append(get_symbol_meta(clean_upper))
    return matches[:limit]


def classify_us_session(
    ts: int | float,
    holidays: set[str] | None = None,
) -> str:
    """按 Nasdaq / NYSE Arca 23/5 美东挂钟、法定假日及半日早盘收盘表切分秒级时段."""
    known_holidays = US_MARKET_HOLIDAYS if holidays is None else holidays
    dt_et = datetime.fromtimestamp(ts, tz=NY_TZ)
    minutes = dt_et.hour * 60 + dt_et.minute

    # 每日 20:00–21:00 ET 为全市场强制清算、除权与系统维护停盘窗
    if 20 * 60 <= minutes < 21 * 60:
        return "clearing_pause"

    # 21:00 ET 开启的夜盘隶属下一日历日；若该目标日为周末或全天法定假日，则对应时段闭市
    nominal_date = dt_et.date() + timedelta(days=1) if dt_et.hour >= 21 else dt_et.date()
    nominal_iso = nominal_date.strftime("%Y-%m-%d")
    if nominal_date.weekday() >= 5 or nominal_iso in known_holidays:
        return "clearing_pause"

    if minutes >= 21 * 60 or minutes < 4 * 60:
        return "night"
    if minutes < 9 * 60 + 30:
        return "pre_market"

    # 半日早盘休市（如感恩节次日、平安夜）：常规盘 13:00 ET 收盘，盘后至 17:00 ET，17:00-21:00 闭市清算
    if nominal_iso in US_EARLY_CLOSE_DATES:
        if minutes < 13 * 60:
            return "regular"
        if minutes < 17 * 60:
            return "after_hours"
        return "clearing_pause"

    if minutes < 16 * 60:
        return "regular"
    return "after_hours"


def resolve_us_trade_date(
    ts: int | float,
    holidays: set[str] | None = None,
) -> str:
    """将 UTC 秒级时间戳转换为美股法定交易日 (Trade Date, 'YYYY-MM-DD')."""
    known_holidays = US_MARKET_HOLIDAYS if holidays is None else holidays
    dt_et = datetime.fromtimestamp(ts, tz=NY_TZ)
    candidate = dt_et.date()

    if dt_et.hour >= 20:
        candidate += timedelta(days=1)

    while candidate.weekday() >= 5 or candidate.strftime("%Y-%m-%d") in known_holidays:
        candidate += timedelta(days=1)

    return candidate.strftime("%Y-%m-%d")


def parse_yahoo_chart_payload(payload: dict[str, Any]) -> list[BarDict]:
    """将 Yahoo Finance 图表接口返回的原始 JSON 字典，解析为项目标准日线字典列表."""
    result = payload["chart"]["result"][0]
    timestamps = result.get("timestamp") or []
    quote = result["indicators"]["quote"][0]

    bars: list[BarDict] = []
    for ts, o, h, l, c, v in zip(
        timestamps,
        quote["open"],
        quote["high"],
        quote["low"],
        quote["close"],
        quote["volume"],
    ):
        if None in (o, h, l, c, v):
            continue
        trade_date = resolve_us_trade_date(ts)
        bars.append(
            {
                "time": trade_date,
                "open": round(float(o), 2),
                "high": round(float(h), 2),
                "low": round(float(l), 2),
                "close": round(float(c), 2),
                "volume": int(v),
            }
        )
    return bars


def fetch_daily_bars(
    symbol: str,
    sample_dir: Path | None = None,
    prefer_offline: bool = False,
) -> list[BarDict]:
    """获取指定美股的已收盘日线序列；联网环境下复用连接池拉取真实日线."""
    _, ticker = normalize_symbol(symbol)
    base_dir = sample_dir or DEFAULT_SAMPLE_DIR
    csv_file = base_dir / f"{ticker.lower()}_daily.csv"

    if prefer_offline and csv_file.exists():
        return load_daily_csv(csv_file)

    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1d&range=1y"
    try:
        resp = get_http_client().get(url, timeout=8.0)
        resp.raise_for_status()
        bars = parse_yahoo_chart_payload(resp.json())
        if bars:
            return bars
    except Exception:
        if csv_file.exists():
            return load_daily_csv(csv_file)
        raise
    return load_daily_csv(csv_file) if csv_file.exists() else []


CNBC_EXT_QUOTE_URL = (
    "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
    "?symbols={symbols}&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json"
)
_CACHE_LOCK = threading.Lock()
_EXT_QUOTE_CACHE: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
_EXT_QUOTE_TTL_SECONDS = 8.0
_INTRADAY_CACHE: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
_INTRADAY_TTL_SECONDS = 30.0
_YAHOO_FULLDAY_CACHE: OrderedDict[str, tuple[float, float]] = OrderedDict()
_YAHOO_FULLDAY_TTL = 3.0
_YAHOO_FULLDAY_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1d&range=1d"


def _to_price(raw: Any) -> float | None:
    try:
        return float(str(raw).replace(",", "").replace("%", "").replace("+", "").strip())
    except (TypeError, ValueError):
        return None


def fetch_us_extended_quote(ticker: str, timeout: float = 5.0) -> dict[str, Any]:
    """单标的兜底报价抓取（严格按当前交易时段选择常规盘 vs 盘前/盘后/夜盘字段）."""
    clean_tk = ticker.upper().removeprefix("US:").strip()
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _EXT_QUOTE_CACHE.get(clean_tk)
        if cached and (now - cached[0]) < _EXT_QUOTE_TTL_SECONDS:
            _EXT_QUOTE_CACHE.move_to_end(clean_tk)
            return dict(cached[1])

    resp = get_http_client().get(CNBC_EXT_QUOTE_URL.format(symbols=clean_tk), timeout=timeout)
    resp.raise_for_status()
    payload = resp.json()
    quotes = ((payload.get("FormattedQuoteResult") or {}).get("FormattedQuote") or [])
    head = quotes[0] if quotes else {}
    ext = head.get("ExtendedMktQuote") or {}

    result: dict[str, Any] = {}
    extended_last = _to_price(ext.get("last"))
    regular_last = _to_price(head.get("last"))
    if extended_last and extended_last > 0:
        result.update(
            {
                "extended_last": round(extended_last, 2),
                "extended_pct": _to_price(ext.get("change_pct")),
                "extended_type": str(ext.get("type") or ""),
                "extended_time": str(ext.get("last_timedate") or ""),
            }
        )
    if regular_last and regular_last > 0:
        result["regular_last"] = round(regular_last, 2)

    sess = classify_us_session(time.time())
    if sess == "regular" and result.get("regular_last"):
        result["last_price"] = result["regular_last"]
        result["source"] = "cnbc_regular"
    elif result.get("extended_type") and result.get("extended_last"):
        result["last_price"] = result["extended_last"]
        result["source"] = "cnbc_extended"
    elif result.get("regular_last"):
        result["last_price"] = result["regular_last"]
        result["source"] = "cnbc_regular"

    with _CACHE_LOCK:
        _EXT_QUOTE_CACHE[clean_tk] = (time.monotonic(), dict(result))
        _EXT_QUOTE_CACHE.move_to_end(clean_tk)
        while len(_EXT_QUOTE_CACHE) > 512:
            _EXT_QUOTE_CACHE.popitem(last=False)
    return result


def fetch_yahoo_fullday(ticker: str, timeout: float = 4.0) -> float | None:
    """读取 Yahoo meta.fulldayPrice（含夜盘与盘前盘后；LRU 线程安全缓存）."""
    clean_tk = ticker.upper().removeprefix("US:").strip()
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _YAHOO_FULLDAY_CACHE.get(clean_tk)
        if hit and (now - hit[0]) < _YAHOO_FULLDAY_TTL:
            _YAHOO_FULLDAY_CACHE.move_to_end(clean_tk)
            return hit[1]
    try:
        resp = get_http_client().get(_YAHOO_FULLDAY_URL.format(ticker=clean_tk), timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        meta = ((payload.get("chart") or {}).get("result") or [{}])[0].get("meta") or {}
        price = _to_price(meta.get("fulldayPrice"))
        if price and price > 0:
            with _CACHE_LOCK:
                _YAHOO_FULLDAY_CACHE[clean_tk] = (time.monotonic(), float(price))
                _YAHOO_FULLDAY_CACHE.move_to_end(clean_tk)
                while len(_YAHOO_FULLDAY_CACHE) > 256:
                    _YAHOO_FULLDAY_CACHE.popitem(last=False)
            return float(price)
    except Exception:
        pass
    return hit[1] if hit else None


def fetch_us_intraday_and_quote(ticker: str, timeout: float = 6.0) -> dict[str, Any]:
    """拉取 5 分钟分时点（30 秒 LRU 缓存）+ 读取常驻 QuoteHub 纯内存现价."""
    from providers.quote_hub import get_hub

    clean_tk = ticker.upper().removeprefix("US:").strip()
    now = time.monotonic()
    snap = None
    with _CACHE_LOCK:
        entry = _INTRADAY_CACHE.get(clean_tk)
        if entry and (now - entry[0]) < _INTRADAY_TTL_SECONDS:
            _INTRADAY_CACHE.move_to_end(clean_tk)
            snap = entry[1]

    if snap is not None:
        intraday_points = [dict(p) for p in snap["points"]]
        regular_price = snap["regular_price"]
        fullday_price = snap.get("fullday_price")
        prev_close = snap["prev_close"]
    else:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{clean_tk}?interval=5m&range=1d&includePrePost=true"
        resp = get_http_client().get(url, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        result = (payload.get("chart") or {}).get("result", [{}])[0]
        meta = result.get("meta") or {}
        timestamps = result.get("timestamp") or []
        quote = (result.get("indicators") or {}).get("quote", [{}])[0]
        closes = quote.get("close") or []

        intraday_points = []
        for ts, c in zip(timestamps, closes):
            if c is None:
                continue
            dt_et = datetime.fromtimestamp(int(ts), tz=NY_TZ)
            intraday_points.append(
                {
                    "ts": int(ts),
                    "time_label": dt_et.strftime("%m-%d %H:%M ET"),
                    "price": round(float(c), 2),
                }
            )
        regular_price = meta.get("regularMarketPrice")
        fullday_price = meta.get("fulldayPrice")
        prev_close = float(
            meta.get("chartPreviousClose")
            or meta.get("previousClose")
            or (intraday_points[0]["price"] if intraday_points else 0.0)
        )
        with _CACHE_LOCK:
            _INTRADAY_CACHE[clean_tk] = (
                time.monotonic(),
                {
                    "points": [dict(p) for p in intraday_points],
                    "regular_price": regular_price,
                    "fullday_price": fullday_price,
                    "prev_close": prev_close,
                },
            )
            _INTRADAY_CACHE.move_to_end(clean_tk)
            while len(_INTRADAY_CACHE) > 256:
                _INTRADAY_CACHE.popitem(last=False)

    session_now = classify_us_session(time.time())
    hub = get_hub()
    hub.prioritize(clean_tk)
    hub_quote = hub.peek(clean_tk)
    if hub_quote and hub_quote.get("last_price"):
        live_price = hub_quote["last_price"]
        source = hub_quote.get("price_source") or "quote_hub"
        ext_type = hub_quote.get("night_type", "")
        ext_time = hub_quote.get("night_time") or ""
    else:
        live_price = fullday_price if session_now != "regular" and fullday_price else regular_price
        source = "yahoo_fullday" if (session_now != "regular" and fullday_price) else "yahoo_v8_live"
        ext_type = ""
        ext_time = ""

    last_val = round(float(live_price), 2) if live_price else 0.0
    while intraday_points and intraday_points[-1].get("live"):
        intraday_points.pop()
    if last_val > 0 and intraday_points:
        if session_now == "regular":
            intraday_points[-1]["price"] = last_val
        elif intraday_points[-1]["price"] != last_val:
            now_et = datetime.now(NY_TZ)
            intraday_points.append(
                {
                    "ts": int(now_et.timestamp()),
                    "time_label": now_et.strftime("%m-%d %H:%M ET"),
                    "price": last_val,
                    "live": True,
                    "extended": True,
                }
            )

    change_pct = round((last_val - prev_close) / prev_close * 100, 2) if prev_close > 0 and last_val > 0 else 0.0
    return {
        "last_price": last_val,
        "prev_close": round(prev_close, 2),
        "change_pct": change_pct,
        "session_now": session_now,
        "extended_type": ext_type,
        "extended_time": ext_time,
        "intraday_points": intraday_points[-220:],
        "source": source,
        "updated_at": datetime.now(NY_TZ).strftime("%H:%M:%S ET"),
    }


SAMPLE_CORPORATE_EVENTS: dict[str, dict[str, list[dict[str, Any]]]] = {
    "US:NVDA": {
        "earnings": [
            {
                "date": "2026-02-25",
                "after_close": True,
                "published_et": "2026-02-25 16:20 ET",
                "title": "FY26Q4 财报披露 (盘后)",
                "summary": "数据中心业务维持高增，盘后发布自动顺延锚定至次日 02-26。复权口径：前复权。",
            },
            {
                "date": "2026-08-26",
                "after_close": True,
                "published_et": "2026-08-26 16:20 ET",
                "title": "FY27Q2 财报超预期 (盘后)",
                "summary": "新一代机柜出货带动营收与指引双超预期，盘后发布顺延锚定至 08-27。复权口径：前复权。",
            },
            {
                "date": "2026-11-19",
                "after_close": True,
                "published_et": "2026-11-19 16:20 ET",
                "title": "FY27Q3 财报及毛利率指引 (盘后)",
                "summary": "单季营收达标但短期毛利率指引趋于审慎，盘后发布顺延锚定至 11-20。复权口径：前复权。",
            },
            {
                "date": "2026-12-20",
                "after_close": True,
                "published_et": "2026-12-20 16:20 ET",
                "title": "FY27Q4 财报预约披露窗口",
                "summary": "下一财季业绩指引与数据中心机柜交付节奏关键验证节点。",
            },
        ],
        "splits": [
            {
                "date": "2026-06-08",
                "after_close": False,
                "published_et": "2026-06-08 08:00 ET",
                "title": "拆股前复权连续性基准核验",
                "summary": "延续 10拆1 前复权价格轴核验，确认历史 K 线无除权断层伪缺口。",
            }
        ],
        "dividends": [
            {
                "date": "2026-01-16",
                "after_close": True,
                "published_et": "2026-01-16 17:10 ET",
                "title": "季度派息登记公告 $0.01/股 (跨休市顺延)",
                "summary": "周五盘后发布，跨越周末与 01-19 马丁路德金日休市，自动顺延锚定至周二 01-20。",
            },
            {
                "date": "2026-06-11",
                "after_close": False,
                "published_et": "2026-06-11 08:30 ET",
                "title": "季度现金除权除息 $0.01/股",
                "summary": "常规季度现金派息日，前复权序列已平滑处理。",
            },
        ],
        "news": [
            {
                "bar_time": "2026-08-27",
                "move_start_et": "2026-08-27 09:30 ET",
                "announcement_et": "2026-08-26 16:20 ET",
                "announcement_title": "NVIDIA Form 8-K：FY27Q2 财报正式新闻稿",
                "source": "SEC EDGAR 8-K",
            },
            {
                "bar_time": "2026-11-05",
                "move_start_et": "2026-11-05 09:30 ET",
                "announcement_et": "2026-11-05 14:45 ET",
                "announcement_title": "某机构午后简报称机柜散热组件排产节奏微调",
                "source": "盘中卖方快讯",
            },
        ],
        "future_catalysts": [
            {
                "date": "2026-12-02",
                "category": "C",
                "confidence": "CONFIRMED",
                "curation_track": "subagent_curator",
                "title": "召开 GTC AI 架构主题演讲",
                "summary": "CEO 主题演讲披露机柜互联与推理架构路线图（◆ 已官宣定档）。",
                "source_url": "https://investor.nvidia.com/events",
                "evidence_quote": "NVIDIA IR Events Calendar: Keynote Dec 2, 2026",
            },
            {
                "date": "2026-12-10",
                "category": "E",
                "confidence": "CONFIRMED",
                "curation_track": "deterministic_calendar",
                "title": "年度报告 / 业绩交流窗口",
                "summary": "固定财报与年报交流日程，留意云厂商资本开支指引。",
                "source_url": "https://www.sec.gov/edgar",
                "evidence_quote": "Scheduled Financial Calendar Window",
            },
            {
                "date": "2026-12-18",
                "category": "I",
                "confidence": "CONFIRMED",
                "curation_track": "deterministic_calendar",
                "title": "标普500/纳指100 季度权重再平衡生效",
                "summary": "周五盘尾 MOC 集合竞价百亿级被动指数基金强制权重调仓。",
                "source_url": "https://www.spglobal.com/spdji",
                "evidence_quote": "S&P DJI Quarterly Rebalance Effective After Market Close",
            },
            {
                "date": "2026-12-23",
                "category": "H",
                "confidence": "EXPECTED",
                "curation_track": "subagent_curator",
                "title": "参议院 AI 算力合规听证会 (预期窗口)",
                "summary": "行业代表拟出席国会听证，最终议程时刻待锁定（◇ 预期窗口）。",
                "source_url": "https://www.senate.gov/committees",
                "evidence_quote": "Tentative December Oversight Hearing Window",
            },
        ],
    },
    "US:AAPL": {
        "earnings": [
            {
                "date": "2026-04-29",
                "after_close": True,
                "published_et": "2026-04-29 16:30 ET",
                "title": "AAPL FY26Q2 财报披露 (盘后)",
                "summary": "服务业务收入稳健增长，盘后发布顺延锚定至 04-30。复权口径：前复权。",
            },
            {
                "date": "2026-07-30",
                "after_close": True,
                "published_et": "2026-07-30 16:30 ET",
                "title": "AAPL FY26Q3 财报及指引 (盘后)",
                "summary": "硬件换机节奏引发市场分歧，盘后发布顺延锚定至 07-31。复权口径：前复权。",
            },
        ],
        "splits": [
            {
                "date": "2026-06-08",
                "after_close": False,
                "published_et": "2026-06-08 08:00 ET",
                "title": "前复权价格轴连续性核验",
                "summary": "历史拆股前复权口径一致，无除权断层伪跳空。",
            }
        ],
        "dividends": [
            {
                "date": "2026-05-11",
                "after_close": False,
                "published_et": "2026-05-11 08:00 ET",
                "title": "季度现金除息 $0.26/股",
                "summary": "常规季度现金分红除息日。",
            }
        ],
        "news": [
            {
                "bar_time": "2026-11-03",
                "move_start_et": "2026-11-03 09:30 ET",
                "announcement_et": "2026-11-03 15:10 ET",
                "announcement_title": "尾盘渠道传闻称部分区域机型交付等待期缩短",
                "source": "渠道跟踪简讯",
            }
        ],
        "future_catalysts": [
            {
                "date": "2026-12-04",
                "category": "C",
                "confidence": "CONFIRMED",
                "curation_track": "subagent_curator",
                "title": "Apple AI 冬季系统特性推送",
                "summary": "端侧智能多语种特性正式推送节点（◆ 已官宣定档）。",
                "source_url": "https://www.apple.com/newsroom",
                "evidence_quote": "Official December Software Release Window",
            },
            {
                "date": "2026-12-16",
                "category": "M",
                "confidence": "CONFIRMED",
                "curation_track": "deterministic_calendar",
                "title": "美联储 FOMC 利率决议与点阵图",
                "summary": "美东 14:00 公布利率决议及经济预测摘要，影响科技股折现率。",
                "source_url": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
                "evidence_quote": "FOMC Scheduled Meeting Dec 15-16",
            },
            {
                "date": "2026-12-18",
                "category": "I",
                "confidence": "CONFIRMED",
                "curation_track": "deterministic_calendar",
                "title": "标普500 季度权重再平衡调仓",
                "summary": "周五收盘集合竞价被动指数基金调仓生效日。",
                "source_url": "https://www.spglobal.com/spdji",
                "evidence_quote": "Quarterly Index Rebalance Effective Date",
            },
        ],
    },
}

SESSION_LABELS_ZH = {
    "night": "🟢 23/5 夜盘交易中 (21:00–04:00 ET)",
    "pre_market": "🟢 盘前交易中 (04:00–09:30 ET)",
    "regular": "🟢 常规核心盘交易中 (09:30–16:00 ET)",
    "after_hours": "🟢 盘后交易中 (16:00–20:00 ET)",
    "clearing_pause": "⏸️ 清算停盘 / 休市窗 (非交易时段)",
}


def get_live_session_status(ts: float | None = None) -> dict[str, Any]:
    """实时返回美东当前开休市状态与精确到秒的美东时间标签."""
    now_ts = time.time() if ts is None else ts
    session_code = classify_us_session(now_ts)
    dt_et = datetime.fromtimestamp(now_ts, tz=NY_TZ)
    is_trading = session_code != "clearing_pause"
    et_hms = dt_et.strftime("%H时%M分%S秒")
    session_zh = {
        "night": "夜盘交易中",
        "pre_market": "盘前交易中",
        "regular": "盘中交易中",
        "after_hours": "盘后交易中",
    }.get(session_code, "交易中")
    label_zh = f"{session_zh} 🟢 美东时间 {et_hms}" if is_trading else f"休市中 ⚪ 美东时间 {et_hms}"
    return {
        "session": session_code,
        "is_trading": is_trading,
        "label_zh": label_zh,
        "detail_zh": SESSION_LABELS_ZH.get(session_code, session_code),
        "et_clock": dt_et.strftime("%Y-%m-%d %H:%M:%S ET"),
    }


def get_corporate_events(symbol: str) -> dict[str, list[dict[str, Any]]]:
    """获取指定美股标的的财报(E)、拆股(S)、分红(D)、新闻时间戳及未来前瞻催化台账."""
    norm_sym, _ = normalize_symbol(symbol)
    raw = SAMPLE_CORPORATE_EVENTS.get(norm_sym)
    if not raw:
        macro_future = [
            dict(item)
            for item in SAMPLE_CORPORATE_EVENTS["US:AAPL"]["future_catalysts"]
            if item.get("category") in ("M", "I")
        ]
        return {"earnings": [], "splits": [], "dividends": [], "news": [], "future_catalysts": macro_future}
    return {
        "earnings": [dict(item) for item in raw.get("earnings", [])],
        "splits": [dict(item) for item in raw.get("splits", [])],
        "dividends": [dict(item) for item in raw.get("dividends", [])],
        "news": [dict(item) for item in raw.get("news", [])],
        "future_catalysts": [dict(item) for item in raw.get("future_catalysts", [])],
    }
