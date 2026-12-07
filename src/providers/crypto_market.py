"""OKX 公共现货与美股代币实时行情 / 已收盘日线拆分 / 5 分钟分时序列读取器."""
from __future__ import annotations

from datetime import datetime, timezone
import re
import threading
import time
from typing import Any

from providers.http_pool import get_http_client

PAIRS: dict[str, tuple[str, str]] = {
    "BTC-USDT": ("比特币", "Bitcoin"),
    "ETH-USDT": ("以太坊", "Ethereum"),
    "SOL-USDT": ("Solana", "Solana"),
    "BNB-USDT": ("币安币", "BNB"),
    "DOGE-USDT": ("狗狗币", "Dogecoin"),
    "XRP-USDT": ("瑞波币", "XRP"),
    "XAAPL-USDT": ("苹果股票代币", "Apple tokenized stock"),
    "XNVDA-USDT": ("英伟达股票代币", "NVIDIA tokenized stock"),
    "XTSLA-USDT": ("特斯拉股票代币", "Tesla tokenized stock"),
}

CRYPTO_PAIR_RE = re.compile(r"^[A-Z0-9]{2,12}-USDT$")
_OKX_CACHE_LOCK = threading.Lock()
_OKX_INTRADAY_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def is_supported_okx_pair(pair: str) -> bool:
    clean = (pair or "").upper().removeprefix("OKX:").strip()
    return clean in PAIRS or bool(CRYPTO_PAIR_RE.fullmatch(clean))


def _okx_get(path_and_query: str, timeout: float = 8.0) -> dict[str, Any]:
    url = f"https://www.okx.com{path_and_query}"
    resp = get_http_client().get(url, timeout=timeout)
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("code") != "0":
        raise ValueError(f"OKX 接口不可用: {payload.get('msg') or payload.get('code')}")
    return payload


def parse_okx_daily_payload(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """解析 OKX 1Dutc candles 返回：严格拆分 (已收盘日线 closed_bars, 未收盘当日柱 current_unconfirmed)."""
    closed_bars: list[dict[str, Any]] = []
    unconfirmed: dict[str, Any] | None = None
    for row in reversed(payload.get("data") or []):
        day = datetime.fromtimestamp(int(row[0]) / 1000, timezone.utc).date().isoformat()
        bar = {
            "time": day,
            "open": float(row[1]),
            "high": float(row[2]),
            "low": float(row[3]),
            "close": float(row[4]),
            "volume": int(float(row[7])),
        }
        if str(row[8]) == "1":
            closed_bars.append(bar)
        else:
            unconfirmed = bar
    return closed_bars, unconfirmed


def fetch_okx_daily(pair: str, timeout: float = 10.0) -> list[dict[str, Any]]:
    """拉取 OKX 已正式收盘的 UTC 日线序列（绝不把未收盘柱当已确认日线）."""
    clean_pair = (pair or "").upper().removeprefix("OKX:").strip()
    if not is_supported_okx_pair(clean_pair):
        raise ValueError(f"Unsupported spot pair: {pair}")
    payload = _okx_get(f"/api/v5/market/candles?instId={clean_pair}&bar=1Dutc&limit=300", timeout=timeout)
    closed_bars, _ = parse_okx_daily_payload(payload)
    if not closed_bars:
        raise ValueError("No completed OKX candles")
    return closed_bars


def fetch_okx_intraday_series(pair: str, closed_bars: list[dict[str, Any]] | None = None, timeout: float = 6.0) -> dict[str, Any]:
    """为 OKX 加密/美股代币提供当日 UTC 5 分钟分时曲线与实时报价（带 15s 缓存）."""
    clean_pair = (pair or "").upper().removeprefix("OKX:").strip()
    now_mono = time.monotonic()
    with _OKX_CACHE_LOCK:
        hit = _OKX_INTRADAY_CACHE.get(clean_pair)
        if hit and (now_mono - hit[0]) < 15.0:
            return dict(hit[1])

    live = fetch_okx_live_session(clean_pair, closed_bars=closed_bars, timeout=timeout, bar="5m", limit=288)
    with _OKX_CACHE_LOCK:
        _OKX_INTRADAY_CACHE[clean_pair] = (now_mono, dict(live))
    return live


def fetch_okx_live_session(
    pair: str,
    closed_bars: list[dict[str, Any]] | None = None,
    timeout: float = 6.0,
    bar: str = "15m",
    limit: int = 100,
) -> dict[str, Any]:
    """拉取 OKX 实时最新价与当日未收盘 UTC 分时点序列."""
    clean_pair = (pair or "").upper().removeprefix("OKX:").strip()
    if not is_supported_okx_pair(clean_pair):
        raise ValueError(f"Unsupported spot pair: {pair}")

    prev_close = float(closed_bars[-1]["close"]) if closed_bars else 0.0
    now_utc = datetime.now(timezone.utc)
    day_start_ts = int(datetime(now_utc.year, now_utc.month, now_utc.day, tzinfo=timezone.utc).timestamp() * 1000)

    ticker_payload = _okx_get(f"/api/v5/market/ticker?instId={clean_pair}", timeout=timeout)
    ticker_row = (ticker_payload.get("data") or [{}])[0]
    last_price = float(ticker_row.get("last") or prev_close or 0.0)

    intraday_payload = _okx_get(f"/api/v5/market/candles?instId={clean_pair}&bar={bar}&limit={limit}", timeout=timeout)
    intraday_points: list[dict[str, Any]] = []
    for row in reversed(intraday_payload.get("data") or []):
        ts_ms = int(row[0])
        if ts_ms >= day_start_ts:
            dt = datetime.fromtimestamp(ts_ms / 1000, timezone.utc)
            intraday_points.append(
                {
                    "ts": int(ts_ms / 1000),
                    "time_label": dt.strftime("%H:%M UTC"),
                    "price": float(row[4]),
                }
            )

    if last_price > 0:
        if intraday_points:
            intraday_points[-1]["price"] = last_price
            intraday_points[-1]["time_label"] = now_utc.strftime("%H:%M:%S UTC")
        else:
            intraday_points.append(
                {
                    "ts": int(now_utc.timestamp()),
                    "time_label": now_utc.strftime("%H:%M:%S UTC"),
                    "price": last_price,
                }
            )

    base_ref = prev_close if prev_close > 0 else (intraday_points[0]["price"] if intraday_points else last_price)
    change_pct = round((last_price - base_ref) / base_ref * 100, 2) if base_ref > 0 else 0.0

    return {
        "session": "crypto_24x7",
        "is_trading": True,
        "label_zh": "7×24 实时交易中",
        "detail_zh": "OKX 现货实时流 · UTC 日线 · 成交额 USDT",
        "et_clock": now_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "last_price": round(last_price, 4 if last_price < 10 else 2),
        "prev_close": round(base_ref, 4 if base_ref < 10 else 2),
        "change_pct": change_pct,
        "anchor_time": closed_bars[-1]["time"] if closed_bars else now_utc.date().isoformat(),
        "anchor_close": round(base_ref, 4 if base_ref < 10 else 2),
        "intraday_points": intraday_points,
        "source": "okx_public_live",
        "updated_at": now_utc.strftime("%H:%M:%S UTC"),
    }
