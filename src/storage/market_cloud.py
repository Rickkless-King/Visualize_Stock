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
    parser.add_argument("symbols", nargs="+")
    args = parser.parse_args()
    for sym in args.symbols:
        publish(args.bucket, sym)
