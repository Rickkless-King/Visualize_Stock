"""核心标的常驻批量报价枢纽（Quote Hub）.

为什么需要它：
    上游单次请求支持一次返回多只标的的报价，但如果每只标的各发一个请求，
    45 只在 2 秒节拍下就是 45 次/2 秒，必然触发限流；而逐只同步等待又会让
    首次切股卡 1–2 秒。这里用「一个后台线程 + 一次批量请求 + 内存快照」把
    上游成本压到约 1 次/秒，前端读快照是纯内存操作（微秒级）。

设计要点：
    1. 批量：所有标的拼成一次请求，失败才退化为分片；
    2. 常驻：与浏览器是否打开无关，后台线程持续刷新；
    3. 零阻塞：读接口只读内存快照，永不等网络；
    4. 自适应：出错指数退避，恢复后自动回到正常节拍。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import threading
import time
from typing import Any, Iterable
import urllib.request

# 用户指定的核心观察池（去重后 45 只）
WATCHLIST: tuple[str, ...] = (
    "NVDA", "GTLB", "PANW", "CRWD", "SNOW", "DDOG", "MDB", "NET", "ESTC", "CVLT",
    "NOW", "RBRK", "ANT", "PLTR", "SPY", "QQQ", "USO", "BE", "IREN", "NBIS",
    "CRWV", "GEV", "OKLO", "AAPL", "VEEV", "AVGO", "META", "MSTR", "TEM", "KO",
    "DRAM", "IGV", "MUU", "GFS", "ARM", "NOK", "CBRS", "ORCL", "DELL", "GLW",
    "AMD", "XLV", "XLF", "LITE", "GOOG",
)

_YF_FULLDAY_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1d&range=1d"


def _fetch_yf_fullday(ticker: str, timeout: float = 4.0) -> float | None:
    """Yahoo meta.fulldayPrice：含夜盘的当日最新成交价（网页上标 Overnight）.

    单请求约 1.3KB，无批量接口，因此由枢纽按轮询方式慢速扫全池。
    """
    req = urllib.request.Request(
        _YF_FULLDAY_URL.format(ticker=ticker),
        headers={"User-Agent": _USER_AGENT},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    meta = ((payload.get("chart") or {}).get("result") or [{}])[0].get("meta") or {}
    price = _price(meta.get("fulldayPrice"))
    return float(price) if price and price > 0 else None


_BATCH_URL = (
    "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
    "?symbols={symbols}&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json"
)
_USER_AGENT = "Mozilla/5.0 (VisualizeStock/2.0 QuoteHub)"


def _price(raw: Any) -> float | None:
    try:
        return float(str(raw).replace(",", "").replace("%", "").replace("+", "").strip())
    except (TypeError, ValueError):
        return None


class QuoteHub:
    """批量报价后台刷新器：一次请求覆盖全池，内存快照供读."""

    def __init__(
        self,
        symbols: Iterable[str] = WATCHLIST,
        *,
        min_interval: float | None = None,
        timeout: float = 8.0,
        max_inflight: int | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._snapshot: dict[str, dict[str, Any]] = {}
        self._dynamic: set[str] = set()
        self._base: list[str] = [s.upper() for s in symbols]
        # 环境变量可在 Cloud Run 上直接调参，不必重新构建镜像：
        #   QUOTE_HUB_MIN_INTERVAL  两次提交之间的最短间隔（秒）
        #   QUOTE_HUB_INFLIGHT      同时保持在飞的上游请求数
        env_interval = os.getenv("QUOTE_HUB_MIN_INTERVAL", "").strip()
        env_inflight = os.getenv("QUOTE_HUB_INFLIGHT", "").strip()
        self._min_interval = float(env_interval) if env_interval else (min_interval if min_interval is not None else 0.32)
        self._max_inflight = int(env_inflight) if env_inflight else (max_inflight or 3)
        self._timeout = timeout
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._cycles = 0
        self._errors = 0
        self._last_success = 0.0
        self._last_error = ""
        self._last_latency = 0.0
        self._last_symbol_count = 0
        self._version = 0
        self._yf: dict[str, tuple[float, float]] = {}
        # 动态标的租约：ensure() 每次点名都续租，超过 TTL 未再被点名就移出刷新池。
        # 为什么必须有：没有它的话，用户浏览过的长尾股票会永久留在后台轮询，
        # 逛 100 只就从 45 只膨胀到 145 只，等于变相全市场常驻——违背「只给打开的标签拉分时」。
        self._dynamic_lease: dict[str, float] = {}
        self._lease_ttl = float(os.getenv("QUOTE_HUB_LEASE_TTL", "120") or 120)
        self._record_enabled = os.getenv("RECORD_TICKS", "1") not in ("0", "false", "False")
        self._pending_ticks: dict[str, float] = {}
        self._last_tick_flush = 0.0
        self._yf_cycles = 0
        self._yf_thread: threading.Thread | None = None

    # ---------- 生命周期 ----------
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
        """快照版本号：每次成功合并自增，供 SSE 判断是否有新数据."""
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
                "errors": self._errors,
                "last_error": self._last_error,
                "last_success_ago_s": round(time.monotonic() - self._last_success, 2) if self._last_success else None,
                "last_latency_s": round(self._last_latency, 3),
                "last_symbol_count": self._last_symbol_count,
                "min_interval_s": self._min_interval,
                "max_inflight": self._max_inflight,
            }

    def ensure(self, tickers: Iterable[str]) -> None:
        """把当前订阅的标的并入刷新池并续租（例如用户打开了一个长尾代码的标签）."""
        new: list[str] = []
        now = time.monotonic()
        with self._lock:
            for raw in tickers:
                t = str(raw).upper().removeprefix("US:").strip()
                if not t or t in self._base:
                    continue
                self._dynamic_lease[t] = now  # 每次 SSE 重连 / ticks 轮询都会续租
                if t not in self._dynamic:
                    self._dynamic.add(t)
                    new.append(t)
        if new:
            # 立刻拉一次，避免新标的要等下一轮节拍
            try:
                self._fetch_batch(new)
            except Exception as exc:  # 失败不影响主循环
                with self._lock:
                    self._last_error = f"ensure: {exc}"

    # ---------- 内部 ----------
    def _symbols(self) -> list[str]:
        with self._lock:
            # 过期租约清理：关闭标签后不再续租，TTL 到期就停止轮询该标的。
            expired = [t for t, lease in self._dynamic_lease.items() if time.monotonic() - lease > self._lease_ttl]
            for t in expired:
                self._dynamic.discard(t)
                self._dynamic_lease.pop(t, None)
                self._snapshot.pop(t, None)  # 顺手释放快照，避免内存随浏览历史增长
                self._yf.pop(t, None)
            return self._base + sorted(self._dynamic)

    def _loop(self) -> None:
        """流水线刷新：始终保持 1–2 个请求在飞，而不是串行等待上游往返.

        串行轮询的周期下限 = 上游往返延迟（实测 1.0–1.8 秒），这是物理约束；
        让请求重叠后，快照刷新间隔被压缩到「延迟 / 并发度」，实测可到 0.5 秒级。
        """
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
                time.sleep(0.02)

    def _yf_loop(self) -> None:
        """按轮询慢扫全池的 Yahoo fulldayPrice（约 3 只/秒，一轮 15 秒）."""
        per_sec = int(os.getenv("YAHOO_SWEEP_PER_SEC", "3") or 3)
        idx = 0
        while not self._stop.is_set():
            syms = [s for s in self._symbols()]
            if not syms:
                if self._stop.wait(1.0):
                    break
                continue
            for i in range(min(per_sec, len(syms))):
                sym = syms[(idx + i) % len(syms)]
                try:
                    p = _fetch_yf_fullday(sym)
                    if p:
                        with self._lock:
                            self._yf[sym] = (time.monotonic(), p)
                            self._yf_cycles += 1
                            self._version += 1
                except Exception:
                    pass
            idx = (idx + per_sec) % len(syms)
            if self._stop.wait(1.0):
                break

    def _fetch_batch(self, symbols: list[str]) -> None:
        if not symbols:
            return
        # 单请求覆盖全池；标的多到 URL 过长时才分片（当前 45 只约 200 字节，远未触顶）
        chunks = [symbols[i:i + 60] for i in range(0, len(symbols), 60)]
        merged: dict[str, dict[str, Any]] = {}
        started = time.monotonic()
        for chunk in chunks:
            merged.update(self._fetch_chunk(chunk))
        latency = time.monotonic() - started
        with self._lock:
            # 流水线并发下回包可能乱序：只接受比现有记录更新的数据，避免旧价覆盖新价。
            for ticker, quote in merged.items():
                prev = self._snapshot.get(ticker)
                if prev and prev.get("fetched_at", 0) > quote.get("fetched_at", 0):
                    continue
                self._snapshot[ticker] = quote
            self._version += 1
            self._cycles += 1
            self._last_success = time.monotonic()
            self._last_latency = latency
            self._last_symbol_count = len(merged)
        self._accumulate_ticks(merged)

    def _accumulate_ticks(self, quotes: dict[str, dict[str, Any]]) -> None:
        """把本轮价格交给记录器（每 5 秒落盘一次，按分钟聚合）."""
        if not self._record_enabled or not quotes:
            return
        now = time.monotonic()
        with self._lock:
            for sym, q in quotes.items():
                px = q.get("last_price")
                if not px:
                    continue
                prev = self._pending_ticks.get(sym)
                if prev is None or abs(prev - float(px)) > 1e-9:
                    self._pending_ticks[sym] = float(px)
            if now - self._last_tick_flush < 5.0 or not self._pending_ticks:
                return
            batch = dict(self._pending_ticks)
            self._pending_ticks.clear()
            self._last_tick_flush = now
        try:
            from storage.tick_store import record_prices

            record_prices(batch)
        except Exception:
            pass  # 记录失败绝不影响行情主链路

    def _fetch_chunk(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        url = _BATCH_URL.format(symbols="|".join(symbols))
        req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
        with urllib.request.urlopen(req, timeout=self._timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        rows = ((payload.get("FormattedQuoteResult") or {}).get("FormattedQuote") or [])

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
            last_price = ext_last if (ext_type and ext_last) else (regular_last or ext_last)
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
                "source": "quote_hub",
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
