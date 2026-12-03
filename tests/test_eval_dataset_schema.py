import csv
from collections import Counter
from datetime import date
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_expansion_pool():
    pool = json.loads((ROOT / "tests/eval/golden_set_pool_21_40.json").read_text(encoding="utf8"))
    assert [c["case_id"] for c in pool] == [f"case_{i}" for i in range(21, 41)]
    assert len({(c["symbol"], c["start_date"], c["end_date"], c["category"]) for c in pool}) == 20
    for c in pool:
        assert c["query"] and c["expected_behavior"] and c["category"]
        assert c["symbol"] in {"AAPL", "NVDA"}
        with (ROOT / f"data/sample/{c['symbol'].lower()}_daily.csv").open() as f:
            days = [date.fromisoformat(b["time"]) for b in csv.DictReader(f)]
        assert days.index(date.fromisoformat(c["end_date"])) - days.index(date.fromisoformat(c["start_date"])) + 1 == c["lookback"] > 0


def test_golden_windows_match_source_calendar_and_case_contract():
    cases = json.loads((ROOT / "tests/eval/golden_set.json").read_text(encoding="utf-8"))
    fields = {"case_id", "symbol", "start_date", "end_date", "lookback",
              "query", "category", "expected_behavior"}
    assert len(cases) == len({c["case_id"] for c in cases}) == 20
    assert {c["symbol"] for c in cases} == {"NVDA", "AAPL"}
    counts = Counter(c["category"] for c in cases)
    assert counts["edge"] == counts["adversarial"] == 3
    assert set(counts) == {"edge", "adversarial", "rise", "range", "earnings_gap", "breakdown"}
    edge = {c["case_id"]: c for c in cases if c.get("is_edge_case")}
    assert set(edge) == {"edge_too_short_5bars", "edge_flat_sideways", "edge_cross_window_gap"}
    assert edge["edge_too_short_5bars"]["lookback"] == 5
    assert edge["edge_flat_sideways"]["transform"] == "flat_at_first_close"
    for case in cases:
        assert fields <= case.keys()
        assert all(isinstance(case[key], str) and case[key].strip() for key in fields - {"lookback"})
        assert bool(case.get("is_edge_case")) == (case["category"] == "edge")
        with (ROOT / "data/sample" / (case["symbol"].lower() + "_daily.csv")).open() as stream:
            rows = list(csv.DictReader(stream))
        dates = [date.fromisoformat(row["time"]) for row in rows]
        first = dates.index(date.fromisoformat(case["start_date"]))
        last = dates.index(date.fromisoformat(case["end_date"]))
        assert type(case["lookback"]) is int and last - first + 1 == case["lookback"] > 0
        if case["case_id"] == "edge_cross_window_gap":
            assert first > 0 and float(rows[first]["low"]) > float(rows[first - 1]["high"])
