"""A rate-limited Yahoo download must never overwrite good data (2026-11-29: a run published lists without any "A" or "B" stock)."""
import pandas as pd

import earnings_gap_builder as gaps
import stage_analysis_builder as stage
from yf_rounds import fetch_in_rounds


def test_missing_symbols_are_asked_again_after_a_pause():
    calls, waits = [], []

    def fetch(part):
        calls.append(list(part))
        return {s: s.lower() for s in part if len(calls) > 1 or s not in ("A", "B")}   # the first batch refuses A and B once

    got = fetch_in_rounds(["A", "B", "C", "D"], fetch, batch=2, retry_batch=1, waits=(45, 120), sleep=waits.append)
    assert got == {"A": "a", "B": "b", "C": "c", "D": "d"}
    assert calls == [["A", "B"], ["C", "D"], ["A"], ["B"]]                              # only the missing ones, in smaller batches
    assert waits == [45]                                                                # and nothing more once everything has arrived


def test_errors_and_permanent_gaps_do_not_raise():
    waits = []

    def fetch(part):
        if "BAD" in part:
            raise RuntimeError("429")
        return {s: 1 for s in part}

    assert fetch_in_rounds(["X", "BAD"], fetch, batch=1, retry_batch=1, waits=(1, 2), sleep=waits.append) == {"X": 1}
    assert waits == [1, 2]


def _prices(tickers):
    idx = pd.date_range("2024-01-01", periods=400, freq="B")
    frame = pd.DataFrame({t: range(10, 410) for t in tickers}, index=idx, dtype=float)
    return frame, frame * 1000


def test_stage_analysis_refuses_an_incomplete_download(monkeypatch):
    names = [f"T{i}" for i in range(2000)]
    monkeypatch.setattr(stage, "universe", lambda: (names, {}))
    monkeypatch.setattr(stage, "download_prices", lambda t: _prices(names[:1700]))     # 85 % - what the bad run had
    assert stage.build() is None
    monkeypatch.setattr(stage, "download_prices", lambda t: _prices(names[:1950]))
    assert stage.build()["universe"] == 2000


def test_gap_events_of_stocks_without_prices_are_kept():
    prev = {"seasons": [{"key": "q3", "events": [{"t": "AAPL", "cat": "kept text"}, {"t": "MSFT"}]}, {"key": "q2", "events": [{"t": "AAPL"}]}]}
    kept = gaps.carried_events(prev, {"q3": []}, {"AAPL"})
    assert kept == {"q3": [{"t": "AAPL", "cat": "kept text"}]}
    kept["q3"][0]["cat"] = "changed"
    assert prev["seasons"][0]["events"][0]["cat"] == "kept text"                        # a copy
    assert gaps.carried_events({}, {"q3": []}, {"AAPL"}) == {}


def test_a_backlog_of_summaries_is_spread_over_runs_newest_first(monkeypatch):
    monkeypatch.setattr(gaps, "MAX_AI_PER_RUN", 3)
    monkeypatch.setattr(gaps, "headlines", lambda *a: [])
    monkeypatch.setattr(gaps.time, "sleep", lambda s: None)
    monkeypatch.setattr(gaps, "gemini_summaries", lambda batch, heads: {gaps.ekey(e): "written" for e in batch})
    ev = [{"k": "o", "t": f"T{i}", "d": f"2026-11-{10 + i:02d}", "ed": f"2026-11-{10 + i:02d}", "g": 6.0, "cat": "numbers", "src": "data"} for i in range(5)]
    ev.append({"k": "o", "t": "NEW", "d": "2026-10-09", "ed": "2026-10-09", "g": 6.0})     # oldest, never had any text
    gaps.add_catalysts(ev, True)
    assert [e["t"] for e in ev if e["src"] == "ai"] == ["T2", "T3", "T4"]
    assert ev[0]["cat"] == "numbers" and ev[-1]["src"] == "data" and ev[-1]["cat"]
    gaps.add_catalysts(ev, True)                                                          # the next night takes the next ones
    assert sum(e["src"] == "ai" for e in ev) == 6
