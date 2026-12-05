from datetime import datetime
from zoneinfo import ZoneInfo

import brief_extras as bx

ET = ZoneInfo("America/New_York")


def at(h, m, day=4):                      # 2026-12-04 is a Friday (EST)
    return datetime(2026, 12, day, h, m, tzinfo=ET)


def test_post_brief_waits_for_the_close():
    assert bx.post_close_ok(at(15, 46), [])[0] is False          # the 04:46 MYT brief that went out 14 minutes early
    assert bx.post_close_ok(at(16, 5), [])[0] is False
    assert bx.post_close_ok(at(16, 15), [])[0] is True
    assert bx.post_close_ok(at(16, 45), [])[0] is True


def test_post_brief_goes_out_once_a_day():
    briefs = [{"phase": "POST", "generated_at": "2026-12-04 16:46 ET"}, {"phase": "PRE", "generated_at": "2026-12-04 06:05 ET"}]
    assert bx.post_close_ok(at(17, 45), briefs)[0] is False
    assert bx.post_close_ok(at(17, 45), [{"phase": "POST", "generated_at": "2026-12-03 16:46 ET"}])[0] is True   # yesterday's doesn't count
    assert bx.post_close_ok(at(17, 45), [{"phase": "PRE", "generated_at": "2026-12-04 06:05 ET"}])[0] is True    # a PRE brief doesn't count


def test_force_and_weekend():
    assert bx.post_close_ok(at(15, 0), [], force=True)[0] is True
    assert bx.post_close_ok(at(17, 0, day=5), [])[0] is False                                                   # Saturday


def _row(date, up4=100, dn4=100, r5=1.0, r10=1.0, uq=100, dq=100, u34=100, d34=100, t=50):
    return {"date": date, "up_4_pct": up4, "down_4_pct": dn4, "ratio_5d": r5, "ratio_10d": r10,
            "up_25_q": uq, "down_25_q": dq, "up_13_34d": u34, "down_13_34d": d34, "t2108": t}


def test_neutral_row_scores_fifty():
    assert round(bx.breadth_score(_row("2026-01-01")), 6) == 50.0


def test_score_follows_the_javascript_rules():
    # ratio 2 -> 100, ratio 0.5 -> 0, share 300/(300+100) -> 75, t2108 passes through
    r = _row("d", up4=300, dn4=100, r5=2.0, r10=0.5, uq=0, dq=0, u34=100, d34=0, t=40)
    assert round(bx.breadth_score(r), 4) == round((75 + 100 + 0 + 50 + 100 + 40) / 6, 4)


def test_phase_rules():
    assert bx.breadth_phase(60, 0) == "Expansion"
    assert bx.breadth_phase(60, -3) == "Distribution"
    assert bx.breadth_phase(50, -1) == "Distribution"
    assert bx.breadth_phase(40, 6) == "Repair"
    assert bx.breadth_phase(30, 1) == "Contraction"


def test_cycle_confirms_after_three_sessions_and_accepts_any_row_order():
    weak = [_row(f"2026-01-{d:02d}", up4=10, dn4=200, r5=0.3, r10=0.3, uq=50, dq=300, u34=50, d34=300, t=15) for d in range(1, 11)]
    strong = [_row(f"2026-01-{d:02d}", up4=300, dn4=50, r5=3, r10=3, uq=300, dq=50, u34=300, d34=50, t=70) for d in range(11, 14)]
    rows = weak + strong
    out = bx.breadth_cycle(list(reversed(rows)))               # newest first, like breadth_monitor.json
    assert out["date"] == "2026-01-13"
    assert out["phase"] == "Expansion" and out["confirmed"] == "Expansion"   # 3 strong sessions in a row -> confirmed
    assert out["days_in_regime"] == 3
    two = bx.breadth_cycle(weak + strong[:2])
    assert two["phase"] == "Expansion" and two["confirmed"] == "Contraction"     # only 2 so far -> still the old regime
    assert bx.breadth_cycle([]) is None


def test_conditions_match_the_daily_brief_card():
    mc = {"signal": "green", "sma50_counts": {"above_pct": 40.9}, "sma200_counts": {"above_pct": 35.8}}
    c = bx.market_conditions(mc)
    assert (c["short_term"]["label"], c["quarterly"]["label"]) == ("Neutral", "Stage 4 Downtrend")
    mc = {"signal": "green", "sma50_counts": {"above_pct": 60}, "sma200_counts": {"above_pct": 70}}
    c = bx.market_conditions(mc)
    assert (c["short_term"]["label"], c["quarterly"]["label"]) == ("Bullish", "Stage 2 Uptrend")
    mc = {"signal": "red", "breadth_50d": 50, "breadth_200d": 50}          # falls back to the S&P figures
    c = bx.market_conditions(mc)
    assert (c["short_term"]["label"], c["quarterly"]["label"]) == ("Bearish", "Transition Zone")
    assert bx.market_conditions(None) is None


def test_message_one_carries_btc_breadth_cycle_and_conditions():
    import market_briefing_engine as eng
    assets = {sym: {"label": lab, "price": 100.0, "change_pct": -1.0} for sym, lab in eng.SNAPSHOT_ASSETS}
    assets["BTC-USD"]["price"] = 91234.5
    pulse = {"assets": assets, "fred": {"hy_oas": 3.0, "yield_curve": 0.5}, "breadth": {"s5fi": 40.0, "mmth": 35.0}}
    regime = {"credit_status": "Complacent", "yc_status": "Normal", "reversal": {"signal_detected": False}}
    situation = {
        "breadth_cycle": bx.breadth_cycle([_row("2026-12-03", t=40)]),
        "conditions": bx.market_conditions({"signal": "green", "sma50_counts": {"above_pct": 40.9}, "sma200_counts": {"above_pct": 35.8}}),
    }
    msgs = eng.build_telegram_messages({"title": "Post-Market Brief: December 04, 2026", "mood": "x", "narrative": "y"},
                                       pulse, regime, "POST", situation)
    first = msgs[0]
    assert "Bitcoin" in first and "91,234.50" in first
    assert "Breadth Cycle" in first and "/100" in first
    assert r"Short\-term" in first and "Quarterly" in first and "Stage 4 Downtrend" in first
    # no unescaped MarkdownV2 specials outside code spans in the new lines
    assert "(" not in first.replace(r"\(", "").replace(r"\)", "").replace("`", "")


def test_vix_colour_is_inverted_and_global_tape_is_not_cut_short():
    import market_briefing_engine as eng
    assets = {sym: {"label": lab, "price": 100.0, "change_pct": 1.0} for sym, lab in eng.SNAPSHOT_ASSETS}
    pulse = {"assets": assets, "fred": {}, "breadth": {}}
    regime = {"credit_status": "x", "yc_status": "x", "reversal": {"signal_detected": False}}
    tape = " ".join(["word"] * 150)                                  # ~750 characters
    msgs = eng.build_telegram_messages({"title": "t", "mood": "m", "narrative": "n", "analysis_para1": tape, "macro_section": "m"},
                                       pulse, regime, "POST")
    lines = msgs[0].splitlines()
    assert next(l for l in lines if "VIX" in l).startswith("🔴")      # VIX up = bad
    assert next(l for l in lines if "S&P 500 ETF" in l).startswith("🟢")
    assert tape in msgs[1].replace("\\", "") and "…" not in msgs[1]
    pulse["assets"]["^VIX"]["change_pct"] = -3.0
    assert next(l for l in eng.build_telegram_messages({"title": "t"}, pulse, regime, "POST")[0].splitlines() if "VIX" in l).startswith("🟢")


def test_long_catalyst_is_not_cut_and_overflow_goes_to_a_third_message():
    """2026-12-05: Mechanical Catalyst ended in '...' at 550 characters."""
    import market_briefing_engine as eng
    assets = {sym: {"label": lab, "price": 100.0, "change_pct": 1.0} for sym, lab in eng.SNAPSHOT_ASSETS}
    pulse = {"assets": assets, "fred": {}, "breadth": {}}
    regime = {"credit_status": "x", "yc_status": "x", "reversal": {"signal_detected": False}}
    cat = " ".join(["catalyst"] * 85)                                  # ~760 characters
    msgs = eng.build_telegram_messages({"title": "t", "mood": "m", "narrative": "n", "macro_section": "m", "analysis_para2": cat},
                                       pulse, regime, "POST")
    assert cat in msgs[1] and "…" not in msgs[1]
    # worst case: every section at its limit plus ticker intel -> split between sections, nothing cut mid-text
    big = " ".join(["word"] * 220)
    a = {"title": "t", "mood": "m", "narrative": "n", "macro_section": big, "analysis_para1": big, "analysis_para2": big,
         "analysis_para3": big, "technical_signal": big,
         "ticker_intel": {"a_grade": [{"ticker": "A", "company": "A", "reason": "r"}] * 2,
                          "c_grade": [{"ticker": "C", "company": "C", "reason": "r"}]}}
    msgs = eng.build_telegram_messages(a, pulse, regime, "POST")
    assert len(msgs) == 3 and all(len(m) <= 4096 for m in msgs)
    assert "Ticker Intel" in msgs[-1] and "Technical Signal" in "".join(msgs)


def test_dashboard_breadth_is_labelled_as_all_stocks_not_the_sp500():
    """2026-12-05: the brief quoted the all-NASDAQ+NYSE 40.6% as 'S&P 500 stocks' next to the real S&P 58.0%."""
    import market_briefing_engine as eng
    text = eng._situation_prompt({"conditions": {"signal": "red", "above_50d_pct": 40.6, "above_200d_pct": 35.4,
                                                 "short_term": {"label": "Bearish", "detail": "d"}, "quarterly": {"label": "Stage 4 Downtrend", "detail": "d"}}})
    assert text.count("ALL NASDAQ + NYSE stocks - not the S&P 500") == 2
    assert "40.6%" in text and "35.4%" in text
