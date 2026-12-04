from datetime import datetime
from zoneinfo import ZoneInfo

import morning_digest as md

NOW = datetime(2026, 12, 4, 8, 30, tzinfo=ZoneInfo("America/New_York"))


def _cot(nets, symbol="CL", report="legacy", date="2026-11-24"):
    rows = [[f"d{i}", 100, max(n, 0), max(-n, 0), 0, 0, 0, 0] for i, n in enumerate(nets)]
    return {"report_date": date, "markets": [{"symbol": symbol, "report": report, "rows": rows}]}


def test_cot_flags_crowded_long_and_short_and_skips_middle():
    up = list(range(0, 156))            # current = 3Y high
    assert "crowded long" in md.cot_extremes(_cot(up), NOW)[1]
    assert "crowded short" in md.cot_extremes(_cot(up[::-1]), NOW)[1]
    mid = [0] * 77 + [100] + [50] * 78  # current mid-range
    assert md.cot_extremes(_cot(mid), NOW) == []


def test_cot_names_asset_managers_for_treasuries_and_skips_micros():
    out = md.cot_extremes(_cot(list(range(156)), symbol="ZN", report="tff"), NOW)
    assert "asset managers" in out[1]
    assert md.cot_extremes(_cot(list(range(156)), symbol="MES"), NOW) == []


def test_stale_data_is_skipped():
    assert md.cot_extremes(_cot(list(range(156)), date="2026-10-01"), NOW) == []
    assert md.section_breadth({"rows": [{"date": "2026-11-01", "up_4_pct": 1, "down_4_pct": 1}]}, NOW) == []
    assert md.section_brief({"generated_at": "2026-11-01 15:45 ET", "analysis": {"narrative": "x"}}, NOW) == []


def test_stage_shares_and_change():
    stage = {"as_of": "2026-12-03", "groups": {"All": {"s1": [10, 10], "s2": [40, 50], "s3": [20, 20], "s4": [30, 20]}}}
    out = md.section_stage(stage, NOW)
    assert "Stage 2 50% (+10.0 pts" in out[1] and "Stage 4 20% (-10.0 pts" in out[1]


def test_calendar_keeps_key_releases_only_and_escapes():
    econ = {"events": [
        {"date": "2026-12-04", "time_et": "08:30", "event": "Non Farm Payrolls", "currency": "USD", "forecast": "90", "previous": "165"},
        {"date": "2026-12-04", "time_et": "08:30", "event": "Government Payrolls", "currency": "USD"},
        {"date": "2026-12-04", "time_et": "09:00", "event": "Factory Orders", "currency": "USD"},
        {"date": "2026-12-05", "time_et": "08:30", "event": "CPI", "currency": "USD"}]}
    earn = {"earnings": [{"date": "2026-12-04", "ticker": "A&B", "time_of_day": "BMO", "mkt_cap": 5}]}
    out = md.section_calendar(econ, earn, "2026-12-04")
    text = "\n".join(out)
    assert "Non Farm Payrolls" in text and "Government" not in text and "Factory" not in text and "CPI" not in text
    assert "A&amp;B" in text


def test_messages_split_on_block_boundaries():
    blocks = ["a" * 2000, "b" * 2000, "c" * 100]
    msgs = md.split_messages(blocks)
    assert len(msgs) == 2 and all(len(m) <= md.TELEGRAM_LIMIT for m in msgs) and msgs[1].startswith("b")


def test_digest_builds_from_committed_data():
    msgs = md.build_digest(NOW)
    assert msgs and all(len(m) <= md.TELEGRAM_LIMIT for m in msgs)


# ── step 3 / 4: held news, deferred gaps ─────────────────────────────────────────────────────────────────────────────────────────

def _alert(**kw):
    base = {"headline": "Fed signals pause", "source": "CNBC", "grade": 9, "direction": "bullish", "held": True, "delivered": False,
            "timestamp": "2026-12-04T08:05:00-05:00"}
    base.update(kw)
    return base


def test_only_held_undelivered_alerts_of_today_are_listed():
    news = {"alerts": [_alert(), _alert(headline="sent alone", held=False, delivered=True),
                       _alert(headline="done via digest", delivered=True),
                       _alert(headline="yesterday", timestamp="2026-12-03T08:05:00-05:00")]}
    out = "\n".join(md.section_news(news, "2026-12-04"))
    assert "Fed signals pause" in out and "sent alone" not in out and "done via digest" not in out and "yesterday" not in out


def test_gap_section_lists_biggest_first_and_flags_missing_ai():
    movers = [{"ticker": "AAA", "change": 9.0, "price": 10, "volume": 50_000, "etfs": ["XBI"], "themes": [], "reason": "Beat"},
              {"ticker": "BBB", "change": -15.0, "price": 5, "volume": 90_000, "etfs": ["IBB"], "themes": [], "reason": ""}]
    out = "\n".join(md.section_gaps(movers, "no GEMINI_API_KEY in this run"))
    assert out.index("BBB") < out.index("AAA") and "AI summaries unavailable" in out and md.section_gaps([]) == []


def test_flushing_gaps_records_them_as_sent_and_clears_the_queue(tmp_path, monkeypatch):
    import theme_gap_alerts as tga
    monkeypatch.setattr(md, "PUBLIC", tmp_path)
    state = tga.store_pending({"sent": {}, "alerts": []}, "2026-12-04", "pre",
                              [{"ticker": "AAA", "change": 9.0, "price": 10, "volume": 5, "etfs": ["XBI"], "themes": [], "reason": "x"}], "t")
    movers = tga.pending_movers(state, "2026-12-04")
    assert [m["ticker"] for m in movers] == ["AAA"]
    md._flush_gaps(state, "2026-12-04", movers, NOW)
    saved = __import__("json").loads((tmp_path / "theme_gap_alerts.json").read_text(encoding="utf-8"))
    assert "pending" not in saved and "AAA" in saved["sent"]["2026-12-04"]["pre"]
    assert tga.pending_movers(saved, "2026-12-04") == []


def test_pending_gaps_do_not_double_up_across_runs():
    import theme_gap_alerts as tga
    m = {"ticker": "AAA", "change": 9.0, "price": 10, "volume": 5, "etfs": [], "themes": [], "reason": ""}
    st = tga.store_pending({"sent": {}}, "d", "pre", [m], "t")
    st = tga.store_pending(st, "d", "pre", [m, {**m, "ticker": "BBB"}], "t2")
    assert [x["ticker"] for x in st["pending"]["movers"]] == ["AAA", "BBB"]
