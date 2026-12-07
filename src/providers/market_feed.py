"""双层真行情协调网关：SingleFlight + TTL 缓存 + 已收盘蜡烛/盘中呼吸折线严格分离."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import threading
import time
from typing import Any
from urllib.request import Request, urlopen

from engine.resampler import resample_bars
from providers.crypto_market import fetch_okx_daily, fetch_okx_live_session
from providers.quote_hub import get_hub
from providers.us_equity import (
    NY_TZ,
    fetch_daily_bars,
    fetch_us_extended_quote,
    fetch_us_intraday_and_quote,
    fetch_yahoo_fullday,
    get_asset_profile,
    get_live_session_status,
    get_symbol_meta,
    normalize_symbol,
)
from storage.bars_store import load_stored_daily_bars, save_daily_bars

_CACHE_LOCK = threading.RLock()
_INFLIGHT_LOCKS: dict[str, threading.Lock] = {}
_BG_REFRESH_ACTIVE: set[str] = set()
_DAILY_CACHE: dict[str, tuple[float, list[dict[str, Any]], str, bool]] = {}
_LIVE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

DAILY_TTL_SECONDS = 300.0
# 兜底同步取价的并发闸门：Cloud Run 上实例空闲时 CPU 被节流，枢纽线程可能拿不到时间片，
# 此时若放任每个请求都同步打上游，会把 ASGI 线程池占满，导致连纯内存接口都要排队几十秒。
# 只允许少量请求走同步兜底，拿不到许可就直接返回骨架（价格稍后由枢纽推送校正）。
_HUB_FALLBACK_SLOTS = threading.Semaphore(3)
HUB_FALLBACK_TIMEOUT = 1.5

LIVE_TTL_SECONDS = 2.0
# 只要手里有缓存就先返回、后台再刷新：绝不让接口同步阻塞等待上游。
# 之前 6 秒窗口一旦过期（例如切走浏览器标签、轮询暂停），下一次请求会同步打上游，
# 实测 NVDA 要 1.0–1.66 秒，这就是「切标签页卡 1-2 秒」的真正来源。
LIVE_SWR_SECONDS = 150.0


def _get_inflight_lock(key: str) -> threading.Lock:
    with _CACHE_LOCK:
        lock = _INFLIGHT_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _INFLIGHT_LOCKS[key] = lock
        return lock


def should_use_live_feed(live_override: bool | None = None) -> bool:
    """在真实运行中默认启用真行情实时源；在 pytest 单测下默认保持确定性离线样本（除非显式 live=True）."""
    if live_override is not None:
        return bool(live_override)
    if os.getenv("LIVE_MARKET_IN_TESTS") == "1":
        return True
    if os.getenv("PYTEST_CURRENT_TEST"):
        return False
    return True


def _fetch_optional_iex_quote(ticker: str) -> dict[str, Any] | None:
    """若环境变量中配置了 Alpaca 或 Tiingo 免费实时 Key，优先查询官方 IEX 最新报价."""
    tiingo_key = (os.getenv("TIINGO_API_KEY") or "").strip()
    if tiingo_key:
        try:
            url = f"https://api.tiingo.com/iex/{ticker}?token={tiingo_key}"
            req = Request(url, headers={"User-Agent": "VisualizeStock/2.0", "Content-Type": "application/json"})
            with urlopen(req, timeout=4) as resp:
                rows = json.loads(resp.read().decode("utf-8"))
            if isinstance(rows, list) and rows:
                row = rows[0]
                last_p = float(row.get("tngoLast") or row.get("last") or 0.0)
                prev_c = float(row.get("prevClose") or 0.0)
                if last_p > 0:
                    return {
                        "last_price": round(last_p, 2),
                        "prev_close": round(prev_c, 2),
                        "source": "tiingo_iex_live",
                    }
        except Exception:
            pass

    alpaca_key = (os.getenv("ALPACA_API_KEY") or "").strip()
    alpaca_secret = (os.getenv("ALPACA_SECRET_KEY") or "").strip()
    if alpaca_key and alpaca_secret:
        try:
            url = f"https://data.alpaca.markets/v2/stocks/{ticker}/trades/latest?feed=iex"
            req = Request(
                url,
                headers={
                    "APCA-API-KEY-ID": alpaca_key,
                    "APCA-API-SECRET-KEY": alpaca_secret,
                    "User-Agent": "VisualizeStock/2.0",
                },
            )
            with urlopen(req, timeout=4) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            trade = data.get("trade") or {}
            last_p = float(trade.get("p") or 0.0)
            if last_p > 0:
                return {"last_price": round(last_p, 2), "prev_close": 0.0, "source": "alpaca_iex_live"}
        except Exception:
            pass
    return None


_BUCKET_SNAPSHOT_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_BUCKET_SNAPSHOT_TTL = 300.0
_BUCKET_MISS: set[str] = set()
_BUCKET_SNAPSHOT_MISS_AT: dict[str, float] = {}


def _read_market_bucket(norm_sym: str) -> list[dict[str, Any]] | None:
    """读取 GCS 行情快照（带 5 分钟内存缓存）.

    桶由 Cloud Scheduler 每天 06:00 刷新一次，每次请求都重新下载整份 JSON 纯属浪费，
    在 Cloud Run 上这部分能占到单次请求耗时的三分之一。
    """
    bucket_name = os.getenv("MARKET_BUCKET")
    if not bucket_name:
        return None
    now = time.monotonic()
    hit = _BUCKET_SNAPSHOT_CACHE.get(norm_sym)
    if hit and (now - hit[0]) < _BUCKET_SNAPSHOT_TTL:
        return list(hit[1])
    if norm_sym in _BUCKET_MISS and (now - _BUCKET_SNAPSHOT_MISS_AT.get(norm_sym, 0.0)) < _BUCKET_SNAPSHOT_TTL:
        return None

    from google.api_core.exceptions import NotFound
    from storage.market_cloud import read_snapshot

    try:
        bars = read_snapshot(bucket_name, norm_sym)
    except (ValueError, NotFound):
        _BUCKET_MISS.add(norm_sym)
        _BUCKET_SNAPSHOT_MISS_AT[norm_sym] = now
        return None
    if bars:
        if len(_BUCKET_SNAPSHOT_CACHE) > 256:
            _BUCKET_SNAPSHOT_CACHE.clear()
        _BUCKET_SNAPSHOT_CACHE[norm_sym] = (now, bars)
        _BUCKET_MISS.discard(norm_sym)
    return bars


def _split_closed_and_active_day(
    daily_bars: list[dict[str, Any]],
    norm_sym: str,
    live_enabled: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """确保美股正在交易的当日未正式 16:00 ET 收盘柱不被画成蜡烛图."""
    if not daily_bars or norm_sym.startswith("OKX:") or not live_enabled:
        return daily_bars, None

    now_et = datetime.now(NY_TZ)
    today_str = now_et.date().isoformat()
    status = get_live_session_status()
    last_bar = daily_bars[-1]
    # 当日美股仍处于盘中/未收盘（或最新柱日期就是今天且美东未过 16:00 ET）时，将最后一根视为盘中动态，不画成已收盘蜡烛
    if len(daily_bars) > 5 and last_bar["time"] == today_str and now_et.hour < 16 and status["session"] in ("night", "pre_market", "regular"):
        return daily_bars[:-1], last_bar
    return daily_bars, None


def load_authoritative_daily_bars(
    db_path: str | Path,
    symbol: str,
    *,
    live: bool | None = None,
    force_refresh: bool = False,
) -> tuple[str, list[dict[str, Any]], str, bool]:
    """加载已收盘权威日线；返回 (norm_sym, daily_bars, data_source, is_offline_fallback)."""
    norm_sym, ticker = normalize_symbol(symbol)
    if not norm_sym:
        raise ValueError("Invalid empty symbol")

    live_enabled = should_use_live_feed(live)

    # 1) 若线上挂载了 Cloud Storage 共享行情桶，优先读桶快照
    bucket_bars = _read_market_bucket(norm_sym)
    if bucket_bars:
        return norm_sym, bucket_bars, "gcs_market_bucket", False

    # 2) 非实时测试路径：严格保持确定性离线落库逻辑
    if not live_enabled:
        stored = load_stored_daily_bars(db_path, norm_sym)
        if stored:
            return norm_sym, stored, "sqlite_cache", False
        if norm_sym.startswith("OKX:"):
            bars = fetch_okx_daily(ticker)
            save_daily_bars(db_path, norm_sym, bars)
            return norm_sym, load_stored_daily_bars(db_path, norm_sym), "okx_public_daily", False
        seeded = fetch_daily_bars(norm_sym, prefer_offline=True)
        if seeded:
            save_daily_bars(db_path, norm_sym, seeded)
            return norm_sym, load_stored_daily_bars(db_path, norm_sym), "sample_offline", True
        return norm_sym, [], "empty", True

    # 3) 真实生产/自用实时路径：带 SingleFlight + TTL + SWR 后台刷新，绝不阻塞 UI 切股
    cache_key = f"daily:{norm_sym}"
    now = time.monotonic()
    if not force_refresh:
        bg_needed = False
        ret_val: tuple[str, list[dict[str, Any]], str, bool] | None = None
        with _CACHE_LOCK:
            cached = _DAILY_CACHE.get(cache_key)
            if cached and (now - cached[0]) < DAILY_TTL_SECONDS:
                ret_val = (norm_sym, list(cached[1]), cached[2], cached[3])
            elif cached:
                ret_val = (norm_sym, list(cached[1]), cached[2], cached[3])
                bg_needed = True
        if ret_val is not None:
            if bg_needed:
                _trigger_bg_daily_refresh(db_path, norm_sym, ticker)
            return ret_val

        stored_existing = load_stored_daily_bars(db_path, norm_sym)
        if stored_existing:
            with _CACHE_LOCK:
                _DAILY_CACHE[cache_key] = (now - DAILY_TTL_SECONDS + 15.0, list(stored_existing), "sqlite_swr", False)
            _trigger_bg_daily_refresh(db_path, norm_sym, ticker)
            return norm_sym, stored_existing, "sqlite_swr", False

    lock = _get_inflight_lock(cache_key)
    with lock:
        now = time.monotonic()
        if not force_refresh:
            with _CACHE_LOCK:
                cached = _DAILY_CACHE.get(cache_key)
                if cached and (now - cached[0]) < DAILY_TTL_SECONDS:
                    return norm_sym, list(cached[1]), cached[2], cached[3]

        is_fallback = False
        source = "sqlite_cache"
        fresh_bars: list[dict[str, Any]] = []
        try:
            if norm_sym.startswith("OKX:"):
                fresh_bars = fetch_okx_daily(ticker)
                source = "okx_public_live"
            else:
                fresh_bars = fetch_daily_bars(norm_sym, prefer_offline=False)
                source = "yahoo_v8_live"
        except Exception:
            fresh_bars = []

        if fresh_bars:
            save_daily_bars(db_path, norm_sym, fresh_bars)
            stored = load_stored_daily_bars(db_path, norm_sym)
            with _CACHE_LOCK:
                _DAILY_CACHE[cache_key] = (time.monotonic(), list(stored), source, False)
            return norm_sym, stored, source, False

        # 若线上抓取异常，退回本地 SQLite 或样例 CSV，并诚实挂出离线兜底标志
        stored = load_stored_daily_bars(db_path, norm_sym)
        if stored:
            is_fallback = True
            source = "sqlite_fallback"
        else:
            try:
                seeded = fetch_daily_bars(norm_sym, prefer_offline=True)
                if seeded:
                    save_daily_bars(db_path, norm_sym, seeded)
                    stored = load_stored_daily_bars(db_path, norm_sym)
                    is_fallback = True
                    source = "sample_offline_fallback"
            except Exception:
                stored = []
                is_fallback = True
                source = "unavailable"
        with _CACHE_LOCK:
            _DAILY_CACHE[cache_key] = (time.monotonic(), list(stored), source, is_fallback)
        return norm_sym, stored, source, is_fallback


def _trigger_bg_daily_refresh(db_path: str | Path, norm_sym: str, ticker: str) -> None:
    """后台异步刷新日线缓存（SWR 模式，零阻塞立即返回本地已有数据）."""
    bg_key = f"bg_daily:{norm_sym}"
    with _CACHE_LOCK:
        if bg_key in _BG_REFRESH_ACTIVE:
            return
        _BG_REFRESH_ACTIVE.add(bg_key)

    def _job() -> None:
        try:
            fresh = fetch_okx_daily(ticker) if norm_sym.startswith("OKX:") else fetch_daily_bars(norm_sym, prefer_offline=False)
            if fresh:
                save_daily_bars(db_path, norm_sym, fresh)
                stored = load_stored_daily_bars(db_path, norm_sym)
                src = "okx_public_live" if norm_sym.startswith("OKX:") else "yahoo_v8_live"
                with _CACHE_LOCK:
                    _DAILY_CACHE[f"daily:{norm_sym}"] = (time.monotonic(), list(stored), src, False)
        except Exception:
            pass
        finally:
            with _CACHE_LOCK:
                _BG_REFRESH_ACTIVE.discard(bg_key)

    threading.Thread(target=_job, daemon=True).start()


def _trigger_bg_live_refresh(norm_sym: str, ticker: str, closed_bars: list[dict[str, Any]], anchor_close: float) -> None:
    """后台异步刷新盘中实时分时与报价（SWR 模式，零阻塞立即返回近45秒热缓存）."""
    bg_key = f"bg_live:{norm_sym}"
    with _CACHE_LOCK:
        if bg_key in _BG_REFRESH_ACTIVE:
            return
        _BG_REFRESH_ACTIVE.add(bg_key)

    def _job() -> None:
        try:
            cache_key = f"live:{norm_sym}"
            if norm_sym.startswith("OKX:"):
                live_data = fetch_okx_live_session(ticker, closed_bars=closed_bars)
                if live_data:
                    with _CACHE_LOCK:
                        _LIVE_CACHE[cache_key] = (time.monotonic(), dict(live_data))
                return
            iex_q = _fetch_optional_iex_quote(ticker)
            yf_live = fetch_us_intraday_and_quote(ticker)
            if iex_q and iex_q.get("last_price"):
                yf_live["last_price"] = iex_q["last_price"]
                yf_live["source"] = iex_q["source"]
            if yf_live:
                if yf_live.get("last_price") and anchor_close > 0:
                    yf_live["prev_close"] = round(anchor_close, 2)
                    yf_live["change_pct"] = round((float(yf_live["last_price"]) - anchor_close) / anchor_close * 100, 2)
                with _CACHE_LOCK:
                    _LIVE_CACHE[cache_key] = (time.monotonic(), dict(yf_live))
        except Exception:
            pass
        finally:
            with _CACHE_LOCK:
                _BG_REFRESH_ACTIVE.discard(bg_key)

    threading.Thread(target=_job, daemon=True).start()


def get_live_session_payload(
    symbol: str,
    closed_bars: list[dict[str, Any]],
    *,
    live: bool | None = None,
    active_day_hint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构建盘中实时折线与呼吸光点载荷（已收盘期间返回静默停盘态，盘中附带分时点与实时报价）."""
    norm_sym, ticker = normalize_symbol(symbol)
    live_enabled = should_use_live_feed(live)

    if norm_sym.startswith("OKX:"):
        base_status = {
            "session": "crypto_24x7",
            "is_trading": True,
            "label_zh": "7×24 实时交易中",
            "detail_zh": "OKX 现货实时流 · UTC 日线 · 成交额 USDT",
            "et_clock": "",
            "last_price": float(closed_bars[-1]["close"]) if closed_bars else 0.0,
            "prev_close": float(closed_bars[-1]["close"]) if closed_bars else 0.0,
            "change_pct": 0.0,
            "anchor_time": closed_bars[-1]["time"] if closed_bars else "",
            "anchor_close": float(closed_bars[-1]["close"]) if closed_bars else 0.0,
            "intraday_points": [],
            "source": "okx_static",
        }
        if not live_enabled:
            return base_status
        cache_key = f"live:{norm_sym}"
        now = time.monotonic()
        swr_hit: dict[str, Any] | None = None
        bg_refresh = False
        with _CACHE_LOCK:
            cached = _LIVE_CACHE.get(cache_key)
            if cached and (now - cached[0]) < LIVE_SWR_SECONDS:
                swr_hit = dict(cached[1])
                bg_refresh = (now - cached[0]) >= LIVE_TTL_SECONDS
        if swr_hit is not None:
            if bg_refresh:
                _trigger_bg_live_refresh(norm_sym, ticker, closed_bars, 0.0)
            return swr_hit
        # 与美股一致：冷启动先返回骨架，后台补齐实时价，避免切股时阻塞。
        _trigger_bg_live_refresh(norm_sym, ticker, closed_bars, 0.0)
        return base_status

    status = get_live_session_status()
    anchor_close = float(closed_bars[-1]["close"]) if closed_bars else 0.0
    anchor_time = closed_bars[-1]["time"] if closed_bars else ""
    payload: dict[str, Any] = {
        **status,
        "last_price": float(active_day_hint["close"]) if active_day_hint else anchor_close,
        "prev_close": anchor_close,
        "change_pct": 0.0,
        "anchor_time": anchor_time,
        "anchor_close": anchor_close,
        "intraday_points": [],
        "source": "schedule_only",
    }
    if not live_enabled:
        return payload

    cache_key = f"live:{norm_sym}"
    now = time.monotonic()
    us_swr: dict[str, Any] | None = None
    us_bg = False
    with _CACHE_LOCK:
        cached = _LIVE_CACHE.get(cache_key)
        if cached and (now - cached[0]) < LIVE_SWR_SECONDS:
            us_swr = dict(cached[1])
            us_bg = (now - cached[0]) >= LIVE_TTL_SECONDS
    def _overlay_hub(state: dict[str, Any]) -> dict[str, Any]:
        """用实时价覆盖价格字段，杜绝「夜盘交易中却显示上周五收盘价」.

        优先读常驻枢纽（纯内存，微秒级）；多实例部署下新实例的枢纽可能还没
        轮到这一只，此时同步取一次单标的报价（2 秒缓存），宁可慢一点也不能给错价。
        """
        price = 0.0
        src = ""
        ptime = None
        night_price = night_time = None
        # 主价：Yahoo fulldayPrice（与移动端券商口径一致，含夜盘）
        try:
            yf = fetch_yahoo_fullday(ticker)
        except Exception:
            yf = None
        try:
            hub = get_hub().peek(norm_sym)
        except Exception:
            hub = None
        if yf and yf > 0:
            price = float(yf)
            src = "yahoo_fullday"
            ptime = hub.get("price_time") if hub else None
            night_price, night_time = (hub.get("night_price"), hub.get("night_time")) if hub else (None, None)
        elif hub and hub.get("price"):
            price = float(hub["price"])
            src = hub.get("price_source") or "quote_hub"
            ptime = hub.get("price_time")
            night_price, night_time = hub.get("night_price"), hub.get("night_time")
        else:
            if _HUB_FALLBACK_SLOTS.acquire(blocking=False):
                try:
                    q = fetch_us_extended_quote(ticker, timeout=HUB_FALLBACK_TIMEOUT)
                    price = float(q.get("last_price") or 0.0)
                    src = q.get("source") or "cnbc_extended"
                    night_price = q.get("extended_last") or (price if q.get("extended_type") else None)
                    night_time = q.get("extended_time")
                except Exception:
                    price, src = 0.0, ""
                finally:
                    _HUB_FALLBACK_SLOTS.release()
        if price <= 0:
            return state
        state["last_price"] = round(price, 2)
        state["source"] = src
        state["price_time"] = ptime
        state["night_price"] = night_price
        state["night_time"] = night_time
        if anchor_close > 0:
            state["prev_close"] = round(anchor_close, 2)
            state["change_pct"] = round((price - anchor_close) / anchor_close * 100, 2)
        return state

    if us_swr is not None:
        if us_bg:
            _trigger_bg_live_refresh(norm_sym, ticker, closed_bars, anchor_close)
        merged = {**payload, **us_swr}
        merged["anchor_time"] = anchor_time
        merged["anchor_close"] = anchor_close
        return _overlay_hub(merged)

    # 冷启动（该标的首次被请求）不再同步打上游：先返回只含收盘锚点的骨架，
    # 由后台任务补齐分时序列；但价格本身必须立刻用枢纽快照覆盖，否则夜盘会显示收盘价。
    _trigger_bg_live_refresh(norm_sym, ticker, closed_bars, anchor_close)
    return _overlay_hub(payload)


def get_chart_feed(
    db_path: str | Path,
    symbol: str,
    timeframe: str = "1D",
    *,
    live: bool | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """统一工作台行情加载入口：严分已收盘 K 线与盘中呼吸折线状态."""
    norm_sym, raw_daily, data_source, is_fallback = load_authoritative_daily_bars(
        db_path,
        symbol,
        live=live,
        force_refresh=force_refresh,
    )
    if not raw_daily:
        return {
            "symbol": norm_sym,
            "timeframe": timeframe,
            "symbol_meta": get_symbol_meta(norm_sym),
            "asset_profile": get_asset_profile(norm_sym),
            "daily_bars": [],
            "bars": [],
            "live_session": get_live_session_payload(norm_sym, [], live=live),
            "data_source": data_source,
            "is_offline_fallback": is_fallback,
        }

    live_enabled = should_use_live_feed(live)
    closed_daily, active_day_hint = _split_closed_and_active_day(raw_daily, norm_sym, live_enabled)
    resampled = resample_bars(closed_daily, timeframe)
    live_session = get_live_session_payload(
        norm_sym,
        closed_daily,
        live=live,
        active_day_hint=active_day_hint,
    )
    # 若为 1W / 1M / 1Q 且当期仍未结束，在当前运行态显式告知画布右侧应以实时线延伸
    if resampled and timeframe in ("1W", "1M", "1Q"):
        live_session["unclosed_tf_bridge"] = bool(live_session.get("is_trading"))
        live_session["tf_anchor_close"] = float(resampled[-1]["close"])

    return {
        "symbol": norm_sym,
        "timeframe": timeframe,
        "symbol_meta": get_symbol_meta(norm_sym),
        "asset_profile": get_asset_profile(norm_sym),
        "daily_bars": closed_daily,
        "bars": resampled,
        "live_session": live_session,
        "data_source": data_source,
        "is_offline_fallback": is_fallback,
    }


def get_batch_quotes(
    db_path: str | Path,
    symbols: list[str],
    *,
    live: bool | None = None,
) -> dict[str, dict[str, Any]]:
    """并发批量拉取多只标的的实时报价与分时尾部点（供多标签、4 宫格与观察池刷新）."""
    normed: list[str] = []
    seen: set[str] = set()
    # 上限从 8 提到 64：用户的核心观察池有 45 只，写死 8 会静默丢标。
    for raw_sym in symbols[:64]:
        norm_sym, _ = normalize_symbol(raw_sym)
        if norm_sym and norm_sym not in seen:
            seen.add(norm_sym)
            normed.append(norm_sym)
    if not normed:
        return {}

    # 让常驻枢纽也知道这批标的，后续刷新由它批量完成，不再逐只打上游。
    try:
        get_hub().ensure(t for t in (s.replace("US:", "") for s in normed) if not t.startswith("OKX"))
    except Exception:
        pass

    def _one(norm_sym: str) -> tuple[str, dict[str, Any]]:
        try:
            _, daily, source, is_fallback = load_authoritative_daily_bars(db_path, norm_sym, live=live)
            closed_daily, hint = _split_closed_and_active_day(daily, norm_sym, should_use_live_feed(live))
            live_sess = get_live_session_payload(norm_sym, closed_daily, live=live, active_day_hint=hint)
            return norm_sym, {
                "symbol": norm_sym,
                "asset_profile": get_asset_profile(norm_sym),
                "live_session": live_sess,
                "data_source": source,
                "is_offline_fallback": is_fallback,
            }
        except Exception as exc:
            return norm_sym, {"symbol": norm_sym, "error": str(exc)}

    out: dict[str, dict[str, Any]] = {}
    if len(normed) == 1:
        k, v = _one(normed[0])
        out[k] = v
        return out
    with ThreadPoolExecutor(max_workers=min(4, len(normed))) as pool:
        for k, v in pool.map(_one, normed):
            out[k] = v
    return out
