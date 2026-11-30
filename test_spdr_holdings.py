"""State Street refused GitHub after 3 of 212 requests (2026-11-29 / 30): ask politely, only for SPDR funds, and never lose a fund's list."""
import json

import spdr_holdings_builder as sp


def test_only_spdr_funds_in_our_universe_are_asked_for():
    ours = ["ARKK", "XBI", "XHB", "QQQ", "SPY", "NEWSPDR"]
    assert sp.candidates(ours, {}) == ["SPY", "XBI", "XHB"]
    assert sp.candidates(ours, {"NEWSPDR": [1]}) == ["NEWSPDR", "SPY", "XBI", "XHB"]    # already in the file counts too
    assert len(sp.SPDR_FUNDS) == len(set(sp.SPDR_FUNDS)) == 34


def test_refused_funds_are_asked_again_one_at_a_time(monkeypatch):
    asked, waits = [], []

    def fetch(etf):
        asked.append(etf)
        return None if etf == "XHB" and asked.count("XHB") < 2 else (etf, "01-Dec-2026", [("AAA", "A", 1.0)])

    monkeypatch.setattr(sp, "fetch_fund", fetch)
    monkeypatch.setattr(sp.time, "sleep", waits.append)
    assert set(sp.read_funds(["SPY", "XHB"])) == {"SPY", "XHB"}
    assert asked == ["SPY", "XHB", "XHB"]
    assert waits == [sp.PAUSE, sp.PAUSE, 60, sp.PAUSE]


def _setup(monkeypatch, tmp_path, previous, readable):
    (tmp_path / "public").mkdir()
    (tmp_path / "public" / "thematic_data.json").write_text(json.dumps({"etf_holdings": {e: [] for e in sp.SPDR_FUNDS}}), encoding="utf-8")
    out = tmp_path / "public" / "spdr_holdings.json"
    if previous is not None:
        out.write_text(json.dumps(previous), encoding="utf-8")
    monkeypatch.setattr(sp, "ROOT", tmp_path)
    monkeypatch.setattr(sp, "OUTPUT_PATH", out)
    monkeypatch.setattr(sp, "read_funds", lambda etfs: {e: (e, "01-Dec-2026", [("NEW", "New Co", 2.0)]) for e in etfs if e in readable})
    monkeypatch.setattr(sp, "lookup", lambda tickers: {t: {"p": 10.0} for t in tickers})


def test_unread_funds_keep_their_list_with_fresh_prices(monkeypatch, tmp_path):
    old = {"as_of": "25-Nov-2026", "etfs": {e: [{"t": "OLD", "n": "Old Co", "wt": 5.0, "p": 1.0}] for e in sp.SPDR_FUNDS}}
    _setup(monkeypatch, tmp_path, old, readable={"XBI", "XHB", "SPY"})              # what the bad runs got
    data = sp.build()
    assert len(data["etfs"]) == 34 and data["etfs"]["XBI"][0]["t"] == "NEW"
    assert data["etfs"]["KRE"] == [{"t": "OLD", "n": "Old Co", "wt": 5.0, "p": 10.0}]     # same list, price refreshed
    assert (data["fund_as_of"]["XBI"], data["fund_as_of"]["KRE"], data["as_of"]) == ("01-Dec-2026", "25-Nov-2026", "01-Dec-2026")


def test_without_a_previous_file_a_mostly_refused_run_writes_nothing(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path, None, readable={"XBI", "XHB", "SPY"})
    assert sp.build() is None


def test_a_healthy_first_run_publishes(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path, None, readable=set(sp.SPDR_FUNDS))
    assert len(sp.build()["etfs"]) == 34
