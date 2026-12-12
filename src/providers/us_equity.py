"""Stage 01 · 第 1 站：美股日线行情取数器与 23/5 交易时段归属器.

全链路位置说明：
    [外部数据源 / 本地 CSV] ──▶ fetch_daily_bars() ──▶ 交给第 2 站 bars_store.py 存入 SQLite

美股 23/5 交易制度对齐说明（自美东 2026-12-06 周日晚 21:00 / 北京 12-07 周一 10:00 正式生效）：
    • 全周运行：美东周日 21:00 ET 至周五 20:00 ET（自动按 America/New_York 切换冬/夏令时）。
    • 每日五段切分：
        1) night          : 21:00–24:00 ET 及 00:00–04:00 ET（夜盘 Night Session）
        2) pre_market     : 04:00–09:30 ET（盘前）
        3) regular        : 09:30–16:00 ET（常规盘，含官方开/收盘集合竞价，日线默认权威口径）
        4) after_hours    : 16:00–20:00 ET（盘后）
        5) clearing_pause : 周一至周四 20:00–21:00 ET（1 小时强制清算、除权与交易日切换停盘窗）与周末闭市
    • 交易日归属铁律（SEC / DTCC 规则）：
        21:00–23:59:59 ET 成交归属【下一交易日】（例如周日晚 21:30 ET 归属周一交易日，绝不生成周日 K 线）；
        00:00–19:59:59 ET 成交归属【当日交易日】。
"""

from __future__ import annotations

from datetime import datetime, timedelta
import re
import json
from pathlib import Path
import threading
import time
from typing import Any
import urllib.request
from zoneinfo import ZoneInfo

from engine.resampler import load_daily_csv
from providers.crypto_market import PAIRS as OKX_PAIRS, is_supported_okx_pair
from providers.quote_hub import get_hub
from storage.bars_store import US_MARKET_HOLIDAYS

BarDict = dict[str, Any]
DEFAULT_SAMPLE_DIR = Path(__file__).resolve().parents[2] / "data" / "sample"
NY_TZ = ZoneInfo("America/New_York")

# 高频美股中英文简称、全称与品牌色词典（支持 NVDA / nvda / 英伟达 / Nvidia / GTLB 等任意输入方式毫秒级归一化）
US_EQUITY_CATALOG: list[dict[str, Any]] = [
    {"ticker": "NVDA", "name_zh": "英伟达", "name_en": "NVIDIA Corp.", "color": "#76b900", "aliases": ("nvidia", "英伟达", "老黄")},
    {"ticker": "AAPL", "name_zh": "苹果", "name_en": "Apple Inc.", "color": "#94a3b8", "aliases": ("apple", "苹果")},
    {"ticker": "GTLB", "name_zh": "GitLab", "name_en": "GitLab Inc.", "color": "#fc6d26", "aliases": ("gitlab", "极狐")},
    {"ticker": "TSLA", "name_zh": "特斯拉", "name_en": "Tesla Inc.", "color": "#e31937", "aliases": ("tesla", "特斯拉")},
    {"ticker": "MSFT", "name_zh": "微软", "name_en": "Microsoft Corp.", "color": "#00a4ef", "aliases": ("microsoft", "微软")},
    {"ticker": "GOOGL", "name_zh": "谷歌", "name_en": "Alphabet Inc.", "color": "#4285f4", "aliases": ("google", "alphabet", "谷歌", "goog")},
    {"ticker": "AMZN", "name_zh": "亚马逊", "name_en": "Amazon.com Inc.", "color": "#ff9900", "aliases": ("amazon", "亚马逊")},
    {"ticker": "META", "name_zh": "Meta", "name_en": "Meta Platforms", "color": "#0668e1", "aliases": ("meta", "facebook", "脸书")},
    {"ticker": "AMD", "name_zh": "超威半导体", "name_en": "Advanced Micro Devices", "color": "#ed1c24", "aliases": ("amd", "超威", "苏妈")},
    {"ticker": "AVGO", "name_zh": "博通", "name_en": "Broadcom Inc.", "color": "#cc092f", "aliases": ("broadcom", "博通")},
    {"ticker": "TSM", "name_zh": "台积电", "name_en": "Taiwan Semiconductor", "color": "#ef4444", "aliases": ("tsmc", "台积电")},
    {"ticker": "NFLX", "name_zh": "奈飞", "name_en": "Netflix Inc.", "color": "#e50914", "aliases": ("netflix", "奈飞", "网飞")},
    {"ticker": "PLTR", "name_zh": "Palantir", "name_en": "Palantir Technologies", "color": "#38bdf8", "aliases": ("palantir",)},
    {"ticker": "COIN", "name_zh": "Coinbase", "name_en": "Coinbase Global", "color": "#0052ff", "aliases": ("coinbase",)},
    {"ticker": "ORCL", "name_zh": "甲骨文", "name_en": "Oracle Corp.", "color": "#f80000", "aliases": ("oracle", "甲骨文")},
    {"ticker": "CRM", "name_zh": "赛富时", "name_en": "Salesforce Inc.", "color": "#00a1e0", "aliases": ("salesforce", "赛富时")},
    {"ticker": "SNOW", "name_zh": "Snowflake", "name_en": "Snowflake Inc.", "color": "#29b5e8", "aliases": ("snowflake",)},
    {"ticker": "NOW", "name_zh": "ServiceNow", "name_en": "ServiceNow Inc.", "color": "#293e40", "aliases": ("servicenow",)},
    {"ticker": "CVLT", "name_zh": "康沃系统", "name_en": "Commvault Systems", "color": "#ff4f64", "aliases": ("commvault", "康沃", "康沃系统")},
    {"ticker": "RBRK", "name_zh": "Rubrik", "name_en": "Rubrik Inc.", "color": "#00b4a0", "aliases": ("rubrik",)},
    {"ticker": "ESTC", "name_zh": "Elastic", "name_en": "Elastic N.V.", "color": "#fec514", "aliases": ("elastic", "elasticsearch")},
    {"ticker": "MDB", "name_zh": "MongoDB", "name_en": "MongoDB Inc.", "color": "#00ed64", "aliases": ("mongodb", "mongo")},
    {"ticker": "DDOG", "name_zh": "Datadog", "name_en": "Datadog Inc.", "color": "#632ca6", "aliases": ("datadog",)},
    {"ticker": "MU", "name_zh": "美光科技", "name_en": "Micron Technology", "color": "#0072ce", "aliases": ("micron", "美光")},
    {"ticker": "ARM", "name_zh": "Arm", "name_en": "Arm Holdings", "color": "#0091bd", "aliases": ("arm",)},
    {"ticker": "BABA", "name_zh": "阿里巴巴", "name_en": "Alibaba Group", "color": "#ff6a00", "aliases": ("alibaba", "阿里巴巴", "阿里")},
    {"ticker": "PDD", "name_zh": "拼多多", "name_en": "PDD Holdings", "color": "#e02e24", "aliases": ("pinduoduo", "temu", "拼多多")},
    {"ticker": "SPY", "name_zh": "标普500ETF", "name_en": "SPDR S&P 500 ETF", "color": "#10b981", "aliases": ("sp500", "标普500", "标普"), "is_etf": True},
    {"ticker": "QQQ", "name_zh": "纳指100ETF", "name_en": "Invesco QQQ Trust", "color": "#8b5cf6", "aliases": ("nasdaq100", "纳斯达克", "纳指"), "is_etf": True},
]

CRYPTO_CATALOG: list[dict[str, Any]] = [
    {"ticker": "BTC-USDT", "name_zh": "比特币", "name_en": "Bitcoin Spot", "color": "#f7931a", "aliases": ("btc", "bitcoin", "比特币", "大饼")},
    {"ticker": "ETH-USDT", "name_zh": "以太坊", "name_en": "Ethereum Spot", "color": "#627eea", "aliases": ("eth", "ethereum", "以太坊")},
    {"ticker": "SOL-USDT", "name_zh": "Solana", "name_en": "Solana Spot", "color": "#14f195", "aliases": ("sol", "solana", "索拉纳")},
    {"ticker": "XNVDA-USDT", "name_zh": "英伟达代币", "name_en": "NVIDIA Tokenized Stock", "color": "#76b900", "aliases": ("xnvda",)},
    {"ticker": "XAAPL-USDT", "name_zh": "苹果代币", "name_en": "Apple Tokenized Stock", "color": "#94a3b8", "aliases": ("xaapl",)},
    {"ticker": "XTSLA-USDT", "name_zh": "特斯拉代币", "name_en": "Tesla Tokenized Stock", "color": "#e31937", "aliases": ("xtsla",)},
]

_ALIAS_TO_META: dict[str, dict[str, Any]] = {}
for _item in US_EQUITY_CATALOG:
    _t = _item["ticker"].lower()
    _ALIAS_TO_META[_t] = _item
    _ALIAS_TO_META[f"us:{_t}"] = _item
    _ALIAS_TO_META[_item["name_zh"].lower()] = _item
    _ALIAS_TO_META[_item["name_en"].lower()] = _item
    for _al in _item["aliases"]:
        _ALIAS_TO_META[_al.lower()] = _item

def _load_extended_names() -> dict[str, str]:
    """加载全核心池中文名映射（518 只 S&P500+Nasdaq100）.

    为什么单独放 JSON 而不是写进 CATALOG：CATALOG 是 29 只高频标的，带品牌色和别名；
    扩展清单只解决「搜中文名或代码能找到标的」这一件事，不污染高频词典。
    文件在 data/sample/ 下，随镜像发布（.dockerignore allow-list 放行）。
    """
    path = Path(__file__).resolve().parents[2] / "data" / "sample" / "us_names_zh.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {str(k).upper(): str(v.get("name_zh") or "") for k, v in raw.items() if v.get("name_zh")}
    except (OSError, ValueError, TypeError):
        return {}


_EXTENDED_NAMES: dict[str, str] = _load_extended_names()
for _tk, _zh in _EXTENDED_NAMES.items():
    if _tk not in _ALIAS_TO_META:
        _ALIAS_TO_META[_tk.lower()] = {
            "ticker": _tk,
            "name_zh": _zh,
            "name_en": _tk,
            "color": "#64748b",
            "aliases": (),
        }
    _ALIAS_TO_META.setdefault(_zh.lower(), _ALIAS_TO_META[_tk.lower()])

_CRYPTO_ALIAS_TO_META: dict[str, dict[str, Any]] = {}
for _item in CRYPTO_CATALOG:
    _t = _item["ticker"].lower()
    _CRYPTO_ALIAS_TO_META[_t] = _item
    _CRYPTO_ALIAS_TO_META[f"okx:{_t}"] = _item
    _CRYPTO_ALIAS_TO_META[_item["name_zh"].lower()] = _item
    _CRYPTO_ALIAS_TO_META[_item["name_en"].lower()] = _item
    for _al in _item["aliases"]:
        _CRYPTO_ALIAS_TO_META[_al.lower()] = _item


def normalize_symbol(symbol: str) -> tuple[str, str]:
    """统一标的标识：支持美股简称 ('NVDA'/'英伟达') 及 OKX 现货/股票代币 ('BTC-USDT'/'比特币')."""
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
    # 前缀模糊匹配英文公司名（如输入 'Nvidia Corp'）
    for item in US_EQUITY_CATALOG:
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
    is_okx = norm_sym.startswith("OKX:")
    if is_okx:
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
    is_etf = bool(hit.get("is_etf")) or ticker in {"SPY", "QQQ", "IWM", "DIA", "XLK", "SOXX"}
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
        name_zh = (hit["name_zh"] if hit else (pair_meta[0] if pair_meta else ticker))
        name_en = (hit["name_en"] if hit else (pair_meta[1] if pair_meta else f"{ticker} Spot"))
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


def _load_full_universe() -> dict[str, str]:
    """加载全市场代码→公司名（SEC 10,338 只），只在首次搜索时读一次."""
    path = Path(__file__).resolve().parents[2] / "data" / "sample" / "us_universe.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {str(k).upper(): str((v or {}).get("name_en") or "") for k, v in (raw.get("tickers") or {}).items()}
    except (OSError, ValueError, TypeError):
        return {}


_FULL_UNIVERSE: dict[str, str] = _load_full_universe()


def search_symbols(query: str = "", limit: int = 8) -> list[dict[str, Any]]:
    """按代码、中文名、英文名跨市场搜索候选美股、ETF 与加密现货列表.

    覆盖顺序：高频词典 → 核心池（含中文名） → 全市场代码/英文名 → 加密 → 兜底原始代码。
    """
    q = (query or "").strip()
    if not q:
        defaults = [get_symbol_meta(item["ticker"]) for item in US_EQUITY_CATALOG[: max(1, limit - 2)]]
        defaults.extend(get_symbol_meta(item["ticker"]) for item in CRYPTO_CATALOG[:2])
        return defaults[:limit]
    q_low = q.lower()
    matches: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _push(ticker: str) -> bool:
        """去重后追加；key 用最终 ticker，避免 NVDA 同时从词典和扩展池出现两次."""
        meta = get_symbol_meta(ticker)
        key = str(meta.get("ticker") or ticker).upper()
        if key in seen:
            return False
        seen.add(key)
        matches.append(meta)
        return True

    # 1) 高频词典与加密：优先命中，保证「英伟达」「BTC」这类输入排在最前
    for item in [*US_EQUITY_CATALOG, *CRYPTO_CATALOG]:
        haystack = [item["ticker"].lower(), item["name_zh"].lower(), item["name_en"].lower(), *item["aliases"]]
        if any(q_low in h for h in haystack):
            _push(item["ticker"])
            if len(matches) >= limit:
                return matches[:limit]

    # 2) 扩展核心池中文名（518 只）—— 代码与中文都能命中
    for tk, zh in _EXTENDED_NAMES.items():
        if tk.upper() in seen:
            continue
        if q_low in tk.lower() or q_low in zh.lower() or zh.lower() in q_low:
            _push(tk)
            if len(matches) >= limit:
                return matches[:limit]

    # 3) 全市场代码 / 英文名（10,338 只）—— 长尾只用代码搜
    for tk, name_en in _FULL_UNIVERSE.items():
        if tk in seen:
            continue
        if q_low in tk.lower() or q_low in name_en.lower():
            _push(tk)
            if len(matches) >= limit:
                return matches[:limit]

    # 4) 兜底：只接受纯 ASCII 代码形态，别把「苹果公司」这种中文问句当代码塞进候选
    clean_upper = q.upper().replace("US:", "").replace("OKX:", "").strip()
    if is_supported_okx_pair(clean_upper) and clean_upper not in seen:
        _push(f"OKX:{clean_upper}")
    elif re.fullmatch(r"[A-Z]{1,6}", clean_upper) and clean_upper not in seen:
        _push(clean_upper)
    return matches[:limit]


def classify_us_session(
    ts: int | float,
    holidays: set[str] | None = None,
) -> str:
    """按 Nasdaq / NYSE Arca 23/5 美东挂钟与节假日日历，切分秒级时间戳所属子时段."""
    known_holidays = US_MARKET_HOLIDAYS if holidays is None else holidays
    dt_et = datetime.fromtimestamp(ts, tz=NY_TZ)
    minutes = dt_et.hour * 60 + dt_et.minute

    # 每日 20:00–21:00 ET 为全市场强制清算、除权与系统维护停盘窗
    if 20 * 60 <= minutes < 21 * 60:
        return "clearing_pause"

    # 21:00 ET 开启的夜盘在制度上隶属下一日历日；若该目标日为周末或全天法定假日，则对应时段闭市
    nominal_date = dt_et.date() + timedelta(days=1) if dt_et.hour >= 21 else dt_et.date()
    if nominal_date.weekday() >= 5 or nominal_date.strftime("%Y-%m-%d") in known_holidays:
        return "clearing_pause"

    if minutes >= 21 * 60 or minutes < 4 * 60:
        return "night"
    if minutes < 9 * 60 + 30:
        return "pre_market"
    if minutes < 16 * 60:
        return "regular"
    return "after_hours"


def resolve_us_trade_date(
    ts: int | float,
    holidays: set[str] | None = None,
) -> str:
    """将 UTC 秒级时间戳转换为美股法定交易日 (Trade Date, 'YYYY-MM-DD').

    严格遵循 Nasdaq / NYSE Arca 23/5 与 DTCC 清算归属规则：
    - 美东 21:00–23:59:59 的夜盘成交（如周日晚 21:30 或周一晚 21:30）归属下一日历交易日；
    - 美东 20:00–21:00 清算窗内或周末/法定假日的盘外事件时间戳，自动顺延至最近开市交易日。
    """
    known_holidays = US_MARKET_HOLIDAYS if holidays is None else holidays
    dt_et = datetime.fromtimestamp(ts, tz=NY_TZ)
    candidate = dt_et.date()

    # 20:00 ET 当日日间盘已彻底封账，20:00–24:00（含 21:00 开启的新一轮夜盘）归入下一日历日
    if dt_et.hour >= 20:
        candidate += timedelta(days=1)

    # 若落入周六、周日或美股全天法定休市日，顺延至下一个有效开市交易日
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
    """获取指定美股的已收盘日线序列；联网环境下默认拉取最新真实日线，断网或指定 prefer_offline 时使用本地样例."""
    _, ticker = normalize_symbol(symbol)
    base_dir = sample_dir or DEFAULT_SAMPLE_DIR
    csv_file = base_dir / f"{ticker.lower()}_daily.csv"

    if prefer_offline and csv_file.exists():
        return load_daily_csv(csv_file)

    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1d&range=1y"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (VisualizeStock/2.0)"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        bars = parse_yahoo_chart_payload(payload)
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
_EXT_QUOTE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
# 在途报价缓存：TTL 内直接返回；超过 TTL 但未过 STALE 窗口则先返回旧值、后台刷新。
# 为什么需要 STALE 窗口：Cloud Run 默认对空闲实例节流 CPU，后台枢纽线程可能拿不到
# CPU，此时同步打上游会让每个 /api/bars 白等 2 秒；宁可给几秒前的真实价，也不阻塞。
_EXT_QUOTE_TTL_SECONDS = 8.0
_EXT_QUOTE_STALE_SECONDS = 180.0
# 5 分钟分时序列走 30 秒长缓存：它本来就不是秒级数据，高频重拉只会被上游限流。
_INTRADAY_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_INTRADAY_TTL_SECONDS = 30.0


def _to_price(raw: Any) -> float | None:
    """把上游的 '137.06' / '+1.26%' / 空值 统一清洗为 float，失败返回 None."""
    try:
        return float(str(raw).replace(",", "").replace("%", "").replace("+", "").strip())
    except (TypeError, ValueError):
        return None


def fetch_us_extended_quote(ticker: str, timeout: float = 5.0) -> dict[str, Any]:
    """拉取含盘前 / 盘后 / 夜盘（21:00–04:00 ET）的在途成交价.

    为什么必须另取一路源：Yahoo v8 chart 的 `includePrePost` 只覆盖 04:00–20:00 ET，
    21:00–04:00 ET 的夜盘整段没有数据，且 meta 里根本没有 postMarketPrice / preMarketPrice
    字段（仅有 regularMarketPrice 与 fulldayPrice），沿用会让夜盘「交易中」却报前收盘。
    """
    clean_tk = ticker.upper().removeprefix("US:").strip()
    now = time.monotonic()
    cached = _EXT_QUOTE_CACHE.get(clean_tk)
    if cached:
        age = now - cached[0]
        if age < _EXT_QUOTE_TTL_SECONDS:
            return dict(cached[1])
        if age < _EXT_QUOTE_STALE_SECONDS:
            threading.Thread(target=_refresh_ext_quote_bg, args=(clean_tk,), daemon=True).start()
            return dict(cached[1])

    req = urllib.request.Request(
        CNBC_EXT_QUOTE_URL.format(symbols=clean_tk),
        headers={"User-Agent": "Mozilla/5.0 (VisualizeStock/2.0)"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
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
    # 扩展时段报价存在时优先用它，否则用常规盘报价；具体时段由调用方决定。
    if result.get("extended_type") and result.get("extended_last"):
        result["last_price"] = result["extended_last"]
        result["source"] = "cnbc_extended"
    elif result.get("regular_last"):
        result["last_price"] = result["regular_last"]
        result["source"] = "cnbc_regular"
    if len(_EXT_QUOTE_CACHE) > 512:
        _EXT_QUOTE_CACHE.clear()
    _EXT_QUOTE_CACHE[clean_tk] = (time.monotonic(), dict(result))
    return result


_YAHOO_FULLDAY_CACHE: dict[str, tuple[float, float]] = {}
_YAHOO_FULLDAY_TTL = 3.0
_YAHOO_FULLDAY_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1d&range=1d"


def fetch_yahoo_fullday(ticker: str, timeout: float = 4.0) -> float | None:
    """取 Yahoo 的 meta.fulldayPrice —— 即网页上标为 Overnight 的那个数.

    为什么主用它：Yahoo 这个字段是「含夜盘的当日最新成交价」，与移动端券商
    （USmart 等）显示的口径一致；而 regularMarketPrice 永远停在 16:00 收盘，
    postMarketPrice 停在 20:00 前后，都当不了夜盘现价。

    代价：这是一个按标的的单请求（约 1.3KB），没有批量接口，
    所以只给当前活跃标的用，全池广度仍由 CNBC 批量快照兜着。
    """
    clean_tk = ticker.upper().removeprefix("US:").strip()
    now = time.monotonic()
    hit = _YAHOO_FULLDAY_CACHE.get(clean_tk)
    if hit and (now - hit[0]) < _YAHOO_FULLDAY_TTL:
        return hit[1]
    try:
        req = urllib.request.Request(
            _YAHOO_FULLDAY_URL.format(ticker=clean_tk),
            headers={"User-Agent": "Mozilla/5.0 (VisualizeStock/2.0)"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        meta = ((payload.get("chart") or {}).get("result") or [{}])[0].get("meta") or {}
        price = _to_price(meta.get("fulldayPrice"))
        if price and price > 0:
            if len(_YAHOO_FULLDAY_CACHE) > 256:
                _YAHOO_FULLDAY_CACHE.clear()
            _YAHOO_FULLDAY_CACHE[clean_tk] = (time.monotonic(), float(price))
            return float(price)
    except Exception:
        pass
    return hit[1] if hit else None


def _refresh_ext_quote_bg(ticker: str) -> None:
    """后台刷新在途报价，失败静默（下次请求继续用旧值）."""
    try:
        fetch_us_extended_quote(ticker)
    except Exception:
        pass


def fetch_us_intraday_and_quote(ticker: str, timeout: float = 6.0) -> dict[str, Any]:
    """拉取 5 分钟分时点（30 秒缓存）+ 秒级在途现价（2 秒缓存），供呼吸折线使用.

    两层缓存刻意的非对称：分时序列是 5 分钟粒度，重拉无意义且会触发上游限流；
    在途现价才是「看得见跳动」的关键，必须走最短路径。
    """
    clean_tk = ticker.upper().removeprefix("US:").strip()
    snap = _INTRADAY_CACHE.get(clean_tk)
    if snap and (time.monotonic() - snap[0]) < _INTRADAY_TTL_SECONDS:
        cached = snap[1]
        intraday_points = [dict(p) for p in cached["points"]]
        regular_price = cached["regular_price"]
        fullday_price = cached.get("fullday_price")
        prev_close = cached["prev_close"]
    else:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{clean_tk}?interval=5m&range=1d&includePrePost=true"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (VisualizeStock/2.0)"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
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
        # Yahoo 把「含夜盘的当日最新价」放在 meta.fulldayPrice（网页上叫 Overnight），
        # regularMarketPrice 永远停在 16:00 收盘，不能拿来当现价用。
        fullday_price = meta.get("fulldayPrice")
        prev_close = float(
            meta.get("chartPreviousClose")
            or meta.get("previousClose")
            or (intraday_points[0]["price"] if intraday_points else 0.0)
        )
        if len(_INTRADAY_CACHE) > 256:
            _INTRADAY_CACHE.clear()
        _INTRADAY_CACHE[clean_tk] = (
            time.monotonic(),
            {
                "points": [dict(p) for p in intraday_points],
                "regular_price": regular_price,
                "fullday_price": fullday_price,
                "prev_close": prev_close,
            },
        )

    session_now = classify_us_session(time.time())
    # 先读常驻报价枢纽（后台每秒批量刷新，纯内存），未命中才回落到逐只请求。
    hub_quote = get_hub().peek(clean_tk)
    if hub_quote and hub_quote.get("last_price"):
        extended = {
            "last_price": hub_quote["last_price"],
            "extended_last": hub_quote.get("extended_last"),
            "regular_last": hub_quote.get("regular_last"),
            "extended_type": hub_quote.get("extended_type", ""),
            "extended_time": hub_quote.get("extended_time", ""),
            "source": "quote_hub",
        }
    else:
        try:
            extended = fetch_us_extended_quote(clean_tk)
        except Exception:
            extended = {}

    # 夜盘 / 盘前盘后：Yahoo fulldayPrice 与移动端券商口径一致，优先采用。
    yahoo_fullday = None
    if session_now != "regular":
        yahoo_fullday = fetch_yahoo_fullday(clean_tk)

    ext_last = extended.get("extended_last") if extended.get("extended_type") else None
    reg_last = extended.get("regular_last")
    if session_now == "regular":
        live_price = reg_last or extended.get("last_price") or regular_price
        source = "cnbc_regular" if reg_last else "yahoo_v8_live"
    else:
        # 扩展时段：CNBC 在途价优先；取不到时用 Yahoo 的 fulldayPrice（含夜盘），
        # 最后才退回常规收盘价，避免「夜盘交易中却显示 16:00 收盘」。
        live_price = yahoo_fullday or ext_last or fullday_price or reg_last or regular_price
        if yahoo_fullday:
            source = "yahoo_fullday"
        else:
            source = extended.get("source") or ("yahoo_fullday" if fullday_price else "yahoo_v8_live")

    last_val = round(float(live_price), 2) if live_price else 0.0
    # 上一轮追加的临时在途点先摘掉，保证序列不无限膨胀、也不残留过期报价。
    while intraday_points and intraday_points[-1].get("live"):
        intraday_points.pop()
    if last_val > 0 and intraday_points:
        if session_now == "regular":
            # 常规时段最后一根是进行中的 5 分钟 K，随最新价刷新属正常语义。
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
        "extended_type": extended.get("extended_type", ""),
        "extended_time": extended.get("extended_time", ""),
        # 200 根可覆盖 04:00–20:00 全天（约 192 根 5 分钟），分时视图需要完整一天
        "intraday_points": intraday_points[-200:],
        "source": source,
        "updated_at": datetime.now(NY_TZ).strftime("%H:%M:%S ET"),
    }


# =====================================================================
# Stage 02 新增：美股关键公司行动 (E / S / D) 与带时间戳新闻台账
# =====================================================================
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
    # 扩展时段成交价与常规收盘价不是同一个口径，标签必须写明在哪一段，避免把夜盘价误读成收盘价。
    session_zh = {
        "night": "夜盘交易中",
        "pre_market": "盘前交易中",
        "regular": "盘中交易中",
        "after_hours": "盘后交易中",
    }.get(session_code, "交易中")
    label_zh = f"{session_zh} 🟢 美东时间 {et_hms}" if is_trading else f"休市中 ⚪ 美东时间 {et_hms}"

    # 为什么还要单独给一个 is_trading_day：前端要判断"端点该不该呼吸"。
    # is_trading 只表示"此刻是否撮合"，清算窗(20:00–21:00 ET)也是 false，
    # 但那时候行情仍在传（盘后价还在更新），端点应该照常跳动；
    # 真正没有行情进来的是周末与全天法定假日（感恩节/马丁路德金日等）。
    nominal = dt_et.date() + timedelta(days=1) if dt_et.hour >= 21 else dt_et.date()
    is_trading_day = nominal.weekday() < 5 and nominal.strftime("%Y-%m-%d") not in US_MARKET_HOLIDAYS

    return {
        "session": session_code,
        "is_trading": is_trading,
        "is_trading_day": is_trading_day,
        "label_zh": label_zh,
        "detail_zh": SESSION_LABELS_ZH.get(session_code, session_code),
        "et_clock": dt_et.strftime("%Y-%m-%d %H:%M:%S ET"),
    }


def get_corporate_events(symbol: str) -> dict[str, list[dict[str, Any]]]:
    """获取指定美股标的的财报(E)、拆股(S)、分红(D)、新闻时间戳及未来前瞻催化台账."""
    norm_sym, _ = normalize_symbol(symbol)
    raw = SAMPLE_CORPORATE_EVENTS.get(norm_sym)
    if not raw:
        # 对词典外任意美股（如 GTLB / TSLA），默认挂载全市场共性美联储 FOMC 与四巫日宏观前瞻路标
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
