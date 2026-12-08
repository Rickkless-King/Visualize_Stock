"""分钟数据云端分片持久化：验证「写入即上传」与「重启后从云端补回」两条主链路.

用假桶替掉真实对象存储，不产生任何网络请求。
"""

from __future__ import annotations

import json
import time

import storage.tick_store as ts


class _FakeBlob:
    def __init__(self, store: dict[str, str], name: str) -> None:
        self._store = store
        self._name = name

    def download_as_bytes(self) -> bytes:
        if self._name not in self._store:
            raise FileNotFoundError(self._name)
        return self._store[self._name].encode("utf-8")

    def upload_from_string(self, data: str, content_type: str | None = None) -> None:
        self._store[self._name] = data


class _FakeBucket:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def blob(self, name: str) -> _FakeBlob:
        return _FakeBlob(self.store, name)


def _reset_gcs_state() -> None:
    ts._GCS_HYDRATED.clear()
    ts._GCS_BUFFER.clear()
    ts._GCS_LAST_FLUSH = 0.0


def _wait_upload(bucket: _FakeBucket, timeout: float = 3.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if bucket.store:
            return True
        time.sleep(0.02)
    return bool(bucket.store)


def test_record_prices_uploads_hourly_shard(tmp_path, monkeypatch):
    fake = _FakeBucket()
    monkeypatch.setenv("MARKET_BUCKET", "fake-bucket")
    monkeypatch.setattr(ts, "_gcs_bucket", lambda: fake)
    monkeypatch.setattr(ts, "GCS_FLUSH_INTERVAL", 0.0)
    _reset_gcs_state()

    db = tmp_path / "tick.sqlite3"
    now = int(time.time())
    written = ts.record_prices({"NVDA": 100.5}, db_path=db, now=now)
    assert written == 1
    assert _wait_upload(fake), "分钟点应被异步上传到云端分片"

    shard_name, raw = next(iter(fake.store.items()))
    assert shard_name.startswith("ticks/") and shard_name.endswith(".json")
    payload = json.loads(raw)
    assert payload["symbols"]["NVDA"][0]["price"] == 100.5


def test_hydrate_after_container_restart(tmp_path, monkeypatch):
    fake = _FakeBucket()
    monkeypatch.setenv("MARKET_BUCKET", "fake-bucket")
    monkeypatch.setattr(ts, "_gcs_bucket", lambda: fake)
    monkeypatch.setattr(ts, "GCS_FLUSH_INTERVAL", 0.0)
    _reset_gcs_state()

    db = tmp_path / "tick.sqlite3"
    now = int(time.time())
    ts.record_prices({"PLTR": 42.25}, db_path=db, now=now)
    assert _wait_upload(fake)

    # 模拟容器重启：换一个全新的空库（等于新容器里没有本地分钟数据），进程内缓存也清空
    fresh_db = tmp_path / "tick_after_restart.sqlite3"
    _reset_gcs_state()

    series = ts.load_series("US:PLTR", since=now - 3600, db_path=fresh_db)
    assert series, "重启后应能从云端分片补回分钟点"
    assert abs(series[0]["price"] - 42.25) < 1e-6


def test_no_bucket_means_noop(tmp_path, monkeypatch):
    monkeypatch.delenv("MARKET_BUCKET", raising=False)
    monkeypatch.setattr(ts, "_gcs_bucket", lambda: None)
    _reset_gcs_state()

    db = tmp_path / "tick.sqlite3"
    assert ts.record_prices({"NVDA": 1.0}, db_path=db) == 1
    assert ts.load_series("US:NVDA", since=0, db_path=db)

def test_hydrate_fills_older_points_even_when_local_has_newer(tmp_path, monkeypatch):
    """容器重启后 QuoteHub 立刻写入最新点，本地库非空；此时仍必须补回重启前的历史点。"""
    fake = _FakeBucket()
    monkeypatch.setenv("MARKET_BUCKET", "fake-bucket")
    monkeypatch.setattr(ts, "_gcs_bucket", lambda: fake)
    monkeypatch.setattr(ts, "GCS_FLUSH_INTERVAL", 0.0)
    _reset_gcs_state()

    now = int(time.time())
    old = now - 600
    before = tmp_path / "before_restart.sqlite3"
    ts.record_prices({"AAPL": 200.0}, db_path=before, now=old)
    assert _wait_upload(fake)

    # 新容器：全新库，且已经写入了更新的点
    after = tmp_path / "after_restart.sqlite3"
    ts.record_prices({"AAPL": 201.0}, db_path=after, now=now)
    _reset_gcs_state()

    series = ts.load_series("US:AAPL", since=now - 3600, db_path=after)
    prices = {round(p["price"], 2) for p in series}
    assert 201.0 in prices, "本地新点应保留"
    assert 200.0 in prices, "重启前的历史点应被补回"
