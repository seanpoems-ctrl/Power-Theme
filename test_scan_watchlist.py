from datetime import date

import numpy as np
import pandas as pd

import scan_watchlist_builder as sw


def quote(**over):
    base = {"price": 110.0, "open": 100.0, "cap": 2e9, "dollars": 3e8, "volatility": 5.0, "avg_vol": 2e6,
            "chg": 6.0, "m": 10.0, "ema21": 105.0, "ema50": 100.0, "ind": "Semiconductors"}
    return {**base, **over}


def test_potent_needs_the_move_the_liquidity_and_the_trend():
    quotes = {"OK": quote(), "SMALL_DAY": quote(chg=4.0), "BELOW_50": quote(ema50=120.0), "THIN": quote(dollars=9e7),
              "PINNED": quote(open=109.8), "BIO": quote(ind="Biotechnology"), "CALM": quote(volatility=3.0),
              "FEW_SHARES": quote(avg_vol=400_000)}
    assert sw.scan_potent(quotes) == {"OK"}


def test_premarket_needs_a_gap_dated_today():
    quotes = {"GAP": quote(gap=5.0, gap_day="2026-12-23"), "OLD": quote(gap=9.0, gap_day="2026-12-22"),
              "FLAT": quote(gap=3.0, gap_day="2026-12-23")}
    assert sw.scan_premarket(quotes, "2026-12-23") == {"GAP"}


def test_leader_is_the_top_tenth_by_one_month_and_ignores_share_volume():
    quotes = {f"T{i:02d}": quote(m=float(i), avg_vol=1000) for i in range(20)}
    assert sw.scan_leader(quotes) == {"T19", "T18"}


def test_buckets():
    assert sw.bucket_of(110, 100, 90, 1e8) == "Leading"
    assert sw.bucket_of(80, 90, 100, 1e8) == "Lagging"
    assert sw.bucket_of(95, 100, 90, 1e8) == "Mediocre"
    assert sw.bucket_of(95, 100, None, 1e8) == "Unclassified"


def test_atr_index_uses_only_earlier_readings_on_the_same_side():
    close = 100 * np.cumprod(1 + np.concatenate([np.full(120, 0.002), np.full(30, 0.02)]))
    high, low = close * 1.01, close * 0.99
    ext, index, seen = sw.extension_series(high, low, close)
    assert np.isnan(ext[:49]).all() and not np.isnan(ext[49])
    assert seen[-1] == len(close) - 49
    assert 0 < index[-1] <= 1
    again = sw.extension_series(high[:130], low[:130], close[:130])[1]
    assert np.allclose(index[:130], again, equal_nan=True)         # later bars never change an earlier reading


def test_tight_wants_a_quiet_coil_after_wider_days():
    wide = np.concatenate([np.linspace(80, 100, 30), 100 + 3 * np.sin(np.arange(12))])
    high, low = wide + 3, wide - 3
    calm = np.array([104.0, 104.2, 104.1, 104.3, 104.4])
    c = np.concatenate([wide, calm])
    h = np.concatenate([high, calm + 0.4])
    l = np.concatenate([low, calm - 0.4])
    assert sw.is_tight(h, l, c) is True
    c2, h2, l2 = c.copy(), h.copy(), l.copy()
    h2[-1], l2[-1] = c2[-1] + 15, c2[-1] - 15                     # a wide last day breaks it
    assert sw.is_tight(h2, l2, c2) is False
    assert sw.is_tight(h[:10], l[:10], c[:10]) is None


def test_watch_keeps_the_newest_hit_and_expires_old_ones():
    watch = {}
    sw.add_hits(watch, "potent", ["A", "B"], "2026-09-01")
    sw.add_hits(watch, "leader", ["A"], "2026-12-18")
    sw.expire(watch, date(2026, 12, 22))
    assert watch == {"A": {"potent": "2026-09-01", "leader": "2026-12-18"}}


def test_week_end_and_session_count():
    assert sw.is_week_end(date(2026, 12, 18)) and not sw.is_week_end(date(2026, 12, 17))
    assert sw.is_week_end(date(2026, 12, 31))                      # New Year's Day follows
    assert sw.sessions_between(date(2026, 12, 18), date(2026, 12, 22)) == 2


def test_row():
    q = quote(avg_dollars=2e8, adr=4.0, high=111.0, low=99.0, dollars=6e8, ema150=90.0, ema9d=108.0, ema9w=115.0, ema9m=None)
    row = sw.make_row("A", {"potent": "2026-12-22"}, {"ex": "NYSE", "co": "A Co", "ind": "Steel", "cap": 2.5e9}, q,
                      {"ext": 2.345, "idx": 0.5, "obs": 100, "tight": False})
    assert (row["b"], row["s"], row["intra"], row["cap"]) == ("Leading", True, 10.0, 2.5)
    assert (row["e9d"], row["e9w"], row["e9m"], row["ext"]) == (True, False, None, 2.35)
    gone = sw.make_row("Z", {"potent": "2026-12-01"}, {}, None, None)
    assert gone["b"] == "Unclassified"


def test_session_bar_is_added_only_when_yahoo_is_behind():
    bars = pd.DataFrame([[1, 2, 0.5, 1.5, 10]], columns=["Open", "High", "Low", "Close", "Volume"], index=[pd.Timestamp("2026-12-21")])
    q = {"open": 2, "high": 3, "low": 1.5, "price": 2.5}
    assert len(sw.with_session_bar(bars, q, "2026-12-22")) == 2
    assert len(sw.with_session_bar(bars, q, "2026-12-21")) == 1


def test_a_rebuild_only_adds_to_what_is_on_file():
    kept = {"A": {"t": "A", "p": 1.0, "src": {"potent": "2026-12-01", "premarket": "2026-12-02"}},
            "B": {"t": "B", "p": 2.0, "src": {"leader": "2026-12-04"}}}
    watch = {"A": {"potent": "2026-10-05", "leader": "2026-10-09"}, "C": {"potent": "2026-10-05"}}
    rows = sw.with_kept(kept, watch, lambda t: {"t": t, "src": watch[t]})
    assert [r["t"] for r in rows] == ["A", "B", "C"]
    assert rows[0] == {"t": "A", "p": 1.0, "src": {"leader": "2026-10-09", "potent": "2026-12-01", "premarket": "2026-12-02"}}
    assert rows[1] == kept["B"]
