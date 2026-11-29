import pandas as pd

from scraper import _breadth_from_rows


def _rows(*rows):
    cols = ["close", "change", "high", "low", "SMA50", "SMA200", "price_52_week_high", "price_52_week_low"]
    return pd.DataFrame([dict(zip(cols, r)) for r in rows])


def test_counts_and_percentages():
    df = _rows(
        (10, 2.0, 11, 9, 8, 7, 11, 5),        # up, new high, above both averages
        (10, -1.0, 10.5, 5, 12, 11, 20, 5),   # down, new low, below both
        (10, 0.0, 10, 10, 9, 12, 20, 5),      # unchanged, above 50 / below 200
        (10, 3.0, 10, 9, 9, None, 20, 5),     # recent listing: no 200-day average
    )
    adv_dec, new_hl, s50, s200 = _breadth_from_rows(df)
    assert adv_dec == {"advancing": 2, "declining": 1, "total": 4, "adv_pct": 50.0, "dec_pct": 25.0}
    assert new_hl == {"new_high": 1, "new_low": 1, "total": 2, "nh_pct": 50.0, "nl_pct": 50.0}
    assert s50 == {"above": 3, "below": 1, "total": 4, "above_pct": 75.0, "below_pct": 25.0}
    assert s200 == {"above": 1, "below": 2, "total": 3, "above_pct": 33.3, "below_pct": 66.7}


def test_small_counts_and_zero_new_highs_are_numbers_not_blanks():
    adv_dec, new_hl, _, _ = _breadth_from_rows(_rows((10, 1.0, 10, 9, 9, 9, 20, 5)))
    assert new_hl == {"new_high": 0, "new_low": 0, "total": 0, "nh_pct": None, "nl_pct": None}
    assert adv_dec["advancing"] == 1


def test_empty_frame():
    assert _breadth_from_rows(_rows()) == (None, None, None, None)
