"""Publish one atomic daily-bar snapshot per symbol. Run as a scheduled Cloud Run Job."""
from __future__ import annotations

import argparse
import json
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("bucket")
    parser.add_argument("symbols", nargs="*")
    parser.add_argument(
        "--watchlist",
        action="store_true",
        help="发布 providers.quote_hub.WATCHLIST 全量（与 App 报价枢纽共用同一份清单，避免漂移）",
    )
    parser.add_argument(
        "--include-crypto",
        action="store_true",
        help="额外发布 OKX 现货对（保留原有的加密行情快照）",
    )
    args = parser.parse_args()

    targets: list[str] = list(args.symbols)
    if args.watchlist or not targets:
        from providers.quote_hub import WATCHLIST

        targets += [f"US:{t}" for t in WATCHLIST]
    if args.include_crypto:
        from providers.crypto_market import PAIRS

        targets += [f"OKX:{pair}" for pair in PAIRS]

    # 去重保序，避免同一标的重复上传覆盖
    seen: set[str] = set()
    ordered = [t for t in targets if not (t in seen or seen.add(t))]

    failed: list[str] = []
    for sym in ordered:
        try:
            publish(args.bucket, sym)
        except Exception as exc:  # 单只失败不阻断整批，最后统一汇报
            failed.append(f"{sym}: {type(exc).__name__}: {exc}")
            print(f"FAILED {sym}: {exc}", flush=True)

    print(f"\n完成 {len(ordered) - len(failed)}/{len(ordered)}")
    if failed:
        print("失败清单:")
        for item in failed:
            print("  " + item)
        raise SystemExit(1)
