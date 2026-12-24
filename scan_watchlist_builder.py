"""
scan_watchlist_builder.py — Stocks → Scan Watchlist
=====================================================
A running list of every stock that a momentum scan has caught, sorted into Leading / Mediocre / Lagging by its trend.
The idea and the cut-offs follow the "Liquid Leadership" page of i-manage-risk.github.io/NEL; the code here is our own.

Three scans add stocks (a stock stays on the list until no scan has caught it for EXPIRY_SESSIONS sessions):
  potent     each close: up > 4 %, above the 50-day EMA and at or above the 21-day EMA
  premarket  before the open: gapping up > 4 %  (run by premarket-gapper.yml with --premarket)
  leader     last session of the week: top 10 % by one-month performance
All three need: NASDAQ/NYSE/AMEX stock or ADR, market cap > $100M, dollar volume > $100M, weekly volatility > 3.5 %,
a close more than 0.5 % away from the open (drops pinned takeover stocks) and not Biotechnology. The first two also need
a 10-day average volume > 500K shares.

Bucket:  Leading = price > EMA50 > EMA150;  Lagging = price < EMA50 < EMA150;  anything else Mediocre.
Superliquid: today's price x volume >= $500M.
ATR ext: (close / SMA50 - 1) / (ATR14 / close), the same as the dashboard's Extension.
ATR index: where today's ATR ext sits among the stock's own earlier readings on the same side of the 50-day, -1 .. +1.
Tight: close above EMA9, the last 5 days' high-low range <= 2.5 ATR, today's range under one ATR, and either 3 closes within
  2.5 % or 5 closes within 4 % with true range at most 0.85 x that of the 10 days before.

Output: public/scan_watchlist.json and public/scan_history/<date>.json (+ index.json).
  python scan_watchlist_builder.py                 # after the close
  python scan_watchlist_builder.py --premarket     # before the open
  python scan_watchlist_builder.py --backfill 30   # one-off: rebuild the last 30 sessions from price history
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from bisect import bisect_right, insort
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "public" / "scan_watchlist.json"
HIST = ROOT / "public" / "scan_history"
STOCK_DB = ROOT / "public" / "stock_db.json"
ET = ZoneInfo("America/New_York")

EXCHANGES = ["NASDAQ", "NYSE", "AMEX"]
MIN_CAP = 100e6
MIN_DOLLARS = 100e6
SUPER_DOLLARS = 500e6
MIN_AVG_VOL = 500_000
MIN_CHANGE = 4.0
MIN_GAP = 4.0
MIN_MOVE = 0.005
MIN_WEEKLY_VOL = 3.5
EXPIRY_SESSIONS = 60
KEEP_SNAPSHOTS = 60
MIN_UNIVERSE = 3000


def _f(value):
    """float, or None for anything missing / not finite."""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _r(value, digits=2):
    out = _f(value)
    return None if out is None else round(out, digits)


def yahoo(ticker: str) -> str:
    return ticker.replace(".", "-")


# ── calendar ───────────────────────────────────────────────────────────────
_CAL = None


def is_session(day: date) -> bool:
    global _CAL
    try:
        import exchange_calendars as xcals
        _CAL = _CAL or xcals.get_calendar("XNYS")
        return bool(_CAL.is_session(day.isoformat()))
    except Exception:  # noqa: BLE001 - calendar missing or date out of its range
        return day.weekday() < 5


def is_week_end(day: date) -> bool:
    nxt = day + timedelta(days=1)
    while not is_session(nxt):
        nxt += timedelta(days=1)
    return nxt.isocalendar()[:2] != day.isocalendar()[:2]


def sessions_between(start: date, end: date) -> int:
    """Trading sessions after `start` up to and including `end`."""
    count, day = 0, start
    while day < end:
        day += timedelta(days=1)
        count += is_session(day)
    return count


# ── scans ──────────────────────────────────────────────────────────────────
def eligible(q: dict) -> bool:
    price, open_ = q.get("price"), q.get("open")
    if not price or not open_ or open_ <= 0:
        return False
    if "biotech" in str(q.get("ind") or "").lower():
        return False
    return ((q.get("cap") or 0) > MIN_CAP and (q.get("dollars") or 0) > MIN_DOLLARS
            and abs(price / open_ - 1) > MIN_MOVE + 1e-9 and (q.get("volatility") or 0) > MIN_WEEKLY_VOL)


def _active(q: dict) -> bool:
    return eligible(q) and (q.get("avg_vol") or 0) > MIN_AVG_VOL


def scan_potent(quotes: dict) -> set:
    return {t for t, q in quotes.items() if _active(q) and q.get("ema50") and q.get("ema21")
            and q["price"] > q["ema50"] and q["price"] >= q["ema21"] and (q.get("chg") or 0) > MIN_CHANGE}


def scan_premarket(quotes: dict, today: str) -> set:
    return {t for t, q in quotes.items() if _active(q) and q.get("gap_day") == today and (q.get("gap") or 0) > MIN_GAP}


def scan_leader(quotes: dict) -> set:
    ranked = sorted((t for t, q in quotes.items() if eligible(q) and q.get("m") is not None),
                    key=lambda t: (-quotes[t]["m"], t))
    return set(ranked[:math.ceil(len(ranked) / 10)])


# ── metrics ────────────────────────────────────────────────────────────────
def bucket_of(price, ema50, ema150, dollars) -> str:
    if not all((v or 0) > 0 for v in (price, ema50, ema150, dollars)):
        return "Unclassified"
    if price > ema50 > ema150:
        return "Leading"
    if price < ema50 < ema150:
        return "Lagging"
    return "Mediocre"


def _true_range(high: np.ndarray, low: np.ndarray, close: np.ndarray) -> np.ndarray:
    prev = np.concatenate(([np.nan], close[:-1]))
    return np.fmax(high - low, np.fmax(np.abs(high - prev), np.abs(low - prev)))


def _wilder(values: np.ndarray, n: int = 14) -> np.ndarray:
    out = np.full(len(values), np.nan)
    if len(values) < n:
        return out
    out[n - 1] = values[:n].mean()
    for i in range(n, len(values)):
        out[i] = (out[i - 1] * (n - 1) + values[i]) / n
    return out


def extension_series(high, low, close):
    """(ATR extension, ATR index, readings so far) for every bar. The index ranks |ext| only against EARLIER readings."""
    high, low, close = (np.asarray(a, dtype=float) for a in (high, low, close))
    atr = _wilder(_true_range(high, low, close))
    sma = pd.Series(close).rolling(50).mean().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        ext = (close - sma) / (sma * (atr / close))
    ext[~np.isfinite(ext)] = np.nan
    index = np.full(len(close), np.nan)
    seen = np.zeros(len(close), dtype=int)
    above: list = []
    below: list = []
    count = 0
    for i, value in enumerate(ext):
        if not math.isnan(value):
            side = above if value > 0 else below
            size = abs(value)
            index[i] = 0.0 if size < 1e-12 else math.copysign(bisect_right(side, size) / (len(side) + 1), value)
            if size:
                insort(side, size)
            count += 1
        seen[i] = count
    return ext, index, seen


def is_tight(high, low, close):
    """True / False, or None with less than 18 bars."""
    high, low, close = (np.asarray(a, dtype=float)[-70:] for a in (high, low, close))
    if len(close) < 18:
        return None
    tr = _true_range(high, low, close)
    atr = _wilder(tr)
    if not (atr[-1] > 0 and atr[-2] > 0):
        return None
    ema9 = pd.Series(close).ewm(span=9, adjust=False).mean().iloc[-1]
    if not (close[-1] > ema9 and (high[-5:].max() - low[-5:].min()) / atr[-1] <= 2.5 and (high[-1] - low[-1]) < atr[-2]):
        return False

    def coil(n: int, max_spread: float) -> bool:
        spread = 100 * (close[-n:].max() - close[-n:].min()) / close[-1]
        before = tr[-(n + 10):-n].mean()
        return bool(spread <= max_spread and before > 0 and tr[-n:].mean() / before <= 0.85)

    return coil(3, 2.5) or coil(5, 4.0)


def quote_from_bars(bars: pd.DataFrame, long_emas: bool = True) -> dict | None:
    """The scan fields computed from daily bars (Open/High/Low/Close/Volume), as of the last bar. Used to rebuild past sessions."""
    if len(bars) < 30:
        return None
    c, h, l, o, v = (bars[k] for k in ("Close", "High", "Low", "Open", "Volume"))
    price = float(c.iloc[-1])
    ema = lambda series, span: float(series.ewm(span=span, adjust=False).mean().iloc[-1]) if len(series) else None
    q = {
        "price": price, "open": float(o.iloc[-1]), "high": float(h.iloc[-1]), "low": float(l.iloc[-1]),
        "dollars": price * float(v.iloc[-1]),
        "chg": (price / float(c.iloc[-2]) - 1) * 100,
        "m": (price / float(c.iloc[-22]) - 1) * 100 if len(c) > 21 else None,
        "avg_vol": float(v.tail(10).mean()),
        "avg_dollars": float(c.tail(30).mean() * v.tail(30).mean()),
        "adr": float((h - l).tail(14).mean() / price * 100),
        "volatility": float(((h - l) / l).tail(5).mean() * 100),
        "ema21": ema(c, 21), "ema50": ema(c, 50),
        "ema150": ema(c, 150) if len(c) >= 150 else None,
    }
    if long_emas:
        week = c.groupby(c.index.to_period("W-FRI")).last()
        month = c.groupby(c.index.to_period("M")).last()
        q["ema9d"] = ema(c, 9)
        q["ema9w"] = ema(week, 9) if len(week) >= 9 else None
        q["ema9m"] = ema(month, 9) if len(month) >= 9 else None
    return q


# ── watch list ─────────────────────────────────────────────────────────────
def add_hits(watch: dict, name: str, tickers, day: str) -> None:
    for t in tickers:
        src = watch.setdefault(t, {})
        src[name] = max(src.get(name, ""), day)


def expire(watch: dict, session: date) -> None:
    for t in list(watch):
        last = date.fromisoformat(max(watch[t].values()))
        if last < session and sessions_between(last, session) > EXPIRY_SESSIONS:
            del watch[t]


def make_row(ticker: str, src: dict, info: dict, q: dict | None, extra: dict | None) -> dict:
    extra = extra or {}
    row = {"t": ticker, "ex": info.get("ex"), "co": info.get("co"), "ind": info.get("ind"), "src": dict(sorted(src.items())),
           "cap": _r((info.get("cap") or 0) / 1e9, 3) or None, "b": "Unclassified", "s": False}
    if not q:
        return row
    price, open_ = q.get("price"), q.get("open")
    above = lambda key: None if not (price and q.get(key)) else bool(price > q[key])
    row.update(
        p=_r(price), dv=_r(q.get("dollars"), 0), av=_r(q.get("avg_vol"), 0), adv=_r(q.get("avg_dollars"), 0),
        adr=_r(q.get("adr")), chg=_r(q.get("chg")), intra=_r((price / open_ - 1) * 100) if price and open_ else None,
        m=_r(q.get("m")), e9d=above("ema9d"), e9w=above("ema9w"), e9m=above("ema9m"),
        ext=_r(extra.get("ext")), idx=_r(extra.get("idx")), obs=extra.get("obs"), tight=extra.get("tight"),
        b=bucket_of(price, q.get("ema50"), q.get("ema150"), q.get("dollars")),
        s=bool((q.get("dollars") or 0) >= SUPER_DOLLARS),
    )
    return row


def with_kept(kept: dict, watch: dict, build) -> list:
    """Rows for one rebuilt session. A row already on file keeps its values and only gains catches the rebuild found;
    the other stocks on `watch` are built. Nothing on file drops off."""
    rows = []
    for t in sorted(set(kept) | set(watch)):
        if t not in kept:
            rows.append(build(t))
            continue
        src = {t: dict(kept[t].get("src") or {})}
        for name, day in watch.get(t, {}).items():
            add_hits(src, name, [t], day)
        rows.append({**kept[t], "src": dict(sorted(src[t].items()))})
    return rows


# ── data sources ───────────────────────────────────────────────────────────
def industry_names() -> dict:
    """The dashboard's own (Yahoo-style) industry names, so this page matches the others; TradingView's is the fallback."""
    try:
        return {r["ticker"]: r["industry"] for r in json.loads(STOCK_DB.read_text(encoding="utf-8")) if r.get("industry")}
    except (OSError, ValueError):
        return {}


def _day(stamp) -> str | None:
    value = _f(stamp)
    return None if value is None else datetime.fromtimestamp(value, ET).date().isoformat()


def tradingview_quotes() -> tuple[dict, dict, str]:
    """({ticker: quote}, {ticker: info}, session) from one TradingView call."""
    from tradingview_screener import Query, col
    fields = ["name", "description", "exchange", "industry", "time", "open", "high", "low", "close", "volume", "market_cap_basic",
              "average_volume_10d_calc", "average_volume_30d_calc", "SMA30", "change", "Volatility.W", "Perf.1M", "ADRP",
              "EMA9", "EMA9|1W", "EMA9|1M", "EMA21", "EMA50", "EMA150", "premarket_change", "premarket_time"]
    query = (Query().set_markets("america").select(*fields)
             .where(col("type").isin(["stock", "dr"]), col("typespecs").has_none_of(["preferred"]), col("exchange").isin(EXCHANGES))
             .limit(20_000))
    query.query.pop("filter2", None)
    total, frame = query.get_scanner_data(timeout=40)
    if total != len(frame) or len(frame) < MIN_UNIVERSE:
        raise RuntimeError(f"incomplete TradingView universe ({len(frame)}/{total})")
    names = industry_names()
    quotes, info, days = {}, {}, Counter()
    for r in frame.to_dict("records"):
        t = str(r.get("name") or "")
        if not t or "/" in t:
            continue
        day = _day(r.get("time"))
        price, vol, vol30, sma30 = _f(r.get("close")), _f(r.get("volume")), _f(r.get("average_volume_30d_calc")), _f(r.get("SMA30"))
        tv_industry = r.get("industry") if isinstance(r.get("industry"), str) else None
        info[t] = {"ex": r.get("exchange"), "co": r.get("description"), "ind": names.get(t) or tv_industry,
                   "cap": _f(r.get("market_cap_basic"))}
        quotes[t] = {
            "day": day, "price": price, "open": _f(r.get("open")), "high": _f(r.get("high")), "low": _f(r.get("low")), "volume": vol,
            "cap": info[t]["cap"], "ind": tv_industry,      # the Biotechnology exclusion goes by TradingView's industry
            "dollars": price * vol if price and vol else None,
            "avg_vol": _f(r.get("average_volume_10d_calc")),
            "avg_dollars": sma30 * vol30 if sma30 and vol30 else None,
            "chg": _f(r.get("change")), "volatility": _f(r.get("Volatility.W")), "m": _f(r.get("Perf.1M")), "adr": _f(r.get("ADRP")),
            "ema9d": _f(r.get("EMA9")), "ema9w": _f(r.get("EMA9|1W")), "ema9m": _f(r.get("EMA9|1M")),
            "ema21": _f(r.get("EMA21")), "ema50": _f(r.get("EMA50")), "ema150": _f(r.get("EMA150")),
            "gap": _f(r.get("premarket_change")), "gap_day": _day(r.get("premarket_time")),
        }
        if day:
            days[day] += 1
    if not days:
        raise RuntimeError("TradingView returned no bar dates")
    session = days.most_common(1)[0][0]
    for q in quotes.values():                      # a stock with no trade that session has no price to classify
        if q["day"] != session:
            q["price"] = None
    return quotes, info, session


def download_bars(tickers: list, period: str, batch: int = 100) -> dict:
    """{ticker: DataFrame[Open, High, Low, Close, Volume]} - split-adjusted, not dividend-adjusted (like the dashboard's charts)."""
    import yfinance as yf
    from yf_rounds import fetch_in_rounds

    def one(part: list) -> dict:
        spelled = {yahoo(t): t for t in part}
        raw = yf.download(list(spelled), period=period, interval="1d", auto_adjust=False, actions=False,
                          group_by="ticker", progress=False, threads=True)
        got = {}
        for symbol, t in spelled.items():
            try:
                frame = raw[symbol] if isinstance(raw.columns, pd.MultiIndex) else raw
                frame = frame[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["High", "Low", "Close"])
            except KeyError:
                continue
            if len(frame):
                got[t] = frame
        return got

    return fetch_in_rounds(tickers, one, batch=batch, retry_batch=40, log=logger)


def metrics_at(bars: pd.DataFrame, series, day: str) -> dict:
    """ATR ext / index / tight as of `day`; {} unless the last bar on or before it IS that day."""
    upto = int(bars.index.searchsorted(pd.Timestamp(day), side="right"))
    if not upto or bars.index[upto - 1].date().isoformat() != day:
        return {}
    ext, index, seen = series
    i = upto - 1
    return {"ext": ext[i], "idx": index[i], "obs": int(seen[i]),
            "tight": is_tight(bars["High"].to_numpy()[:upto], bars["Low"].to_numpy()[:upto], bars["Close"].to_numpy()[:upto])}


def with_session_bar(bars: pd.DataFrame, q: dict, day: str) -> pd.DataFrame:
    """Yahoo can be a session behind right after the close: add TradingView's bar for `day` then."""
    if bars.index[-1].date().isoformat() >= day or not all(q.get(k) for k in ("open", "high", "low", "price")):
        return bars
    row = pd.DataFrame([[q["open"], q["high"], q["low"], q["price"], q.get("volume", np.nan)]], columns=bars.columns, index=[pd.Timestamp(day)])
    return pd.concat([bars, row])


def metrics_for(members: list, quotes: dict, day: str) -> dict:
    bars = download_bars(members, "max")
    out = {}
    for t, frame in bars.items():
        frame = with_session_bar(frame, quotes.get(t) or {}, day)
        out[t] = metrics_at(frame, extension_series(frame["High"], frame["Low"], frame["Close"]), day)
    if members and len(out) < 0.9 * len(members):
        logger.warning("::warning::price history for only %d of %d watch-list stocks", len(out), len(members))
    return out


# ── files ──────────────────────────────────────────────────────────────────
def _read(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")


def watch_of(data: dict | None) -> dict:
    return {r["t"]: dict(r.get("src") or {}) for r in (data or {}).get("rows", []) if r.get("src")}


def previous_snapshot(session: str) -> dict | None:
    dates = sorted(p.stem for p in HIST.glob("????-??-??.json") if p.stem < session)
    return _read(HIST / f"{dates[-1]}.json") if dates else None


def save_session(session: str, rows: list) -> None:
    """Write the day's snapshot, prune old ones and refresh the current file. `baseline` = the session the page compares buckets with."""
    before = previous_snapshot(session)
    data = {"generated_at": datetime.now(ET).strftime("%Y-%m-%d %H:%M ET"), "session": session,
            "baseline": before["session"] if before else None,
            "rows": rows}
    _write(HIST / f"{session}.json", data)
    files = sorted(HIST.glob("????-??-??.json"))
    for old in files[:-KEEP_SNAPSHOTS]:
        old.unlink()
    _write(HIST / "index.json", {"dates": [p.stem for p in files[-KEEP_SNAPSHOTS:]]})
    _write(OUT, data)


def _sorted_rows(watch: dict, info: dict, quotes: dict, metrics: dict) -> list:
    rows = []
    for t in sorted(watch):
        q = quotes.get(t)
        rows.append(make_row(t, watch[t], info.get(t, {}), q if q and q.get("price") else None, metrics.get(t)))
    return rows


# ── modes ──────────────────────────────────────────────────────────────────
def run_close() -> int:
    quotes, info, session = tradingview_quotes()
    now = datetime.now(ET)
    if session == now.date().isoformat() and (now.hour, now.minute) < (16, 15):
        logger.warning("Session %s has not closed yet - nothing written", session)
        return 0
    old = _read(OUT)
    day = date.fromisoformat(session)
    watch = watch_of(old)
    add_hits(watch, "potent", scan_potent(quotes), session)
    if is_week_end(day) or not old:
        add_hits(watch, "leader", scan_leader(quotes), session)
    expire(watch, day)
    metrics = metrics_for(sorted(watch), quotes, session)
    rows = _sorted_rows(watch, info, quotes, metrics)
    save_session(session, rows)
    logger.info("%s: %d stocks - %s", session, len(rows), dict(Counter(r["b"] for r in rows)))
    return 0


def run_premarket() -> int:
    old = _read(OUT)
    if not old:
        logger.warning("No scan_watchlist.json yet - the after-close run creates it")
        return 0
    today = datetime.now(ET).date().isoformat()
    quotes, info, session = tradingview_quotes()
    hits = scan_premarket(quotes, today)
    rows = {r["t"]: r for r in old["rows"]}
    new = sorted(hits - set(rows))
    metrics = metrics_for(new, quotes, session) if new else {}
    for t in hits:
        src = dict(rows.get(t, {}).get("src") or {})
        src["premarket"] = today
        if t in rows:
            rows[t] = {**rows[t], "src": dict(sorted(src.items()))}
        else:
            rows[t] = make_row(t, src, info.get(t, {}), quotes[t] if quotes[t].get("price") else None, metrics.get(t))
    old["rows"] = [rows[t] for t in sorted(rows)]
    old["premarket"] = {"date": today, "hits": sorted(hits), "added": new}
    _write(OUT, old)
    logger.info("Pre-market %s: %d gappers, %d new to the list", today, len(hits), len(new))
    return 0


def run_backfill(n: int) -> int:
    """One-off: rebuild the last `n` sessions from price history (potent + leader scans; pre-market gaps cannot be rebuilt).
    Sessions already on file keep their rows: the rebuild only adds to them."""
    quotes_now, info, session = tradingview_quotes()
    universe = sorted(t for t, i in info.items() if (i.get("cap") or 0) > 300e6 and (quotes_now[t].get("avg_vol") or 0) > 200_000)
    logger.info("Backfill: %d candidates", len(universe))
    recent = download_bars(universe, "2y", batch=200)
    if len(recent) < 0.95 * len(universe):
        logger.error("Only %d of %d price histories - not backfilling", len(recent), len(universe))
        return 1
    recent = {t: with_session_bar(f, quotes_now[t], session) for t, f in recent.items()}
    calendar = Counter(d for f in recent.values() for d in f.index[-(n + 5):])
    days = sorted(d for d, c in calendar.items() if c > 0.5 * len(recent) and d <= pd.Timestamp(session))[-n:]
    watch: dict = {}
    watch_on: dict = {}
    for number, stamp in enumerate(days):
        day = stamp.date()
        quotes = {}
        for t, frame in recent.items():
            upto = int(frame.index.searchsorted(stamp, side="right"))
            if upto and frame.index[upto - 1] == stamp:
                q = quote_from_bars(frame.iloc[:upto], long_emas=False)
                if q:
                    quotes[t] = {**q, "cap": info[t]["cap"], "ind": quotes_now[t]["ind"]}
        add_hits(watch, "potent", scan_potent(quotes), day.isoformat())
        if is_week_end(day) or number == 0:
            add_hits(watch, "leader", scan_leader(quotes), day.isoformat())
        watch_on[stamp] = {t: dict(src) for t, src in watch.items()}
        logger.info("%s: %d on the list", day, len(watch))
    members = sorted(watch)
    full = {t: with_session_bar(f, quotes_now.get(t) or {}, session) for t, f in download_bars(members, "max").items()}
    series = {t: extension_series(f["High"], f["Low"], f["Close"]) for t, f in full.items()}
    on_file = {p.stem: _read(p) for p in HIST.glob("????-??-??.json")}
    current = _read(OUT) or {}
    if current.get("session"):
        on_file[current["session"]] = current      # it also holds any pre-market adds made since that close

    def build(t: str) -> dict:
        frame = full.get(t)
        q, extra = None, {}
        if frame is not None:
            upto = int(frame.index.searchsorted(stamp, side="right"))
            if upto and frame.index[upto - 1] == stamp:
                q = quote_from_bars(frame.iloc[:upto])
                extra = metrics_at(frame, series[t], stamp.date().isoformat())
        return make_row(t, watch_on[stamp][t], info.get(t, {}), q, extra)

    for stamp in days:
        day = stamp.date().isoformat()
        kept = {r["t"]: r for r in (on_file.get(day) or {}).get("rows", [])}
        rows = with_kept(kept, watch_on[stamp], build)
        save_session(day, rows)
    if current.get("premarket"):
        _write(OUT, {**_read(OUT), "premarket": current["premarket"]})
    logger.info("Backfilled %d sessions, %d stocks on %s", len(days), len(rows), days[-1].date())
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("--premarket", action="store_true")
    parser.add_argument("--backfill", type=int, metavar="SESSIONS")
    args = parser.parse_args(argv)
    if args.backfill:
        return run_backfill(args.backfill)
    return run_premarket() if args.premarket else run_close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
