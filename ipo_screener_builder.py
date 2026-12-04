"""
ipo_screener_builder.py — Stocks → IPOs: shares listed within the last 3 years, with the Stock Screener's filters and columns
=============================================================================================================================
Universe: the Stock Screener's own floors (market cap > $1B, 10-day average volume > 500K, price > $5, NASDAQ / NYSE stocks and ADRs, no
preferreds) with a listing date inside MAX_AGE_YEARS.

Listing date = the EARLIER of TradingView's IPO date and the share's first trading bar, so an up-listing of a share that has traded for years
(or a new US line of an old company) is not "new".  Type "ipo" when TradingView has an IPO date, otherwise "new" (spin-off, demerger, direct or
other new listing); the page shows IPOs and offers the others behind a button.

Performance windows longer than the share has been listed are left blank.

RS: a stock that is also in the Stock Screener carries that table's score and 25-day history; any other is ranked against the same table's
composites, so the two RS columns are comparable.

Sparkline: 6 months of daily closes per stock (every second session, so the file stays small), from Yahoo in one batched download; a stock
Yahoo does not return keeps the sparkline from the previous file.

Output: public/ipo_screener.json.   Run after screener_builder.py:  python ipo_screener_builder.py
"""
from __future__ import annotations

import json
import logging
import math
from bisect import bisect_left
from datetime import date, datetime, timezone
from pathlib import Path

import screener_builder as sb

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent
OUTPUT_PATH = ROOT / "public" / "ipo_screener.json"
SCREENER_PATH = ROOT / "public" / "screener_stocks.json"
SCREENER_RS_PATH = ROOT / "public" / "screener_rs_history.json"
MAX_AGE_YEARS = 3
MIN_ROWS = 20            # fewer than this means the query went wrong: keep the previous file


def years_ago(today: date, years: int) -> date:
    try:
        return today.replace(year=today.year - years)
    except ValueError:                       # 29 February
        return today.replace(year=today.year - years, day=28)


def _day(ts) -> date | None:
    try:
        v = float(ts)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(v, timezone.utc).date() if math.isfinite(v) and v > 0 else None


def listing(ipo_ts, first_bar_ts, today: date, years: int = MAX_AGE_YEARS) -> tuple[str, str] | None:
    """(listing date, "ipo" | "new") for a share listed within `years`, else None.  Pure (tested)."""
    ipo, bar = _day(ipo_ts), _day(first_bar_ts)
    known = [d for d in (ipo, bar) if d]
    if not known or min(known) < years_ago(today, years) or min(known) > today:
        return None
    return min(known).isoformat(), "ipo" if ipo else "new"


def rs_against(composites_sorted: list[float], value: float) -> int:
    """1-99: where `value` would rank among the Stock Screener's composites.  Pure (tested)."""
    n = len(composites_sorted)
    if not n:
        return 50
    return max(1, min(99, round(bisect_left(composites_sorted, value) / n * 98 + 1)))


# TradingView fills 3M / 6M / 1Y for shares younger than the window (measured from the first bar), which would read as a full-window return.
PERF_WINDOW_DAYS = {"perf_1w": 7, "perf_1m": 30, "perf_3m": 91, "perf_6m": 182, "perf_1y": 365}


def blank_short_history(row: dict, today: date) -> dict:
    """Clears every performance figure whose window is longer than the share has been listed.  Pure (tested)."""
    age = (today - date.fromisoformat(row["listed"])).days
    for key, days in PERF_WINDOW_DAYS.items():
        if age < days:
            row[key] = None
    return row


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:                        # noqa: BLE001 — missing / unreadable = start empty
        return {}


def add_rs(rows: list[dict], screener: dict, previous: dict, screener_history: dict, today: str) -> dict:
    """Sets rs_score / rs_histogram on every row and returns the history to keep for the stocks outside the Stock Screener."""
    in_screener = {s["ticker"]: s for s in screener.get("stocks", [])}
    composites = sorted(sb.composite(s) for s in in_screener.values())
    keep: dict[str, list] = {}
    for s in rows:
        t = s["ticker"]
        if t in in_screener and in_screener[t].get("rs_score") is not None:
            s["rs_score"] = in_screener[t]["rs_score"]
            s["rs_histogram"] = in_screener[t].get("rs_histogram") or [s["rs_score"]]
            continue
        s["rs_score"] = rs_against(composites, sb.composite(s))
        days = list(previous.get(t) or screener_history.get(t) or [])
        if not days or days[-1]["date"] != today:
            days.append({"date": today, "rs": s["rs_score"]})
        else:
            days[-1] = {"date": today, "rs": s["rs_score"]}
        keep[t] = days[-25:]
        s["rs_histogram"] = [d["rs"] for d in keep[t]]
    return keep


SPARK_STEP = 2           # keep every 2nd close, counted back from the latest


def sparkline_from_closes(closes) -> list[float]:
    """Daily closes (oldest first, may contain NaN) -> the points the page draws.  Needs >= 5 valid closes, else []. Pure (tested)."""
    vals = [round(float(c), 2) for c in closes if c is not None and math.isfinite(float(c)) and float(c) > 0]
    if len(vals) < 5:
        return []
    return vals[::-1][::SPARK_STEP][::-1]


def fetch_sparklines(tickers: list[str]) -> dict[str, list[float]]:
    """{ticker: sparkline} for every ticker Yahoo returned (never raises)."""
    try:
        import yfinance as yf
        from yf_rounds import fetch_in_rounds
    except Exception as e:                   # noqa: BLE001
        logger.warning("Sparklines skipped (yfinance unavailable): %s", e)
        return {}

    def batch(part: list[str]) -> dict:
        df = yf.download([t.replace(".", "-") for t in part], period="6mo", interval="1d", auto_adjust=True, progress=False, group_by="ticker", threads=True)
        out = {}
        for t in part:
            y = t.replace(".", "-")
            try:
                closes = (df[y]["Close"] if len(part) > 1 else df["Close"]).dropna().tolist()
            except Exception:                # noqa: BLE001 — symbol missing from this batch
                continue
            line = sparkline_from_closes(closes)
            if line:
                out[t] = line
        return out

    return fetch_in_rounds(tickers, batch, batch=150, retry_batch=50, waits=(20,))


def fetch_rows(today: date) -> list[dict]:
    from tradingview_screener import Query, col

    q = (Query().set_markets("america")
         .select(*sb.FIELDS, "ipo_offer_date", "first_bar_time", "Perf.All")
         .where(col("market_cap_basic") > sb.MIN_MKTCAP, col("average_volume_10d_calc") > sb.MIN_AVG_VOL, col("close") > sb.MIN_PRICE,
                col("type").isin(["stock", "dr"]), col("typespecs").has_none_of(["preferred"]), col("exchange").isin(["NASDAQ", "NYSE"]))
         .limit(sb.QUERY_POOL))
    matched, df = q.get_scanner_data()
    if len(df) < matched:
        logger.warning("Only %d of %d candidates returned - raise QUERY_POOL", len(df), matched)
    rows = []
    for _, r in df.iterrows():
        when = listing(r.get("ipo_offer_date"), r.get("first_bar_time"), today)
        if not when:
            continue
        s = sb.stock_row(r)
        if not s:
            continue
        s["listed"], s["listing_type"] = when
        s["perf_since_listing"] = sb._f(r.get("Perf.All"))      # since the first day's opening price, split-adjusted
        rows.append(s)
    return rows


def main() -> None:
    now = datetime.now(sb.ET)
    try:
        rows = fetch_rows(now.date())
    except Exception as e:                   # noqa: BLE001
        logger.error("TradingView query failed: %s - leaving the existing file untouched", e)
        return
    if len(rows) < MIN_ROWS:
        logger.error("Only %d recent listings - leaving the existing file untouched", len(rows))
        return

    history = add_rs(rows, _read(SCREENER_PATH), _read(OUTPUT_PATH).get("rs_history", {}), _read(SCREENER_RS_PATH), now.strftime("%Y-%m-%d"))

    for s in rows:                           # after RS, which is computed the same way as the Stock Screener's
        blank_short_history(s, now.date())

    try:                                     # same takeover flag and leveraged-ETF badges as the Stock Screener
        from deal_filter import pending_deal_tickers
        deals = pending_deal_tickers()
        for s in rows:
            s["pending_deal"], s["deal_note"] = s["ticker"] in deals, deals.get(s["ticker"])
    except Exception as e:                   # noqa: BLE001
        logger.warning("Deal flags skipped (non-fatal): %s", e)
    etfs = sb.fetch_ss_etf_data()
    for s in rows:
        s["ss_etfs"] = [etfs[t] for t in sb.SINGLE_STOCK_ETFS.get(s["ticker"], []) if t in etfs]

    old = {s["ticker"]: s.get("sparkline") for s in _read(OUTPUT_PATH).get("stocks", [])}
    lines = fetch_sparklines([s["ticker"] for s in rows])
    for s in rows:
        s["sparkline"] = lines.get(s["ticker"]) or old.get(s["ticker"]) or []
    logger.info("Sparklines: %d of %d fresh", len(lines), len(rows))

    rows.sort(key=lambda s: -(s["adr_dvol"] or 0))
    payload = {"generated_at": now.strftime("%Y-%m-%d %H:%M ET"), "max_age_years": MAX_AGE_YEARS, "count": len(rows),
               "ipo_count": sum(1 for s in rows if s["listing_type"] == "ipo"), "stocks": rows, "rs_history": history}
    OUTPUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    logger.info("Written %s (%d listings, %d with an IPO date)", OUTPUT_PATH, payload["count"], payload["ipo_count"])


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    main()
