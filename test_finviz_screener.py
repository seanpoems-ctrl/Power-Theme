import pytest

import finviz_screener as fv


def _html(tickers, total):
    rows = "".join(f'<div role="row" data-row-key="{t}"><div role="gridcell" data-column-id="ticker">X{t}</div></div>' for t in tickers)
    return f'<html><div>{total} Total</div><div role="grid"><div role="row"><div role="columnheader">Ticker</div></div>{rows}</div></html>'


def test_parse_page_reads_the_row_key_not_the_cell_text():
    assert fv.parse_page(_html(["AAPL", "BRK-B"], 2)) == (["AAPL", "BRK-B"], 2)
    assert fv.parse_page(_html([], 0)) == ([], 0)
    assert fv.parse_page("<html><title>Just a moment...</title></html>") == ([], None)


def _fake_pages(monkeypatch, universe, total=None):
    calls = []

    def fetch(query, timeout=30):
        start = int(query.split("&r=")[1])
        calls.append(start)
        return universe[start - 1:start + 19], len(universe) if total is None else total

    monkeypatch.setattr(fv, "_fetch_page", fetch)
    return calls


def test_all_pages_are_read(monkeypatch):
    names = [f"T{i}" for i in range(51)]
    calls = _fake_pages(monkeypatch, names)
    assert fv.screener_tickers("x", pause=0) == names and calls == [1, 21, 41]


def test_no_matches_is_an_empty_list(monkeypatch):
    _fake_pages(monkeypatch, [])
    assert fv.screener_tickers("x", pause=0) == []


def test_dropped_filters_and_short_reads_are_errors(monkeypatch):
    _fake_pages(monkeypatch, [f"T{i}" for i in range(20)], total=3396)
    with pytest.raises(fv.FinvizUnavailable, match="ignored"):
        fv.screener_tickers("x", pause=0)
    _fake_pages(monkeypatch, [f"T{i}" for i in range(5)], total=30)
    with pytest.raises(fv.FinvizUnavailable, match="only 5 of 30"):
        fv.screener_tickers("x", pause=0)


class _Resp:
    def __init__(self, status, text):
        self.status_code, self.text = status, text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def test_relay_first_then_direct_and_unreadable_pages_raise(monkeypatch):
    monkeypatch.setenv("TV_PROXY_URL", "https://relay.example/")
    monkeypatch.delenv("FINVIZ_PROXY_URL", raising=False)
    seen = []

    def get(url, headers=None, timeout=None):
        seen.append(url.split("?")[0])
        return _Resp(403, "") if url.startswith("https://relay.example") else _Resp(200, _html(["AAA"], 1))

    monkeypatch.setattr(fv.requests, "get", get)
    assert fv.screener_tickers("x", pause=0) == ["AAA"]
    assert seen == ["https://relay.example/finviz/screener/stocks", fv.SCREENER_URL]
    monkeypatch.setattr(fv.requests, "get", lambda url, headers=None, timeout=None: _Resp(200, "<title>challenge</title>"))
    with pytest.raises(fv.FinvizUnavailable, match="without a result list"):
        fv.screener_tickers("x", pause=0)
