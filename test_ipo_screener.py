from datetime import date, datetime, timezone

from ipo_screener_builder import add_rs, blank_short_history, listing, rs_against, sparkline_from_closes, years_ago

TODAY = date(2026, 11, 29)


def ts(y, m, d):
    return datetime(y, m, d, tzinfo=timezone.utc).timestamp()


def test_ipo_and_other_new_listings():
    assert listing(ts(2025, 3, 28), ts(2025, 3, 28), TODAY) == ("2025-03-28", "ipo")
    assert listing(float("nan"), ts(2025, 2, 13), TODAY) == ("2025-02-13", "new")        # a spin-off has no IPO date
    assert listing(ts(2024, 2, 26), ts(2024, 3, 27), TODAY) == ("2024-02-26", "ipo")     # the earlier of the two
    assert listing(None, None, TODAY) is None


def test_old_shares_are_not_new():
    assert listing(ts(2026, 8, 17), ts(2023, 10, 11), TODAY) is None      # a later "IPO date" on a share trading for > 3 years
    assert listing(ts(1996, 12, 26), ts(2026, 7, 10), TODAY) is None      # a new US line of a long-listed company
    assert listing(ts(2023, 11, 28), None, TODAY) is None                 # just over three years
    assert listing(ts(2023, 11, 29), None, TODAY) == ("2023-11-29", "ipo")
    assert listing(ts(2027, 1, 5), None, TODAY) is None                   # dated in the future
    assert years_ago(date(2028, 2, 29), 3) == date(2025, 2, 28)


def test_windows_longer_than_the_listing_are_blank():
    row = {"listed": "2026-06-12", "perf_1w": 1.0, "perf_1m": 2.0, "perf_3m": 3.0, "perf_6m": 4.0, "perf_1y": 5.0}
    r = blank_short_history(dict(row), TODAY)                             # 170 days old
    assert (r["perf_1w"], r["perf_1m"], r["perf_3m"], r["perf_6m"], r["perf_1y"]) == (1.0, 2.0, 3.0, None, None)
    assert blank_short_history({**row, "listed": "2024-01-02"}, TODAY)["perf_1y"] == 5.0


def test_rs_ranks_against_the_screener():
    comp = [float(i) for i in range(100)]
    assert rs_against(comp, -5) == 1 and rs_against(comp, 500) == 99 and 49 <= rs_against(comp, 50) <= 51
    assert rs_against([], 3) == 50


def test_screener_stocks_keep_its_numbers_and_others_build_history():
    rows = [{"ticker": "IN", "perf_1m": 1}, {"ticker": "OUT", "perf_1m": 100}]
    screener = {"stocks": [{"ticker": "IN", "rs_score": 77, "rs_histogram": [70, 77], "perf_1m": 1}, {"ticker": "X", "perf_1m": 2}]}
    kept = add_rs(rows, screener, {"OUT": [{"date": "2026-11-27", "rs": 40}]}, {}, "2026-11-29")
    assert (rows[0]["rs_score"], rows[0]["rs_histogram"]) == (77, [70, 77]) and "IN" not in kept
    assert rows[1]["rs_score"] == 99 and rows[1]["rs_histogram"] == [40, 99]
    again = add_rs(rows, screener, kept, {}, "2026-11-29")                 # a second run the same day replaces, never appends
    assert rows[1]["rs_histogram"] == [40, 99] and len(again["OUT"]) == 2


def test_sparkline_keeps_every_second_close_ending_on_the_latest():
    assert sparkline_from_closes([1, 2, 3, 4, 5, 6]) == [2.0, 4.0, 6.0]
    assert sparkline_from_closes([1, 2, 3, 4, 5]) == [1.0, 3.0, 5.0]


def test_sparkline_drops_bad_closes_and_short_series():
    assert sparkline_from_closes([float("nan"), 1, 2, None, 3, 4, 5, 0]) == [1.0, 3.0, 5.0]  # NaN / None / 0 dropped -> 1,2,3,4,5
    assert sparkline_from_closes([1, 2, 3]) == []
