"""Tests for the ETF -> leveraged fund links and the inverse-name fix in leveraged_etf_builder.py (2026-12-05)."""
import leveraged_etf_builder as b


def test_gold_funds_track_the_gold_etfs_but_gold_miner_funds_do_not():
    assert "GLD" in b.etf_tracks("ProShares Ultra Gold")
    assert "GLD" in b.etf_tracks("ProShares UltraShort Gold")
    assert b.etf_tracks("Direxion Daily Gold Miners Index Bull 2X ETF") == ["GDX"]
    assert b.etf_tracks("Direxion Daily Junior Gold Miners Index Bull 2X ETF") == ["GDXJ"]


def test_index_and_sector_funds():
    assert "SOXX" in b.etf_tracks("Direxion Daily Semiconductor Bull 3X ETF")
    assert "QQQ" in b.etf_tracks("ProShares UltraPro Short QQQ")
    assert "SPY" in b.etf_tracks("Direxion Daily S&P 500 Bear 3X ETF")
    assert b.etf_tracks("Direxion Daily S&P Biotech Bull 3X ETF")[0] == "XBI"      # not the S&P 500 funds
    assert b.etf_tracks("Direxion Daily S&P Oil & Gas Exp. & Prod. Bear 2X ETF") == ["XOP"]


def test_single_stock_and_unknown_funds_track_nothing():
    assert b.etf_tracks("Direxion Daily MU Bull 2X ETF") == []
    assert b.etf_tracks("ProShares Ultra VIX Short Term Futures ETF") == []


def test_inverse_funds_that_tradingview_calls_leveraged():
    assert b.fund_direction("ProShares UltraShort Bitcoin ETF", "Leveraged") == "inverse"
    assert b.fund_direction("T-Rex 2X Inverse Bitcoin Daily Target ETF", "Leveraged") == "inverse"
    assert b.fund_direction("ProShares UltraShort Ether ETF", "Leveraged") == "inverse"


def test_long_funds_stay_long():
    assert b.fund_direction("ProShares Ultra Gold", "Leveraged") == "bull"
    assert b.fund_direction("ProShares Ultra VIX Short Term Futures ETF", "Leveraged") == "bull"   # "Short Term" is the futures tenor
    assert b.fund_direction("ProShares Short Dow30", "Inverse") == "inverse"
