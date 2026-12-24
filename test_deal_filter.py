"""Tests for deal_filter.py (pending cash-takeover detection). Run: python -m pytest test_deal_filter.py"""
import json

import deal_filter
from deal_filter import (_DEAL_RE, _candidates, _search_name, cash_deal_from_headlines, definitive_cash_deal, drop_pending, hide_pending_in,
                         jump_then_pinned, load_registry, pending_deal_tickers, run_then_pinned, save_registry, settled_after_gap,
                         update_registry)


def _base(n=30):
    return [10 + 0.1 * i for i in range(n)]


def test_deal_jump_then_flat_is_detected():
    b = _base()
    c = b + [b[-1] * 1.4, b[-1] * 1.4 * 1.003, b[-1] * 1.4 * 1.001]
    hit = jump_then_pinned(c)
    assert hit and hit["jump_pct"] == 40.0 and hit["sessions_after"] == 2


def test_earnings_gap_that_keeps_moving_is_not():
    b = _base()
    assert jump_then_pinned(b + [b[-1] * 1.2, b[-1] * 1.2 * 1.04, b[-1] * 1.2 * 1.02]) is None


def test_no_jump_and_short_history():
    assert jump_then_pinned(_base()) is None
    assert jump_then_pinned([1, 2, 3]) is None


def test_old_jump_outside_lookback_ignored():
    b = _base(10)
    assert jump_then_pinned(b + [b[-1] * 1.5] + [b[-1] * 1.5] * 130) is None


def test_headline_regex_matches_target_not_buyer():
    assert _DEAL_RE.search("Braze to be acquired by Salesforce for $5.7 billion")
    assert _DEAL_RE.search("ADT agrees to take-private deal at $10 per share in cash")
    assert not _DEAL_RE.search("Salesforce to acquire Braze")


def _row(t, **kw):
    return {"ticker": t, "company": t, "perf_1d": 0.2, "perf_1w": 0, "perf_1m": 0, **kw}


def _reg(deals=(), cleared=()):
    return {"deals": {t: {"note": "n", "since": "2026-11-01"} for t in deals}, "cleared": list(cleared)}


def test_seeds_only_for_never_evaluated_tickers():
    r = update_registry([_row("X")], _reg(), today="2026-11-05")
    assert {"BRZE", "ADT"} <= set(r["deals"])
    r = update_registry([_row("X")], _reg(cleared=["BRZE"]), today="2026-11-05")
    assert "BRZE" not in r["deals"] and "ADT" in r["deals"]


def test_big_move_clears_a_flag_and_it_is_not_reseeded():
    r = update_registry([_row("BRZE", perf_1d=-12.0)], _reg(deals=["BRZE", "ADT"]), today="2026-11-05")
    assert "BRZE" not in r["deals"] and "BRZE" in r["cleared"]
    r2 = update_registry([_row("BRZE")], r, today="2026-11-06")
    assert "BRZE" not in r2["deals"]


def test_a_hand_added_deal_survives_its_own_announcement_jump():
    reg = {"deals": {"LIND": {"note": "n", "since": "2026-11-30", "source": "manual"}}, "cleared": ["BRZE", "ADT"]}
    for day in ("2026-11-30", "2026-12-01", "2026-12-04"):
        assert "LIND" in update_registry([_row("LIND", perf_1d=24.0)], reg, today=day)["deals"]
    later = update_registry([_row("LIND", perf_1d=-9.0)], reg, today="2026-12-05")      # after the grace days a big move is a broken deal again
    assert "LIND" not in later["deals"] and "LIND" in later["cleared"]


def test_flag_persists_and_survives_absence_from_universe():
    r = update_registry([_row("OTHER")], _reg(deals=["ZZZ", "BRZE", "ADT"]), today="2026-11-05")
    assert "ZZZ" in r["deals"]


def test_old_registrations_are_pruned():
    reg = {"deals": {"OLD": {"note": "n", "since": "2024-01-01"}}, "cleared": ["BRZE", "ADT"]}
    assert "OLD" not in update_registry([_row("X")], reg, today="2026-11-05")["deals"]


def test_drop_pending_and_registry_roundtrip(tmp_path):
    p = tmp_path / "pending_deals.json"
    save_registry(_reg(deals=["BRZE"]), p)
    assert json.loads(p.read_text())["deals"]["BRZE"]["note"] == "n"
    assert pending_deal_tickers(p) == {"BRZE": "n"}
    assert load_registry(tmp_path / "missing.json") == {"deals": {}, "cleared": []}
    kept, hidden = drop_pending([{"ticker": "BRZE"}, {"ticker": "AAPL"}], deals={"BRZE": "n"})
    assert [r["ticker"] for r in kept] == ["AAPL"] and hidden == ["BRZE"]
    assert hide_pending_in([{"ticker": "AAPL"}])[1] is not None   # never raises


def test_slow_creep_to_the_offer_over_months_is_still_pinned():
    b = _base(40)
    px = b[-1] * 1.33
    post = [px]
    for i in range(80):                       # 80 quiet sessions, one 1.8% day, drifting ~3% up
        post.append(post[-1] * (1.018 if i == 40 else 1.0004))
    assert jump_then_pinned(b + post)["sessions_after"] == 80


def test_search_name_strips_suffixes():
    assert _search_name("Silence Therapeutics Plc - ADR") == "Silence Therapeutics"
    assert _search_name("Pacira BioSciences, Inc.") == "Pacira BioSciences"
    assert _search_name("Genmab A/S") == "Genmab"


def test_prefilter_uses_3m_and_6m_not_just_1m():
    rows = [_row("PTC", perf_1m=-0.3, perf_3m=30), _row("FLAT", perf_3m=5), _row("MOVING", perf_3m=40, perf_1d=6)]
    assert [r["ticker"] for r in _candidates(rows)] == ["PTC"]
    assert len(_candidates(rows, everything=True)) == 3


def test_all_stock_merger_is_not_a_pinned_cash_deal():
    deal = ["Jay Chaudhry's Zscaler To Be Acquired In Blockbuster $43.9 Billion Deal", "Zscaler withdrew guidance after agreeing to be acquired"]
    stock = ["CrowdStrike to acquire Zscaler in $43.9 billion all-stock deal", "CrowdStrike to Buy Zscaler in $44 Billion Stock Swap"]
    assert cash_deal_from_headlines(deal, stock, "zscaler") is False
    assert cash_deal_from_headlines(deal, [], "zscaler") is True                      # nothing says all-stock yet
    assert cash_deal_from_headlines(deal, ["CrowdStrike to acquire Zscaler in all‑stock deal", "Zscaler all–stock merger"], "zscaler") is False
    assert cash_deal_from_headlines(deal, stock[:1], "zscaler") is True               # one stray headline is not enough
    assert cash_deal_from_headlines(deal, stock + ["Zscaler holders get $50 cash per share"], "zscaler") is True
    assert cash_deal_from_headlines(["Salesforce to acquire Braze"], [], "braze") is False


def test_new_flag_needs_several_quiet_sessions(monkeypatch):
    b = _base()
    jump = b[-1] * 1.2
    monkeypatch.setattr(deal_filter, "has_deal_headline", lambda company, definitive=False: True)
    for after, flagged in ((1, False), (3, True)):
        closes = b + [jump] + [jump * 1.001] * after
        monkeypatch.setattr(deal_filter, "_download_closes", lambda tickers, c=closes: {t: c for t in tickers})
        r = update_registry([_row("NEW", perf_1m=20)], _reg(cleared=["BRZE", "ADT"]), today="2026-11-24")
        assert ("NEW" in r["deals"]) is flagged


# Real closes up to 2026-11-27: INSM (rumour +20.6 %, agreement +14.1 %, 2 quiet sessions) and BILL (leak +12.6 %, then 4 quiet sessions).
INSM = [116.1, 119.49, 120.75, 118.07, 121.16, 122.88, 121.86, 119.8, 144.46, 141.33, 149.09, 170.15, 170.31, 170.44]
BILL = [53.81, 53.74, 54.43, 54.0, 54.48, 57.63, 64.88, 66.01, 64.08, 61.44, 61.61, 61.45, 61.55, 61.73]


def test_split_jump_deals_are_seen_by_the_second_pattern():
    assert jump_then_pinned(INSM) is None and jump_then_pinned(BILL) is None
    assert run_then_pinned(INSM)["sessions_after"] == 2
    assert run_then_pinned(BILL)["sessions_after"] == 4


def test_second_pattern_needs_a_gap_a_run_and_a_tight_tail():
    b = _base()
    assert run_then_pinned(b) is None                                                     # no gap day
    assert run_then_pinned(b + [b[-1] * 1.2, b[-1] * 1.2 * 1.001]) is None                # only 1 quiet session
    assert run_then_pinned(b + [b[-1] * 1.2, b[-1] * 1.23, b[-1] * 1.19]) is None         # still moving
    slow = [10 * 1.03 ** i for i in range(20)]
    assert run_then_pinned(slow + [slow[-1]] * 3) is None                                 # big run but never a 7 % day
    assert run_then_pinned([1, 2, 3]) is None


def test_definitive_headlines_not_rumours():
    insm = ["INSM: Insmed agrees to be acquired by Sanofi for $175 per share in cash", "Sanofi agrees to acquire Insmed in biggest pharma deal since 2023",
            "Sanofi weighs takeover of US drugmaker Insmed, Bloomberg News reports"]
    assert definitive_cash_deal(insm, [], "insmed") is True
    assert definitive_cash_deal(insm[:1], [], "insmed") is False                          # one headline is not enough
    assert definitive_cash_deal(["TPG nears take-private deal for payments group Bill Holdings", "TPG closes in on Bill Holdings buyout - report",
                                 "TPG Eyes Take-Private Deal for BILL Holdings Within Days"], [], "bill") is False
    assert definitive_cash_deal(["TPG to take BILL Holdings private in $6 billion deal", "BILL Agrees to be Acquired by TPG in Partnership with Corpay"], [], "bill") is True
    assert definitive_cash_deal(["Salesforce agrees to acquire Braze", "Salesforce to acquire Braze for $5.7 billion"], [], "salesforce") is False   # the buyer
    assert definitive_cash_deal(["Senate defense bill questions acquisition strategy", "House Spending Bill Challenges Merger"], [], "bill") is False
    allstock = ["Zscaler to be acquired by CrowdStrike in all-stock deal", "Zscaler agrees to be acquired in $44B stock swap"]
    assert definitive_cash_deal(allstock, [], "zscaler") is False


def test_registry_flags_a_split_jump_deal_only_with_agreement_headlines(monkeypatch):
    monkeypatch.setattr(deal_filter, "_download_closes", lambda tickers: {t: INSM for t in tickers})
    for firm, flagged in ((False, False), (True, True)):
        monkeypatch.setattr(deal_filter, "has_deal_headline", lambda company, definitive=False, f=firm: f if definitive else True)
        r = update_registry([_row("INSM", perf_1m=80)], _reg(cleared=["BRZE", "ADT"]), today="2026-11-29")
        assert ("INSM" in r["deals"]) is flagged


def test_named_as_target_wording():
    gfr = ["Strathcona Resources Ltd. Announces Agreement to Acquire Greenfire Resources Ltd.", "Strathcona to Acquire Greenfire in all-cash transaction worth $2.0 billion"]
    assert cash_deal_from_headlines(gfr, [], "greenfire") is True and definitive_cash_deal(gfr, [], "greenfire") is True
    assert definitive_cash_deal(gfr, [], "strathcona") is False                           # the buyer
    assert cash_deal_from_headlines(["Salesforce to acquire Braze"], [], "salesforce") is False


def test_settled_after_a_gap_allows_moves_in_between():
    b = _base()
    gap = b[-1] * 1.18
    wobble = [gap * 0.94, gap * 1.0, gap * 1.07]                                          # ordinary moves after the gap
    flat = [wobble[-1] * (1.001 if i % 2 else 1.0) for i in range(11)]
    c = b + [gap] + wobble + flat
    assert jump_then_pinned(c) is None
    assert settled_after_gap(c)["gap_pct"] == 18.0
    assert settled_after_gap(c[:-6]) is None                                              # not tight for long enough
    assert settled_after_gap(_base(40)) is None                                           # tight but never gapped


def test_the_buyer_of_a_cash_deal_is_not_flagged_as_the_target():
    """SNY (Sanofi) was auto-flagged on 2026-12-01: its headlines about buying Insmed say "per share in cash" and name Sanofi."""
    titles = ["Sanofi to Acquire Insmed for $41bn, or $140 per share in cash", "Sanofi Strikes $41 Billion Deal to Buy U.S. Drugmaker Insmed",
              "Sanofi agrees to acquire Insmed in all-cash deal", "Sanofi inks $41B Insmed buyout for post-Dupixent growth drivers"]
    assert definitive_cash_deal(titles, [], "sanofi") is False
    assert definitive_cash_deal(["Insmed to Be Acquired by Sanofi for $175 Per Share in Cash - TradingView",
                                 "Insmed to Be Acquired by Sanofi for $175 Per Share in $41 Billion Cash Deal"], [], "sanofi") is False   # names the buyer after "by"
    assert definitive_cash_deal(["Insmed to be acquired by Sanofi for $140 per share in cash", "Insmed agrees to be acquired by Sanofi in $41B all-cash deal"], [], "insmed") is True


def test_the_first_check_also_ignores_the_buyers_headlines():
    """BIIB was auto-flagged on 2026-12-08 after a trial-result jump: "Biogen's Apellis buyout ..." matched the takeover wording."""
    assert cash_deal_from_headlines(["'Numbers speak for themselves': Biogen's Apellis buyout fuels best quarter since 2020 - Fierce Pharma"], [], "biogen") is False
    assert cash_deal_from_headlines(["Biogen to acquire Apellis for $41 per share in cash"], [], "biogen") is False
    assert cash_deal_from_headlines(["Apellis to be acquired by Biogen for $41 per share in cash"], [], "apellis") is True
    assert cash_deal_from_headlines(["Insmed's All-Cash Buyout wins FTC clearance"], [], "insmed") is True
    assert cash_deal_from_headlines(["Insmed's Pending Acquisition by Sanofi: $175 per share in cash"], [], "insmed") is True


def test_an_unsolicited_bid_is_not_an_agreed_cash_deal():
    """TU (Telus) was auto-flagged on 2026-12-03 after Quebecor's unsolicited C$31B offer; the board has concerns and a bidding war is expected."""
    titles = ["Quebecor offers $19.45 per share to buy Telus in a $31B deal but the board flags major concerns",
              "Quebecor makes $31B offer to acquire Telus", "Telus sees serious concerns with Quebecor's $31B takeover bid",
              "Bidding war for Telus expected, analysts say, as Quebecor calls out Bell"]
    assert definitive_cash_deal(titles, [], "telus") is False
    assert definitive_cash_deal(["Insmed to be acquired by Sanofi for $175 per share in cash", "Insmed agrees to be acquired in $41B all-cash deal"], [], "insmed") is True
