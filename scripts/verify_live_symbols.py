"""核对线上站点对核心观察池的覆盖情况.

用法：
    python scripts/verify_live_symbols.py
    python scripts/verify_live_symbols.py --base https://fin.wyx-ai.com
    python scripts/verify_live_symbols.py NVDA PLTR OKLO

背景：线上服务在 MARKET_BUCKET 模式下只认已经发布到桶里的标的，缺失时返回
     {"detail": "该标的尚未发布行情"}（HTTP 404）。换标的池后必须先跑一次
     market-refresh Job，再用本脚本确认 45 只全部就位，才谈得上切流量。
"""
from __future__ import annotations

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from providers.quote_hub import WATCHLIST  # noqa: E402


def probe(client: httpx.Client, base: str, ticker: str) -> dict:
    try:
        resp = client.get(f"{base}/api/bars?symbol=US:{ticker}&tf=1D")
        if resp.status_code != 200:
            detail = ""
            try:
                detail = resp.json().get("detail", "")
            except Exception:
                detail = resp.text[:60]
            return {"ticker": ticker, "ok": False, "status": resp.status_code, "detail": detail}
        data = resp.json()
        bars = data.get("bars") or []
        return {
            "ticker": ticker,
            "ok": bool(bars),
            "status": 200,
            "bars": len(bars),
            "as_of": data.get("as_of", ""),
            "source": data.get("data_source") or "",
        }
    except Exception as exc:
        return {"ticker": ticker, "ok": False, "status": "ERR", "detail": type(exc).__name__}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbols", nargs="*", help="留空则核对全部观察池")
    parser.add_argument("--base", default="https://fin.wyx-ai.com", help="目标站点")
    parser.add_argument("--timeout", type=float, default=40.0)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()

    targets = [s.upper().removeprefix("US:") for s in args.symbols] or list(WATCHLIST)
    with httpx.Client(timeout=args.timeout, headers={"User-Agent": "VisualizeStock/verify"}) as client:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            rows = list(pool.map(lambda t: probe(client, args.base, t), targets))

    ok = [r for r in rows if r["ok"]]
    bad = [r for r in rows if not r["ok"]]

    print(f"目标 {args.base} · 共 {len(rows)} 只")
    print("标的 | 状态 | K线 | as_of | 来源")
    for r in rows:
        if r["ok"]:
            print(f"{r['ticker']} | OK | {r['bars']} | {r['as_of']} | {r['source']}")
        else:
            print(f"{r['ticker']} | {r['status']} | - | - | {r.get('detail', '')}")

    print(f"\n可用 {len(ok)}/{len(rows)}")
    if bad:
        print("缺失清单: " + " ".join(r["ticker"] for r in bad))
        print("→ 先执行 market-refresh Job 把缺失标的发布进桶，再重跑本脚本。")
        return 1
    print("全部就位，可以切流量。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
