"""Reserve shared free-model quota atomically before contacting OpenRouter."""
from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
import os
import time


@lru_cache(maxsize=1)
def client():
    from google.cloud import firestore

    return firestore.Client()


def reserve() -> None:
    from google.cloud import firestore

    db = client()
    ref = db.collection("service_limits").document("openrouter")

    @firestore.transactional
    def take(transaction):
        now = time.time()
        day = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
        data = ref.get(transaction=transaction).to_dict() or {}
        recent = [t for t in data.get("recent", []) if t > now - 60]
        count = data.get("count", 0) if data.get("day") == day else 0
        if len(recent) >= 18 or count >= 900:
            raise RuntimeError("网站共享模型额度已用完，请稍后再试或填入个人临时 Key")
        transaction.set(ref, dict(recent=recent + [now], day=day, count=count + 1))

    take(db.transaction())


def check_site_call(api_key: str, base_url: str, model: str) -> None:
    if os.getenv("SITE_OPENROUTER_KEY") and api_key == os.environ["SITE_OPENROUTER_KEY"]:
        if base_url.rstrip("/") != "https://openrouter.ai/api/v1" or not model.endswith(":free"):
            raise ValueError("站点密钥仅可调用免费模型")
        reserve()
