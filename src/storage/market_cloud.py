"""Publish one atomic daily-bar snapshot per symbol. Run as a scheduled Cloud Run Job.

为什么支持并发：全市场 10,338 只串行要 2.8 小时，跑不完 06:00 的调度窗口。
实测并发 8 约 6 只/秒，全市场约 28 分钟；每个请求是独立 HTTP，线程池安全。
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
from functools import lru_cache

from providers.us_equity import fetch_daily_bars, normalize_symbol


@lru_cache(maxsize=1)
def bucket(name: str):
    from google.cloud import storage

    return storage.Client().bucket(name)


def object_for(name: str, symbol: str):
    normalized, _ = normalize_symbol(symbol)
    if not re.fullmatch(r"(US|OKX):[A-Z0-9][A-Z0-9.-]{0,14}", normalized):
        raise ValueError("Invalid symbol")
    return bucket(name).blob("daily/" + normalized.replace(":", "/") + ".json")


def read_snapshot(name: str, symbol: str) -> list[dict]:
    return json.loads(object_for(name, symbol).download_as_bytes())["bars"]


def publish(name: str, symbol: str) -> None:
    from google.api_core.exceptions import NotFound

    blob = object_for(name, symbol)
    try:
        blob.reload()
        generation = blob.generation
        old = json.loads(blob.download_as_bytes(if_generation_match=generation))["bars"]
    except NotFound:
        generation, old = 0, []
    fresh = fetch_daily_bars(symbol, prefer_offline=False)
    if not fresh:
        raise ValueError("Empty upstream history")
    dates = {row["time"]: row for row in old + fresh}
    bars = [dates[day] for day in sorted(dates)]
    payload = dict(symbol=normalize_symbol(symbol)[0], as_of=bars[-1]["time"], bars=bars)
    blob.upload_from_string(
        json.dumps(payload, allow_nan=False),
        content_type="application/json",
        if_generation_match=generation,
    )
    print(symbol, len(bars), payload["as_of"])


def load_universe(path: str | Path, *, core_only: bool = False) -> list[str]:
    """从 us_universe.json 读取代码清单；Yahoo 格式（BRK-B）直接可用."""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    tickers = payload.get("tickers") or {}
    if core_only:
        return [t for t, meta in tickers.items() if meta.get("core")]
    return list(tickers.keys())


def _run(args: argparse.Namespace) -> None:
    targets: list[str] = list(args.symbols)
    if args.universe:
        path = Path(__file__).resolve().parents[2] / "data" / "sample" / "us_universe.json"
        targets += [f"US:{t}" for t in load_universe(path, core_only=args.core_only)]
    elif args.watchlist or not targets:
        from providers.quote_hub import WATCHLIST

        targets += [f"US:{t}" for t in WATCHLIST]
    if args.include_crypto:
        from providers.crypto_market import PAIRS

        targets += [f"OKX:{pair}" for pair in PAIRS]

    # 去重保序，避免同一标的重复上传覆盖
    seen: set[str] = set()
    ordered = [t for t in targets if not (t in seen or seen.add(t))]
    workers = max(1, min(16, args.workers))
    print(f"发布 {len(ordered)} 只，并发 {workers}", flush=True)

    failed: list[str] = []
    done = 0
    # 为什么用 ThreadPoolExecutor：publish 里每只都是独立 HTTP + GCS 对象，
    # 线程间只通过无锁的 blob generation 做乐观并发，不会互相覆盖。
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(publish, args.bucket, sym): sym for sym in ordered}
        for fut in as_completed(futures):
            sym = futures[fut]
            done += 1
            try:
                fut.result()
            except Exception as exc:  # 单只失败不阻断整批，最后统一汇报
                failed.append(f"{sym}: {type(exc).__name__}: {exc}")
                print(f"FAILED {sym}: {exc}", flush=True)
            if done % 200 == 0:
                print(f"进度 {done}/{len(ordered)}，失败 {len(failed)}", flush=True)

    print(f"\n完成 {len(ordered) - len(failed)}/{len(ordered)}")
    if failed:
        print("失败清单:")
        for item in failed:
            print("  " + item)
        # 全市场里 2% 是退市/OTC 噪音，失败不应让整个 Job 标红；
        # 只在失败超过 10% 时才返回非零，提醒人工检查数据源。
        if len(failed) > len(ordered) * 0.10:
            raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("bucket")
    parser.add_argument("symbols", nargs="*")
    parser.add_argument("--watchlist", action="store_true", help="发布 quote_hub.WATCHLIST 全量")
    parser.add_argument(
        "--universe",
        action="store_true",
        help="发布 data/sample/us_universe.json 全市场清单（SEC + S&P500 + Nasdaq100 交叉验证）",
    )
    parser.add_argument("--core-only", action="store_true", help="配合 --universe，只发 518 只核心池")
    parser.add_argument(
        "--workers",
        type=int,
        default=int(os.getenv("MARKET_PUBLISH_WORKERS", "8")),
        help="并发数，默认 8（实测 6 只/秒，超过 8 不再提速且可能触发上游限流）",
    )
    parser.add_argument("--include-crypto", action="store_true", help="额外发布 OKX 现货对")
    _run(parser.parse_args())
