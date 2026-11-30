"""A rate-limited Yahoo run must not blank an ETF's holdings (2026-11-30: 21 ETFs from AIQ to CHIQ came back empty)."""
from scraper import keep_previous_holdings

OLD = {"ARKK": [{"ticker": "TSLA", "name": "Tesla", "weight": 11.2, "price": 400, "perf_1w": 3.0}, {"ticker": "COIN", "name": "Coinbase", "weight": 8.1}],
       "GLD": [], "XBI": [{"ticker": "MRNA", "name": "Moderna", "weight": 2.0}]}


def test_empty_answers_keep_the_previous_stocks_without_stale_prices():
    out, kept = keep_previous_holdings({"ARKK": [], "XBI": [{"ticker": "NEW"}], "GLD": [], "FRESH": []}, OLD)
    assert kept == ["ARKK"]
    assert out["ARKK"] == [{"ticker": "TSLA", "name": "Tesla", "weight": 11.2}, {"ticker": "COIN", "name": "Coinbase", "weight": 8.1}]
    assert out["XBI"] == [{"ticker": "NEW"}]                       # a real answer always wins
    assert out["GLD"] == [] and out["FRESH"] == []                 # nothing to keep


def test_without_a_previous_file_nothing_changes():
    assert keep_previous_holdings({"ARKK": []}, {}) == ({"ARKK": []}, [])
