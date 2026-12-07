from datetime import date, datetime

import weekly_wrap as ww


def _et(*a):
    return datetime(*a, tzinfo=ww.ET)


def test_week_bounds_saturday_sunday_and_friday_before_close():
    want = (date(2026, 11, 30), date(2026, 12, 4))
    assert ww.week_bounds(_et(2026, 12, 5, 19, 0)) == want          # Saturday evening NY = Sunday 8 AM Malaysia
    assert ww.week_bounds(_et(2026, 12, 7, 10, 0)) == want          # Monday
    assert ww.week_bounds(_et(2026, 12, 4, 17, 0)) == want          # Friday after the close
    assert ww.week_bounds(_et(2026, 12, 4, 10, 0)) == (date(2026, 11, 23), date(2026, 11, 27))


def test_week_change_uses_the_last_close_before_the_week():
    closes = [(date(2026, 11, 27), 100.0), (date(2026, 11, 30), 90.0), (date(2026, 12, 4), 110.0), (date(2026, 12, 5), 1.0)]
    last, chg = ww.week_change(closes, date(2026, 11, 30), date(2026, 12, 4))
    assert last == 110.0 and round(chg, 6) == 10.0
    assert ww.week_change(closes[1:], date(2026, 11, 30), date(2026, 12, 4)) is None


def test_theme_stocks_need_liquidity_and_skip_pending_deals():
    uni = {t: {"etfs": ["X"], "themes": ["T"]} for t in ("A", "B", "C")}
    ind = {"industries": {"i": [{"t": "A", "dv": 2e8, "w": 5}, {"t": "B", "dv": 1e6, "w": 50}, {"t": "C", "dv": 3e8, "w": -4}, {"t": "Z", "dv": 9e9, "w": 9}]}}
    assert set(ww.theme_stocks(uni, ind, set())) == {"A", "C"}
    assert set(ww.theme_stocks(uni, ind, {"C"})) == {"A"}
    up, down = ww.top_movers(ww.theme_stocks(uni, ind, set()))
    assert [m["t"] for m in up] == ["A"] and [m["t"] for m in down] == ["C"]


def test_gap_downs_keep_the_largest_drop_per_stock_inside_the_week():
    alerts = {"alerts": [{"ticker": "A", "change": -9, "day": "2026-12-01"}, {"ticker": "A", "change": -15, "day": "2026-12-03"},
                         {"ticker": "A", "change": -30, "day": "2026-11-20"}, {"ticker": "B", "change": 12, "day": "2026-12-02"}]}
    got = ww.gap_downs(alerts, {"A": {}, "B": {}}, date(2026, 11, 30), date(2026, 12, 4))
    assert [(a["ticker"], a["change"]) for a in got] == [("A", -15)]


def test_releases_are_next_weeks_key_us_ones_and_show_malaysia_time():
    econ = {"events": [{"date": "2026-12-09", "time_et": "14:00", "event": "Fed Interest Rate Decision", "currency": "USD"},
                       {"date": "2026-12-09", "time_et": "10:00", "event": "Wholesale Inventories", "currency": "USD"},
                       {"date": "2026-12-04", "time_et": "08:30", "event": "Nonfarm Payrolls", "currency": "USD"}]}
    got = ww.key_releases(econ, date(2026, 12, 7), date(2026, 12, 11))
    assert [e["event"] for e in got] == ["Fed Interest Rate Decision"]
    assert ww.both_times("2026-12-09", "14:00") == "14:00 ET (Thu 03:00 MYT)"
    assert ww.both_times("2026-12-09", "08:30") == "08:30 ET (21:30 MYT)"


def test_ai_line_falls_back_to_the_headline_and_stays_silent_on_no_news():
    news = {"A": ["A beats estimates"]}
    assert ww._line({}, "why", "A", news) == "A beats estimates"
    assert ww._line({"why": {"A": "No clear news found."}}, "why", "A", news) == ""
    assert ww._line({"why": {"A": "Guidance raised."}}, "why", "A", news) == "Guidance raised."


def test_whole_wrap_builds_from_the_repo_files_within_telegram_limits():
    msgs = ww.build_wrap(_et(2026, 12, 5, 19, 0), prices={"SPY": (700.0, -1.2), "^VIX": (20.0, 8.0)},
                         news_fn=lambda t, now: {}, words_fn=lambda *a: {})
    assert msgs and "Weekly wrap" in msgs[0]
    assert all(len(m) <= 4096 for m in msgs)


def test_the_fed_decision_counts_even_though_the_calendar_calls_it_interest_rate():
    assert ww.md.is_key_release("Interest Rate")
    assert not ww.md.is_key_release("Interest Rate on Reserve Balances")
    assert not ww.md.is_key_release("Interest Rate Projection - 1st Yr")
    assert ww.md.is_key_release("Core Inflation Rate MoM") and not ww.md.is_key_release("CPI-W")


def test_filler_headlines_are_dropped():
    assert ww.FILLER.search("Coinbase Stock Price Forecast. Should You Buy COIN?")
    assert not ww.FILLER.search("UiPath Stock Crumbles After Q3 Earnings")
