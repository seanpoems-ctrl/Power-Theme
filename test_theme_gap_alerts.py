"""Tests for theme_gap_alerts.py. Run: python -m pytest test_theme_gap_alerts.py"""
import theme_gap_alerts as t

ETF_RS = {"etfs": [{"ticker": "XBI", "fine_theme": "Healthcare & Biotech"}, {"ticker": "SMH", "fine_theme": "Semiconductors"},
                   {"ticker": "SPY", "fine_theme": "Index", "benchmark": True}]}
THEMATIC = {"etf_holdings": {"SMH": [{"ticker": "NVDA"}, {"ticker": "MU"}], "SPY": [{"ticker": "AAPL"}], "ZZZ": [{"ticker": "NOPE"}]}}
SPDR = {"etfs": {"XBI": [{"t": "MRNA"}, {"t": "NVDA"}]}}


def test_universe_skips_benchmark_and_unknown_etfs_and_merges_sources():
    u = t.build_universe(ETF_RS, THEMATIC, SPDR)
    assert set(u) == {"NVDA", "MU", "MRNA"}              # AAPL is held only by a benchmark ETF, NOPE only by an ETF we do not track
    assert u["NVDA"]["etfs"] == ["SMH", "XBI"]
    assert u["NVDA"]["themes"] == ["Healthcare & Biotech", "Semiconductors"]


def _rows():
    return [{"ticker": "NVDA", "change": 9.0, "volume": 50000, "cap": 3e12, "price": 100},
            {"ticker": "MU", "change": -8.0, "volume": 30000, "cap": 1e11, "price": 50},       # exactly the threshold counts, down moves count
            {"ticker": "MRNA", "change": 7.99, "volume": 90000, "cap": 1e10, "price": 20},       # just under
            {"ticker": "AAPL", "change": 12.0, "volume": 9e6, "cap": 3e12, "price": 200},        # not in the universe
            {"ticker": "THIN", "change": 15.0, "volume": 500, "cap": 1e10, "price": 5}]


def test_pick_movers_threshold_direction_volume_and_universe():
    u = t.build_universe(ETF_RS, THEMATIC, SPDR)
    u["THIN"] = {"etfs": ["XBI"], "themes": []}
    got = t.pick_movers(_rows(), u, 8.0, 20000)
    assert [m["ticker"] for m in got] == ["NVDA", "MU"]                                    # largest absolute move first
    assert got[1]["change"] == -8.0 and got[0]["etfs"] == ["SMH", "XBI"]


def test_missing_values_are_skipped_not_crashing():
    u = {"X": {"etfs": ["XBI"], "themes": []}}
    assert t.pick_movers([{"ticker": "X", "change": None, "volume": 1e6, "cap": 1e9}, {"ticker": "X", "change": float("nan"), "volume": 1e6}], u, 8, 0) == []


def test_each_ticker_is_alerted_once_per_session_per_day():
    state = {"sent": {}, "alerts": []}
    first = [{"ticker": "NVDA", "change": 9.0, "volume": 1, "etfs": ["SMH"], "themes": []}]
    assert t.only_new(state, "2026-12-04", "post", first) == first
    t.remember(state, "2026-12-04", "post", first, "2026-12-04 18:00 ET")
    assert t.only_new(state, "2026-12-04", "post", first) == []                              # same day, same session: already told
    assert t.only_new(state, "2026-12-04", "pre", first) == first                            # the other session is separate
    assert t.only_new(state, "2026-12-05", "post", first) == first                           # next day


def test_state_keeps_only_recent_days():
    state = {"sent": {}, "alerts": []}
    m = [{"ticker": "A", "change": 9.0, "volume": 1, "etfs": [], "themes": []}]
    for d in range(1, 12):
        t.remember(state, f"2026-12-{d:02d}", "pre", m, "x")
    assert len(state["sent"]) == t.KEEP_DAYS and "2026-12-01" not in state["sent"]
    assert {a["day"] for a in state["alerts"]} <= set(state["sent"])


def test_message_escapes_html_and_splits_long_lists():
    movers = [{"ticker": f"T{i}", "change": 9.0 + i, "price": 10.0, "volume": 123456, "etfs": ["AAA", "BBB"], "themes": ["Quantitative Factors & Volatility"],
               "reason": "Beat <estimates> & raised guidance. " * 3} for i in range(60)]
    msgs = t.format_messages(movers, "post", "2026-12-04", 8)
    assert len(msgs) > 1 and all(len(m) <= 4096 for m in msgs)
    assert "&amp;" in msgs[0] and "<estimates>" not in msgs[0] and "&lt;estimates&gt;" in msgs[0]
    assert sum(m.count("<b>T") for m in msgs) == 60                                          # no stock lost across the split


def test_down_move_gets_a_red_arrow_and_sign():
    msg = t.format_messages([{"ticker": "MU", "change": -8.4, "price": 50.0, "volume": 2_500_000, "etfs": ["SMH"], "themes": [], "reason": ""}], "pre", "2026-12-04", 8)[0]
    assert "🔴▼" in msg and "-8.4%" in msg and "2.5M" in msg and "Why" not in msg


def test_missing_gemini_key_is_reported_not_silent(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr(t, "GEMINI_ERROR", "")
    assert t.gemini_reasons([{"ticker": "A", "name": "A", "change": 9, "session_label": "After-hours"}], {}) == {}
    assert "GEMINI_API_KEY" in t.GEMINI_ERROR


def test_error_text_never_contains_the_key():
    assert "SECRET123" not in t._short_error(RuntimeError("bad key SECRET123 rejected"), "SECRET123")


def test_resend_flag_exists_and_skips_the_once_per_day_filter():
    import inspect
    src = inspect.getsource(t.main)
    assert "--resend" in src and "movers if args.resend else only_new" in src
