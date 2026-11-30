from __future__ import annotations
import sys; sys.stdout.reconfigure(encoding="utf-8", errors="replace")
"""
spdr_holdings_builder.py — FULL holdings lists for the State Street (SPDR) ETFs
=============================================================================
Yahoo (what scraper.py stores in thematic_data.json `etf_holdings`) only returns each fund's top ~10 holdings, which are the biggest and
slowest names. State Street publishes every holding of its funds as a daily xlsx, so for the SPDR funds in our ETF universe (XHB, XLK,
XBI, XRT, KRE, XSD …) we can list the whole fund. The other issuers (iShares, Invesco, VanEck, Global X …) have no file we can read, so
those stay at the top 10.

Output: public/spdr_holdings.json
  { generated_at, as_of, etfs: { "XHB": [ {t, n, wt, p, i, d, w, m, ext, dv, adr, cap, ind}, … ] } }
    wt  = weight in the fund (%)            p   = price                      i = intraday % (close vs open)
    d / w / m / m3 / m6 / ytd / y = 1D / 1W / 1M / 3M / 6M / YTD / 1Y %     ext = ATR% multiple from the 50-MA (same formula as everywhere else)
    dv  = avg daily $ volume (10d)          adr = ATR / close x 100          cap = market cap ($)   ind = TradingView industry
  Only US-listed (NASDAQ / NYSE / AMEX) stocks / ADRs with market cap >= $500M (same floor as the stored holdings); everything else
  (cash, futures, foreign lines, small caps) is left out. Rows are sorted by weight.

Consumers: the Theme Leaderboard's "Highest-ADR stocks" panel (App.js, ThemeHighAdrStocks).
Only the SPDR funds are asked for (SPDR_FUNDS), one at a time with a pause, and refused ones again later: asking for all ~210 ETFs in parallel got
GitHub's runners refused after 3 funds (runs of 2026-11-29 / 30).  A fund that still cannot be read keeps its previous holdings (their prices and
returns are refreshed), and the run shows a warning.  With no previous file, fewer than MIN_FUNDS funds writes nothing.
"""
import io
import json
import logging
import math
import os
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import openpyxl          # top level on purpose: until 2026-11-29 the CI runner did not install it, the import sat inside fetch_fund and the crash was hidden
import requests

from yf_rounds import fetch_in_rounds

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent
OUTPUT_PATH = ROOT / "public" / "spdr_holdings.json"
ET = ZoneInfo("America/New_York")
URL = "https://www.ssga.com/library-content/products/fund-data/etfs/us/holdings-daily-us-en-{t}.xlsx"
MIN_CAP = 500e6
MIN_FUNDS = 15            # the SPDR funds in our universe number ~34; without a previous file, refuse to publish a mostly-empty one
UA = {"User-Agent": "Mozilla/5.0"}
PAUSE = 1.5               # seconds between State Street requests
RETRY_WAITS = (60, 150)   # seconds before asking again for the funds that were refused
# The State Street funds in our ETF universe (funds already in the output file count too).  Add a new SPDR ETF of the theme map here.
SPDR_FUNDS = ("DIA GNR GXC KBE KCE KIE KRE SHE SPY XAR XBI XES XHB XHE XHS XLB XLC XLE XLF XLI XLK XLP XLRE XLU XLV XLY XME XOP XPH XRT "
              "XSD XSW XTL XTN").split()


def _num(v):
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _r(v, n=2):
    return None if v is None else round(v, n)


def fetch_fund(etf: str) -> tuple[str, str | None, list[tuple[str, str, float]]] | None:
    """(etf, as_of, [(ticker, name, weight %)]) from State Street's daily file, or None when the fund isn't a SPDR / the file is unreadable."""
    try:
        r = requests.get(URL.format(t=etf.lower()), headers=UA, timeout=15)
        if r.status_code != 200 or r.content[:2] != b"PK":
            logger.warning("%s: refused - HTTP %s, %d bytes, %s", etf, r.status_code, len(r.content), r.headers.get("content-type"))
            return None
        rows = list(openpyxl.load_workbook(io.BytesIO(r.content), data_only=True, read_only=True).active.iter_rows(values_only=True))
    except Exception as exc:    # noqa: BLE001
        logger.warning("%s: %s", etf, exc)
        return None
    as_of = next((str(x[1]).replace("As of", "").strip() for x in rows[:6] if x and x[0] == "Holdings:" and x[1]), None)
    hi = next((i for i, x in enumerate(rows) if x and x[0] == "Name"), None)
    if hi is None:
        logger.warning("%s: the file has no holdings table", etf)
        return None
    head = [str(c or "").strip() for c in rows[hi]]
    try:
        ti, ni, wi = head.index("Ticker"), head.index("Name"), head.index("Weight")
    except ValueError:
        return None
    out = []
    for x in rows[hi + 1:]:
        if not x or len(x) <= max(ti, ni, wi):
            continue
        t, w = str(x[ti] or "").strip().upper(), _num(x[wi])
        if not t or t == "-" or w is None or w <= 0:
            continue
        out.append((t.replace(" ", ""), str(x[ni] or "").strip(), w))
    return (etf, as_of, out) if out else None


def lookup(tickers: list[str]) -> dict[str, dict]:
    """TradingView row per ticker (US exchanges, stock / dr, cap >= MIN_CAP)."""
    from tradingview_screener import Query, col
    out: dict[str, dict] = {}
    for i in range(0, len(tickers), 400):
        chunk = tickers[i:i + 400]
        q = (Query().set_markets("america")
             .select("name", "open", "close", "market_cap_basic", "average_volume_10d_calc", "change", "Perf.W", "Perf.1M", "Perf.3M", "Perf.6M", "Perf.YTD", "Perf.Y", "ATR", "SMA50", "industry")
             .where(col("name").isin(chunk), col("type").isin(["stock", "dr"]), col("exchange").isin(["NASDAQ", "NYSE", "AMEX"]),
                    col("market_cap_basic") >= MIN_CAP)
             .limit(len(chunk) + 100))
        q.query.pop("filter2", None)
        _, df = q.get_scanner_data()
        for _, r in df.iterrows():
            t = str(r["name"])
            if t in out:
                continue
            c, o, cap, vol, atr, sma50 = (_num(r.get(k)) for k in ("close", "open", "market_cap_basic", "average_volume_10d_calc", "ATR", "SMA50"))
            if not c or not cap:
                continue
            out[t] = {
                "p": round(c, 2), "i": _r((c / o - 1) * 100) if o else None, "d": _r(_num(r.get("change"))),
                "w": _r(_num(r.get("Perf.W"))), "m": _r(_num(r.get("Perf.1M"))), "m3": _r(_num(r.get("Perf.3M"))), "m6": _r(_num(r.get("Perf.6M"))),
                "ytd": _r(_num(r.get("Perf.YTD"))), "y": _r(_num(r.get("Perf.Y"))),
                "ext": round(((c / sma50) - 1) / (atr / c), 2) if sma50 and atr and atr > 0 else None,
                "dv": round(c * vol) if vol else None, "adr": _r(atr / c * 100) if atr and atr > 0 else None,
                "cap": round(cap), "ind": str(r.get("industry") or "") or None,
            }
    return out


def candidates(our_etfs, previous: dict) -> list[str]:
    """The funds to ask State Street for: the known SPDR funds and any already in the output file, limited to our ETF universe.  Pure (tested)."""
    return sorted((set(SPDR_FUNDS) | set(previous)) & set(our_etfs))


def read_funds(etfs: list[str]) -> dict:
    """{etf: fetch_fund result} - one at a time with a pause; the ones that fail are asked again after a longer wait."""
    def batch(part: list[str]) -> dict:
        out = {}
        for etf in part:
            fund = fetch_fund(etf)
            if fund:
                out[etf] = fund
            time.sleep(PAUSE)
        return out

    return fetch_in_rounds(etfs, batch, batch=max(len(etfs), 1), retry_batch=max(len(etfs), 1), waits=RETRY_WAITS, sleep=time.sleep, log=logger)


def build() -> dict | None:
    try:
        our_etfs = list(json.loads((ROOT / "public" / "thematic_data.json").read_text(encoding="utf-8")).get("etf_holdings", {}))
    except Exception as exc:    # noqa: BLE001
        logger.error("thematic_data.json unreadable (%s)", exc)
        return None
    try:
        previous = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
    except Exception:           # noqa: BLE001
        previous = {}
    old = previous.get("etfs") or {}
    wanted = candidates(our_etfs, old)
    got = read_funds(wanted)
    logger.info("SPDR funds read: %d of %d", len(got), len(wanted))
    kept = [e for e in wanted if e not in got and old.get(e)]
    if not old and len(got) < MIN_FUNDS:
        logger.error("Only %d funds read (need %d) and no previous file - nothing written", len(got), MIN_FUNDS)
        return None
    if kept:
        logger.warning("Keeping the previous holdings of %d funds: %s", len(kept), kept)
        if os.environ.get("CI"):
            print(f"::warning::State Street gave {len(got)} of {len(wanted)} SPDR funds; {len(kept)} keep their previous holdings", flush=True)
    funds = list(got.values()) + [(e, None, [(h["t"], h.get("n") or "", h["wt"]) for h in old[e]]) for e in kept]
    # TradingView spells class shares BRK.B; State Street too, but Yahoo-style BRK-B can appear - normalise to the dot
    tickers = sorted({t.replace("-", ".") for _, _, rows in funds for t, _, _ in rows})
    tv = lookup(tickers)
    logger.info("TradingView matched %d of %d tickers", len(tv), len(tickers))
    out, dates = {}, {}
    for etf, d, rows in funds:
        held = []
        for t, name, w in rows:
            row = tv.get(t.replace("-", "."))
            if row:
                held.append({"t": t, "n": name, "wt": round(w, 3), **row})
        if held:
            out[etf] = sorted(held, key=lambda h: -h["wt"])
            dates[etf] = d or (previous.get("fund_as_of") or {}).get(etf) or previous.get("as_of")
    if len(out) < min(MIN_FUNDS, len(wanted)):
        logger.error("Only %d funds have usable holdings - leaving the existing file untouched", len(out))
        return None
    now = datetime.now(ET)
    as_of = next((d for _, d, _ in got.values() if d), previous.get("as_of"))
    return {"generated_at": now.strftime("%Y-%m-%d %H:%M ET"), "as_of": as_of, "fund_as_of": dates, "etfs": out}


def main() -> None:
    data = build()
    if not data:
        sys.exit(1)          # visible in the workflow as a ::warning:: (the previous file is kept)
    OUTPUT_PATH.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    logger.info("Wrote %s: %d funds, %d holdings (%.0f KB)", OUTPUT_PATH.name, len(data["etfs"]),
                sum(len(v) for v in data["etfs"].values()), OUTPUT_PATH.stat().st_size / 1024)


if __name__ == "__main__":
    main()
