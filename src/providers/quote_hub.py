"""核心标的常驻批量报价枢纽与 O(1) 多客户端事件驱动广播器 (QuoteHub).

核心优化：
1. HTTP 连接池复用（0 重复 TLS 握手）；
2. CNBC 时段感知解析：常规盘 09:30-16:00 ET 强制取 regular_last，彻底消除 ExtendedMktQuote.type 残留冻结股价 Bug；
3. 活跃标的优先队列 (`prioritize`)：新切标的立即优先拉取 Yahoo fulldayPrice；
4. 零空转增量广播：仅合成价格真实变更时才自增 `_version`、预序列化 delta 并唤醒全部异步 SSE 订阅者（支撑 1,000+ 并发连接）；
5. 休市/无变化零写库：记录合成主价（Yahoo fullday 优先），`clearing_pause` 或同分钟价格未变 0 次落盘。
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import threading
import time
from typing import Any, Iterable

from providers.http_pool import get_http_client

# 用户指定的核心观察池（去重后 45 只）
WATCHLIST: tuple[str, ...] = (
    "NVDA", "GTLB", "PANW", "CRWD", "SNOW", "DDOG", "MDB", "NET", "ESTC", "CVLT",
    "NOW", "RBRK", "ANT", "PLTR", "SPY", "QQQ", "USO", "BE", "IREN", "NBIS",
    "CRWV", "GEV", "OKLO", "AAPL", "VEEV", "AVGO", "META", "MSTR", "TEM", "KO",
    "DRAM", "IGV", "MUU", "GFS", "ARM", "NOK", "CBRS", "ORCL", "DELL", "GLW",
    "AMD", "XLV", "XLF", "LITE", "GOOG",
)

_YF_FULLDAY_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1d&range=1d"
_BATCH_URL = (
    "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
    "?symbols={symbols}&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json"
)
_VALID_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.-]{0,11}$")
_MAX_DYNAMIC_TICKERS = 64


def _price(raw: Any) -> float | None:
    try:
        return float(str(raw).replace(",", "").replace("%", "").replace("+", "").strip())
    except (TypeError, ValueError):
        return None


def _fetch_yf_fullday(ticker: str, timeout: float = 4.0) -> float | None:
    """Yahoo meta.fulldayPrice：含夜盘的当日最新成交价."""
    resp = get_http_client().get(_YF_FULLDAY_URL.format(ticker=ticker), timeout=timeout)
    resp.raise_for_status()
    payload = resp.json()
    meta = ((payload.get("chart") or {}).get("result") or [{}])[0].get("meta") or {}
    price = _price(meta.get("fulldayPrice"))
    return float(price) if price and price > 0 else None


def _current_us_session() -> str:
    from providers.us_equity import classify_us_session
    return classify_us_session(time.time())


class QuoteHub:
    """批量报价后台刷新器 + O(1) 事件驱动增量广播枢纽."""

    def __init__(
        self,
        symbols: Iterable[str] = WATCHLIST,
        *,
        min_interval: float | None = None,
        timeout: float = 8.0,
        max_inflight: int | None = None,
        record_ticks: bool | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._snapshot: dict[str, dict[str, Any]] = {}
        self._dynamic: OrderedDict[str, float] = OrderedDict()
        self._base: list[str] = [s.upper() for s in symbols]
        self._base_set: set[str] = set(self._base)
        env_interval = os.getenv("QUOTE_HUB_MIN_INTERVAL", "").strip()
        env_inflight = os.getenv("QUOTE_HUB_INFLIGHT", "").strip()
        self._min_interval = float(env_interval) if env_interval else (min_interval if min_interval is not None else 0.40)
        self._max_inflight = int(env_inflight) if env_inflight else (max_inflight or 2)
        self._timeout = timeout
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._yf_thread: threading.Thread | None = None
        self._cycles = 0
        self._errors = 0
        self._last_success = 0.0
        self._last_error = ""
        self._last_latency = 0.0
        self._last_symbol_count = 0
        self._version = 0
        self._yf: dict[str, tuple[float, float]] = {}
        self._last_composed_price: dict[str, float] = {}
        self._delta_ring: deque[tuple[int, dict[str, dict[str, Any]], bytes]] = deque(maxlen=64)
        self._priority_q: deque[str] = deque(maxlen=32)
        self._priority_wake = threading.Event()
        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()
        self._sub_lock = threading.Lock()
        self._record_enabled = (
            bool(record_ticks)
            if record_ticks is not None
            else os.getenv("RECORD_TICKS", "1") not in ("0", "false", "False")
        )
        self._pending_ticks: dict[str, float] = {}
        self._last_recorded: dict[str, tuple[int, float]] = {}
        self._last_tick_flush = 0.0
        self._yf_cycles = 0

    def start(self) -> "QuoteHub":
        with self._lock:
            if self._thread and self._thread.is_alive():
                return self
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="quote-hub", daemon=True)
            self._thread.start()
            self._yf_thread = threading.Thread(target=self._yf_loop, name="quote-hub-yf", daemon=True)
            self._yf_thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._priority_wake.set()
        self._notify_subscribers()

    # ---------- Asyncio O(1) Fan-Out Pub/Sub ----------
    def subscribe(self, loop: asyncio.AbstractEventLoop) -> asyncio.Event:
        ev = asyncio.Event()
        with self._sub_lock:
            self._subscribers.add((loop, ev))
        return ev

    def unsubscribe(self, loop: asyncio.AbstractEventLoop, ev: asyncio.Event) -> None:
        with self._sub_lock:
            self._subscribers.discard((loop, ev))

    def _notify_subscribers(self) -> None:
        with self._sub_lock:
            subs = list(self._subscribers)
        for loop, ev in subs:
            try:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(ev.set)
            except RuntimeError:
                pass

    def delta_since(self, last_ver: int, wanted: set[str] | None = None) -> tuple[int, dict[str, dict[str, Any]] | None, bytes | None]:
        """Return (cur_ver, changed_dict, pre_serialized_frame_if_unfiltered)."""
        with self._lock:
            cur_ver = self._version
            if cur_ver == last_ver:
                return cur_ver, None, None
            # Fast O(1) exact delta for full stream when last_ver is in ring
            if not wanted and self._delta_ring and last_ver == self._delta_ring[-1][0] - 1:
                v, delta, frame = self._delta_ring[-1]
                return v, delta, frame
            merged: dict[str, dict[str, Any]] = {}
            if self._delta_ring and last_ver >= self._delta_ring[0][0] - 1:
                for v, delta, _ in self._delta_ring:
                    if v > last_ver:
                        for sym, q in delta.items():
                            if not wanted or sym in wanted:
                                merged[sym] = q
                return cur_ver, merged, None
            # Fallback full snapshot for initial connect or lagged consumer
            snap = self.peek_many(wanted) if wanted else self.snapshot()
            return cur_ver, snap, None

    # ---------- 读取（纯内存，永不等网络）----------
    def _compose_locked(self, t: str) -> dict[str, Any] | None:
        """合成一条报价：主价优先 Yahoo fulldayPrice（与移动端券商一致），CNBC 兜底."""
        cnbc = self._snapshot.get(t) or {}
        yfh = self._yf.get(t)
        yf_fresh = yfh[1] if (yfh and (time.monotonic() - yfh[0]) < 25.0) else None
        price = yf_fresh or cnbc.get("last_price")
        if not price:
            return None
        out = dict(cnbc)
        out.update(
            {
                "ticker": t,
                "price": price,
                "last_price": price,
                "price_source": "yahoo_fullday" if yf_fresh else (cnbc.get("source") or "cnbc"),
                "yahoo_fullday": yf_fresh,
                "night_price": cnbc.get("last_price"),
                "night_time": cnbc.get("extended_time"),
                "night_type": cnbc.get("extended_type", ""),
            }
        )
        return out

    def peek(self, ticker: str) -> dict[str, Any] | None:
        t = ticker.upper().removeprefix("US:").strip()
        with self._lock:
            return self._compose_locked(t)

    def peek_many(self, tickers: Iterable[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        with self._lock:
            for raw in tickers:
                t = str(raw).upper().removeprefix("US:").strip()
                hit = self._compose_locked(t)
                if hit:
                    out[t] = hit
        return out

    def version(self) -> int:
        with self._lock:
            return self._version

    def snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            keys = set(self._snapshot) | set(self._yf)
            return {k: q for k in keys if (q := self._compose_locked(k))}

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "tracked": len(self._snapshot),
                "watchlist": len(self._base),
                "dynamic": sorted(self._dynamic),
                "cycles": self._cycles,
                "yf_cycles": self._yf_cycles,
                "errors": self._errors,
                "last_error": self._last_error,
                "last_success_ago_s": round(time.monotonic() - self._last_success, 2) if self._last_success else None,
                "last_latency_s": round(self._last_latency, 3),
                "last_symbol_count": self._last_symbol_count,
                "min_interval_s": self._min_interval,
                "max_inflight": self._max_inflight,
            }

    def prioritize(self, ticker: str) -> None:
        """Promote a ticker to the front of Yahoo fullday refresh queue (non-blocking)."""
        t = ticker.upper().removeprefix("US:").strip()
        if not t or t.startswith("OKX:") or not _VALID_TICKER_RE.fullmatch(t):
            return
        with self._lock:
            if t not in self._priority_q:
                self._priority_q.appendleft(t)
            if t not in self._base_set:
                self._dynamic[t] = time.monotonic()
                self._dynamic.move_to_end(t)
                while len(self._dynamic) > _MAX_DYNAMIC_TICKERS:
                    self._dynamic.popitem(last=False)
        self._priority_wake.set()

    def ensure(self, tickers: Iterable[str]) -> None:
        """把新出现的合法标的并入刷新池（带 LRU 上限与后台优先刷新，不阻塞热路径）."""
        added = False
        with self._lock:
            now = time.monotonic()
            for raw in tickers:
                t = str(raw).upper().removeprefix("US:").strip()
                if not t or t.startswith("OKX:") or not _VALID_TICKER_RE.fullmatch(t):
                    continue
                if t in self._base_set:
                    continue
                if t not in self._dynamic:
                    added = True
                    if t not in self._priority_q:
                        self._priority_q.append(t)
                self._dynamic[t] = now
                self._dynamic.move_to_end(t)
                while len(self._dynamic) > _MAX_DYNAMIC_TICKERS:
                    self._dynamic.popitem(last=False)
        if added:
            self._priority_wake.set()

    # ---------- 内部 ----------
    def _symbols(self) -> list[str]:
        with self._lock:
            return self._base + list(self._dynamic.keys())

    def _commit_changes_locked(self, candidate_tickers: Iterable[str]) -> None:
        changed: dict[str, dict[str, Any]] = {}
        for t in candidate_tickers:
            composed = self._compose_locked(t)
            if not composed:
                continue
            new_px = float(composed["last_price"])
            old_px = self._last_composed_price.get(t)
            if old_px is None or abs(new_px - old_px) > 1e-6:
                self._last_composed_price[t] = new_px
                changed[t] = composed
        if changed:
            self._version += 1
            frame = f"event: ticks\ndata: {json.dumps({'v': self._version, 'ticks': changed}, ensure_ascii=False)}\n\n".encode("utf-8")
            self._delta_ring.append((self._version, changed, frame))
            self._notify_subscribers()
            self._queue_ticks_locked(changed)

    def _queue_ticks_locked(self, changed: dict[str, dict[str, Any]]) -> None:
        if not self._record_enabled or not changed:
            return
        if _current_us_session() == "clearing_pause":
            return
        cur_minute = int(time.time()) // 60 * 60
        for sym, q in changed.items():
            px = float(q.get("last_price") or 0.0)
            if px <= 0:
                continue
            prev = self._last_recorded.get(sym)
            if prev is None or prev[0] != cur_minute or abs(prev[1] - px) > 1e-6:
                self._pending_ticks[sym] = px
                self._last_recorded[sym] = (cur_minute, px)

    def _flush_pending_ticks(self, force: bool = False) -> None:
        if not self._record_enabled:
            return
        now = time.monotonic()
        with self._lock:
            if not self._pending_ticks:
                return
            if not force and (now - self._last_tick_flush) < 5.0:
                return
            batch = dict(self._pending_ticks)
            self._pending_ticks.clear()
            self._last_tick_flush = now
        try:
            from storage.tick_store import record_prices
            record_prices(batch)
        except Exception:
            pass

    def _loop(self) -> None:
        spacing = self._min_interval
        max_inflight = self._max_inflight
        backoff = 0.0
        with ThreadPoolExecutor(max_workers=max_inflight + 1, thread_name_prefix="quote-hub") as pool:
            pending: dict[Any, float] = {}
            next_submit = time.monotonic()
            while not self._stop.is_set():
                now = time.monotonic()
                if len(pending) < max_inflight and now >= next_submit + backoff:
                    pending[pool.submit(self._fetch_batch, self._symbols())] = now
                    next_submit = now + spacing
                for fut in [f for f in list(pending) if f.done()]:
                    pending.pop(fut, None)
                    try:
                        fut.result()
                        backoff = 0.0
                    except Exception as exc:
                        with self._lock:
                            self._errors += 1
                            self._last_error = f"{type(exc).__name__}: {exc}"
                        backoff = min(5.0, (backoff or 0.5) * 1.8)
                self._flush_pending_ticks()
                time.sleep(0.03)

    def _yf_loop(self) -> None:
        """按轮询扫全池 Yahoo fulldayPrice，支持活跃标的插队优先拉取."""
        per_sec = int(os.getenv("YAHOO_SWEEP_PER_SEC", "3") or 3)
        idx = 0
        while not self._stop.is_set():
            batch_syms: list[str] = []
            with self._lock:
                while self._priority_q and len(batch_syms) < per_sec:
                    cand = self._priority_q.popleft()
                    if cand not in batch_syms:
                        batch_syms.append(cand)
            syms = self._symbols()
            if syms and len(batch_syms) < per_sec:
                for _ in range(len(syms)):
                    cand = syms[idx % len(syms)]
                    idx += 1
                    if cand not in batch_syms:
                        batch_syms.append(cand)
                    if len(batch_syms) >= per_sec:
                        break
            if not batch_syms:
                if self._stop.wait(1.0):
                    break
                continue
            updated: list[str] = []
            for sym in batch_syms:
                if self._stop.is_set():
                    break
                try:
                    p = _fetch_yf_fullday(sym)
                    if p:
                        with self._lock:
                            self._yf[sym] = (time.monotonic(), p)
                            self._yf_cycles += 1
                        updated.append(sym)
                except Exception:
                    pass
            if updated:
                with self._lock:
                    self._commit_changes_locked(updated)
            self._priority_wake.wait(timeout=1.0)
            self._priority_wake.clear()

    def _fetch_batch(self, symbols: list[str]) -> None:
        if not symbols:
            return
        chunks = [symbols[i:i + 60] for i in range(0, len(symbols), 60)]
        merged: dict[str, dict[str, Any]] = {}
        started = time.monotonic()
        for chunk in chunks:
            merged.update(self._fetch_chunk(chunk))
        latency = time.monotonic() - started
        with self._lock:
            updated: list[str] = []
            for ticker, quote in merged.items():
                prev = self._snapshot.get(ticker)
                if prev and prev.get("fetched_at", 0) > quote.get("fetched_at", 0):
                    continue
                self._snapshot[ticker] = quote
                updated.append(ticker)
            self._cycles += 1
            self._last_success = time.monotonic()
            self._last_latency = latency
            self._last_symbol_count = len(merged)
            self._commit_changes_locked(updated)

    def _fetch_chunk(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        url = _BATCH_URL.format(symbols="|".join(symbols))
        resp = get_http_client().get(url, timeout=self._timeout)
        resp.raise_for_status()
        payload = resp.json()
        rows = ((payload.get("FormattedQuoteResult") or {}).get("FormattedQuote") or [])

        sess = _current_us_session()
        out: dict[str, dict[str, Any]] = {}
        now = time.monotonic()
        for row in rows:
            ticker = str(row.get("symbol") or "").upper().strip()
            if not ticker:
                continue
            ext = row.get("ExtendedMktQuote") or {}
            ext_last = _price(ext.get("last"))
            regular_last = _price(row.get("last"))
            ext_type = str(ext.get("type") or "")
            # 关键修复：CNBC ExtendedMktQuote.type 在常规盘可能残留盘前标志，
            # 因此 09:30–16:00 ET 常规盘强制优先取 regular_last，杜绝常规盘冻结！
            if sess == "regular":
                last_price = regular_last or ext_last
                src = "cnbc_regular" if regular_last else "cnbc_extended"
            else:
                last_price = ext_last if (ext_type and ext_last) else (regular_last or ext_last)
                src = "cnbc_extended" if (ext_type and ext_last) else "cnbc_regular"
            if not last_price:
                continue
            out[ticker] = {
                "ticker": ticker,
                "last_price": round(float(last_price), 2),
                "extended_last": round(ext_last, 2) if ext_last else None,
                "regular_last": round(regular_last, 2) if regular_last else None,
                "extended_type": ext_type,
                "extended_pct": _price(ext.get("change_pct")),
                "extended_time": str(ext.get("last_timedate") or ""),
                "source": src,
                "fetched_at": now,
            }
        return out


_HUB: QuoteHub | None = None
_HUB_LOCK = threading.Lock()


def get_hub() -> QuoteHub:
    """进程级单例；首次调用时启动后台线程."""
    global _HUB
    if _HUB is None:
        with _HUB_LOCK:
            if _HUB is None:
                _HUB = QuoteHub().start()
    return _HUB
