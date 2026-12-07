"""Weekly wrap -> Telegram, Sunday 8 AM Malaysia time (Sunday 00:00 UTC, i.e. Saturday evening in New York).

Looks BACK at last week and AHEAD to this week (the reader's Sunday view: "last week" / "this week"), from the files the dashboard already produces:

  * indices / VIX / Bitcoin / gold / oil / dollar over the week     Yahoo daily closes (the only market-data download)
  * breadth, stage analysis, COT extremes                           breadth_monitor / stage_analysis / cot_data.json
  * best and worst themes and sectors                               etf_rs.json (1-week returns)
  * biggest weekly movers among stocks held by theme ETFs           industry_stocks.json + the theme-ETF universe
  * gappers of the week (up at the open, down in extended hours)    earnings_gaps.json / theme_gap_alerts.json
  * theme-ETF stocks that reported, and who reports this week       earnings_history / earnings_calendar.json
  * this week's key US releases (New York and Malaysia time)        econ_calendar.json
  * news on the biggest movers and rates / crypto / commodities     Google News; Gemini writes one line each; no article titles or links are shown

Every number is computed here; Gemini only words a short summary and the per-stock lines, and without it the raw headlines are shown.
A section whose data is missing or older than the week is left out. Sent once per week (public/weekly_wrap.json).

    python weekly_wrap.py --dry-run     # print only
    python weekly_wrap.py --force       # send even if this week's wrap already went out
"""
from __future__ import annotations

import sys; sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import argparse
import json
import logging
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import brief_extras as bx
import morning_digest as md
import theme_gap_alerts as tga

logger = logging.getLogger("weekly_wrap")

ET = ZoneInfo("America/New_York")
MYT = ZoneInfo("Asia/Kuala_Lumpur")
STATE_FILE = md.PUBLIC / "weekly_wrap.json"

MIN_DOLLAR_VOL = 100e6          # the same "only liquid names" floor as the dashboard's holdings popups
N_MOVERS = 8
N_GAP_UP, N_GAP_DOWN = 10, 8
N_REPORTED = 12
N_RELEASES = 20
NEWS_DAYS = 7
# quote pages and valuation filler that explain nothing about the week
FILLER = re.compile(r"stock price|price forecast|should you buy|stock forecast|quote|fair value|(over|under)valued|"
                    r"looks (pricey|reasonable|cheap)|better value stock", re.I)
INDEXES = [("SPY", "S&P 500 ETF"), ("QQQ", "Nasdaq 100 ETF"), ("IWM", "Russell 2000 ETF"), ("DIA", "Dow ETF")]
OTHER = [("^VIX", "VIX"), ("TLT", "Long Treasuries ETF"), ("BTC-USD", "Bitcoin"), ("ETH-USD", "Ether"), ("GLD", "Gold ETF"),
         ("SLV", "Silver ETF"), ("CL=F", "Crude oil"), ("DX-Y.NYB", "US Dollar (DXY)")]
# the ground the market briefs cover; each is a Google News query for the week
MACRO_TOPICS = {"Interest rates": "Federal Reserve interest rates Treasury yields", "Crypto": "bitcoin crypto market",
                "Commodities": "oil gold prices commodities", "Dollar and trade": "US dollar tariffs markets"}
SECTORS = {"XLK": "Technology", "XLE": "Energy", "XLV": "Health Care", "XLF": "Financials", "XLI": "Industrials", "XLP": "Staples",
           "XLY": "Discretionary", "XLU": "Utilities", "XLRE": "Real Estate", "XLB": "Materials", "XLC": "Communication"}

_e, _pct = md._e, md._pct


# ── dates ───────────────────────────────────────────────────────────────────────────────────────────────────────────────────────

def week_bounds(now_et: datetime) -> tuple[date, date]:
    """(Monday, Friday) of the last week that has finished trading: the latest Friday on or before today in New York
    (a Friday only counts after the 4 PM close)."""
    d = now_et.date()
    if d.weekday() == 4 and now_et.hour < 16:
        d -= timedelta(days=1)
    friday = d - timedelta(days=(d.weekday() - 4) % 7)
    return friday - timedelta(days=4), friday


def _day(s) -> date | None:
    try:
        return datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _within(s, start: date, end: date) -> bool:
    d = _day(s)
    return d is not None and start <= d <= end


# ── data ────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────

def week_change(closes: list[tuple[date, float]], start: date, end: date) -> tuple[float, float] | None:
    """(last close of the week, % change from the last close before the week). None unless both exist."""
    before = [c for d, c in closes if d < start]
    inside = [c for d, c in closes if start <= d <= end]
    if not before or not inside or not before[-1]:
        return None
    return inside[-1], (inside[-1] / before[-1] - 1) * 100


def fetch_index_week(start: date, end: date) -> dict[str, tuple[float, float]]:
    try:
        import yfinance as yf
        syms = [s for s, _ in INDEXES + OTHER]
        df = yf.download(syms, start=(start - timedelta(days=10)).isoformat(), end=(end + timedelta(days=1)).isoformat(),
                         interval="1d", auto_adjust=False, progress=False)["Close"]
    except Exception as exc:  # noqa: BLE001
        logger.warning("index prices unavailable: %s", exc)
        return {}
    out = {}
    for s in syms:
        if s in df:
            ser = df[s].dropna()
            got = week_change([(i.date(), float(v)) for i, v in ser.items()], start, end)
            if got:
                out[s] = got
    return out


def theme_stocks(universe: dict, industry: dict, hidden: set) -> dict[str, dict]:
    """ticker -> industry_stocks row (+ etfs/themes) for liquid stocks held by theme ETFs, pending cash deals left out."""
    out = {}
    for rows in ((industry or {}).get("industries") or {}).values():
        for r in rows:
            t = r.get("t")
            if t in universe and t not in hidden and (r.get("dv") or 0) >= MIN_DOLLAR_VOL:
                out[t] = {**r, **universe[t]}
    return out


def top_movers(stocks: dict, n: int = N_MOVERS) -> tuple[list[dict], list[dict]]:
    rows = sorted((r for r in stocks.values() if r.get("w") is not None), key=lambda r: -r["w"])
    return [r for r in rows[:n] if r["w"] > 0], [r for r in rows[::-1][:n] if r["w"] < 0]


def gap_ups(gaps: dict, stocks: dict, start: date, end: date, n: int = N_GAP_UP) -> list[dict]:
    events = [e for s in (gaps or {}).get("seasons") or [] for e in s.get("events") or []
              if e.get("t") in stocks and _within(e.get("d"), start, end)]
    return sorted(events, key=lambda e: -(e.get("g") or 0))[:n]


def gap_downs(alerts: dict, stocks: dict, start: date, end: date, n: int = N_GAP_DOWN) -> list[dict]:
    """The week's extended-hours drops the gap alert recorded: one row per stock (its largest)."""
    worst: dict[str, dict] = {}
    for a in (alerts or {}).get("alerts") or []:
        t, chg = a.get("ticker"), a.get("change")
        if t in stocks and chg is not None and chg < 0 and _within(a.get("day"), start, end):
            if t not in worst or chg < worst[t]["change"]:
                worst[t] = a
    return sorted(worst.values(), key=lambda a: a["change"])[:n]


def reported(history: dict, stocks: dict, start: date, end: date, n: int = N_REPORTED) -> list[dict]:
    out = []
    for t, row in ((history or {}).get("tickers") or {}).items():
        if t not in stocks:
            continue
        for ev in row.get("e") or []:
            if _within(ev[0], start, end):
                out.append({"t": t, "date": ev[0], "surprise": ev[2] if len(ev) > 2 else None,
                            "w": stocks[t].get("w"), "cap": stocks[t].get("cap") or 0})
                break
    return sorted(out, key=lambda x: -x["cap"])[:n]


def next_reports(calendar: dict, universe: dict, start: date, end: date) -> list[dict]:
    rows = [x for x in (calendar or {}).get("earnings") or []
            if x.get("ticker") in universe and _within(x.get("date"), start, end)]
    return sorted(rows, key=lambda x: (x["date"], -(x.get("mkt_cap") or 0)))


def key_releases(econ: dict, start: date, end: date) -> list[dict]:
    out, seen = [], set()
    for e in (econ or {}).get("events") or []:
        name = str(e.get("event", "")).lower()
        if (_within(e.get("date"), start, end) and e.get("currency", "USD") == "USD"
                and md.is_key_release(name) and (e["date"], name) not in seen):
            seen.add((e["date"], name))
            out.append(e)
    return sorted(out, key=lambda e: (e["date"], e.get("time_et") or ""))


def both_times(day: str, time_et: str) -> str:
    """'14:00 ET (Thu 03:00 MYT)' - Malaysia time, with the weekday when it falls on another day."""
    try:
        et = datetime.strptime(f"{day} {time_et}", "%Y-%m-%d %H:%M").replace(tzinfo=ET)
    except ValueError:
        return time_et or ""
    my = et.astimezone(MYT)
    prefix = f"{my:%a} " if my.date() != et.date() else ""
    return f"{time_et} ET ({prefix}{my:%H:%M} MYT)"


# ── news + wording ──────────────────────────────────────────────────────────────────────────────────────────────────────────────

def fetch_news(queries: dict[str, str], now: datetime, limit: int = 5) -> dict[str, list[str]]:
    """{key: this week's headlines} for each Google News query (a ticker or a macro topic)."""
    import requests
    cutoff = now - timedelta(days=NEWS_DAYS)
    out: dict[str, list[str]] = {}
    for key, query in queries.items():
        heads: list[str] = []
        try:
            url = f"https://news.google.com/rss/search?q={quote_plus(query)}+when:{NEWS_DAYS}d&hl=en-US&gl=US&ceid=US:en"
            r = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            for item in ElementTree.fromstring(r.content).findall(".//item"):
                try:
                    if parsedate_to_datetime(item.findtext("pubDate", "")) < cutoff:
                        continue
                except Exception:  # noqa: BLE001
                    continue
                title = tga._clean_title((item.findtext("title") or "").strip())
                if title and title not in heads and not FILLER.search(title):
                    heads.append(title)
                if len(heads) >= limit:
                    break
        except Exception as exc:  # noqa: BLE001
            logger.warning("news for %s failed: %s", key, exc)
        out[key] = heads
    return out


def ai_words(facts: str, movers: list[dict], news: dict) -> dict:
    """{"summary": str, "why": {T: str}, "macro": {topic: str}} from Gemini, or {"error": why} (tried twice)."""
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key:
        return {"error": "no GEMINI_API_KEY in this run"}
    def block(k, note=""):
        heads = "\n".join(f"  - {h}" for h in news.get(k, [])) or "  (no headlines found)"
        return f"{k} {note}\n{heads}"
    prompt = (
        "You write the weekly wrap for a US swing trader. Use ONLY the facts and headlines below; never invent a number or an event. "
        "Write in your own words: never copy a headline, name a news outlet or include a link.\n"
        'Reply with JSON only: {"summary": "...", "why": {"TICKER": "..."}, "macro": {"TOPIC": "..."}}\n'
        "summary: 3-4 plain sentences on what mattered last week and what to be alert for this week (the wrap is read on Sunday, so call them last week and this week).\n"
        "why: for each MOVER, one sentence (max 25 words) on why it moved; if the headlines do not explain it, answer exactly: No clear news found.\n"
        "macro: for each TOPIC (use its exact name), 1-2 sentences (max 45 words) on last week's relevant news, consistent with the numbers "
        "in FACTS; if the headlines hold nothing relevant, answer exactly: No clear news found.\n\n"
        f"FACTS\n{facts}\n\nMOVERS\n" + "\n".join(block(m["t"], f"moved {m['w']:+.1f}% last week") for m in movers)
        + "\n\nTOPICS\n" + "\n".join(block(t) for t in MACRO_TOPICS))
    error = ""
    for attempt in (1, 2):
        try:
            from google import genai
            # keep the client in a variable: an inline Client(...) is discarded mid-request and closes itself
            # ("Cannot send a request, as the client has been closed", first two sends on 2026-12-07)
            client = genai.Client(api_key=key)
            resp = client.models.generate_content(
                model="gemini-2.5-flash", contents=prompt, config={"response_mime_type": "application/json"})
            data = tga._json_from(resp.text)
            if data.get("summary"):
                return data
            error = "empty answer"
        except Exception as exc:  # noqa: BLE001
            error = tga._short_error(exc, key)
        logger.warning("Gemini attempt %d failed: %s", attempt, error)
        if attempt == 1:
            time.sleep(30)
    return {"error": error}


def _said(words: dict, kind: str, key: str) -> str:
    """Gemini's line for `key`, or "" - raw article titles are never shown after a ticker."""
    text = str((words.get(kind) or {}).get(key) or "").strip()
    return "" if text.startswith("No clear news") else text


def _short(text: str, n: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1].rsplit(" ", 1)[0] + "…"


# ── sections ────────────────────────────────────────────────────────────────────────────────────────────────────────────────────

def section_market(prices: dict) -> list[str]:
    lines = []
    for s, label in INDEXES + OTHER:
        if s not in prices:
            continue
        last, chg = prices[s]
        good = chg <= 0 if s == "^VIX" else chg >= 0
        lines.append(f"{'🟢' if good else '🔴'} {_e(label)} {last:,.2f} ({chg:+.2f}%)")
    return ["<b>📈 Last week in markets</b>"] + lines if lines else []


def section_breadth(breadth: dict, start: date, end: date) -> list[str]:
    rows = [r for r in (breadth or {}).get("rows") or [] if _day(r.get("date"))]
    week = [r for r in rows if _within(r["date"], start, end)]
    if not week:
        return []
    now = bx.breadth_cycle([r for r in rows if _day(r["date"]) <= end])
    before = bx.breadth_cycle([r for r in rows if _day(r["date"]) < start])
    lines = ["<b>🧭 Breadth</b>"]
    if now:
        was = f" (was {before['strength']:.0f} {_e(before['regime'])})" if before else ""
        lines.append(f"Breadth Cycle {now['strength']:.0f}/100 {_e(now['regime'])}{was} · confirmed {_e(now['confirmed_regime'])}")
    up, dn = sum(r.get("up_4_pct") or 0 for r in week), sum(r.get("down_4_pct") or 0 for r in week)
    lines.append(f"4% movers last week: {up} up / {dn} down over {len(week)} sessions")
    return lines


def section_themes(etf_rs: dict) -> list[str]:
    ranks = [r for r in (etf_rs or {}).get("fine_theme_rankings") or [] if r.get("perf_1w") is not None]
    if not ranks:
        return []
    ranks.sort(key=lambda r: -r["perf_1w"])
    fmt = lambda rows: " · ".join(f"{_e(r['name'])} {_pct(r['perf_1w'])}" for r in rows)  # noqa: E731
    lines = ["<b>🔥 Themes (1 week)</b>", f"Best: {fmt(ranks[:5])}", f"Worst: {fmt(ranks[::-1][:5])}"]
    sectors = sorted(((SECTORS[e["ticker"]], e["perf_1w"]) for e in etf_rs.get("etfs") or []
                      if e.get("ticker") in SECTORS and e.get("perf_1w") is not None), key=lambda x: -x[1])
    if sectors:
        lines.append("<b>Sectors:</b> " + " · ".join(f"{_e(n)} {_pct(v)}" for n, v in sectors))
    return lines


def section_macro(words: dict, mi: dict, now: datetime) -> list[str]:
    """Rates / crypto / commodities / dollar, the ground the market briefs cover: credit and curve readings, then last week's news in the AI's words."""
    lines = []
    fred = (mi or {}).get("fred") or {}
    age = md._age_days((mi or {}).get("generated_at"), now)
    if age is not None and age <= 8:
        bits = []
        if fred.get("hy_oas") is not None:
            bits.append(f"High-yield spread {fred['hy_oas']:.2f}%")
        if fred.get("yield_curve") is not None:
            bits.append(f"10Y-2Y curve {fred['yield_curve']:+.2f}")
        if bits:
            lines.append(" · ".join(bits))
    for topic in MACRO_TOPICS:                       # written summaries only: no article titles or links, even if the AI failed
        text = _said(words, "macro", topic)
        if text:
            lines.append(f"• <b>{_e(topic)}:</b> {_e(_short(text, 300))}")
    return ["<b>🌍 Rates, crypto and commodities</b>"] + lines if lines else []


def section_movers(up: list, down: list, words: dict) -> list[str]:
    if not up and not down:
        return []
    lines = [f"<b>🚀 Last week's biggest movers in theme-ETF stocks</b> (≥ ${MIN_DOLLAR_VOL / 1e6:.0f}M a day)"]
    for m in up + down:
        why = _said(words, "why", m["t"])
        theme = ", ".join(m.get("themes", [])[:1])
        lines.append(f"{'🟢' if m['w'] > 0 else '🔴'} <b>{_e(m['t'])}</b> {m['w']:+.1f}% · {_e(theme)}" + (f"\n   <i>{_e(_short(why, 160))}</i>" if why else ""))
    return lines


def section_gappers(ups: list, downs: list) -> list[str]:
    lines = []
    if ups:
        lines.append("<b>⚡ Gap-ups last week</b> (at the open)")
        for e in ups:
            if str(e.get("cat") or "").startswith("No clear driver"):
                e = {**e, "cat": ""}
            tag = "earnings" if e.get("k") == "e" else "news"
            lines.append(f"• <b>{_e(e['t'])}</b> {e['g']:+.0f}% {_e(e['d'][5:])} ({tag})" + (f" - {_e(_short(e.get('cat'), 130))}" if e.get("cat") else ""))
    if downs:
        lines.append("<b>⚠️ Gap-downs last week</b> (pre-market / after hours)")
        for a in downs:
            reason = str(a.get("reason") or "")
            if reason.startswith(("Headlines:", "No clear news")):
                reason = ""
            lines.append(f"• <b>{_e(a['ticker'])}</b> {a['change']:+.0f}% {_e(a['day'][5:])}" + (f" - {_e(_short(reason, 130))}" if reason else ""))
    return lines


def section_reported(rows: list) -> list[str]:
    if not rows:
        return []
    bits = []
    for r in rows:
        sur = f"EPS {r['surprise']:+.0f}% vs est" if r.get("surprise") is not None else "surprise n/a"
        wk = f", week {r['w']:+.1f}%" if r.get("w") is not None else ""
        bits.append(f"• <b>{_e(r['t'])}</b> {_e(r['date'][5:])}: {sur}{wk}")
    return ["<b>🧾 Earnings reported (theme-ETF stocks)</b>"] + bits


def section_calendar_ahead(releases: list, start: date, end: date) -> list[str]:
    if not releases:
        return []
    lines, last = [f"<b>📅 This week {start:%b %d} - {end:%b %d}: key US releases</b>"], None
    for e in releases[:N_RELEASES]:
        if e["date"] != last:
            last = e["date"]
            lines.append(f"<u>{_day(last):%a %b %d}</u>")
        fc = f" (fcst {e['forecast']})" if e.get("forecast") not in (None, "") else ""
        lines.append(f"• {_e(both_times(e['date'], e.get('time_et', '')))} {_e('Fed interest rate decision (FOMC)' if str(e.get('event', '')).strip().lower() == md.FED_DECISION else e.get('event', ''))}{_e(fc)}")
    if len(releases) > N_RELEASES:
        lines.append(f"<i>+{len(releases) - N_RELEASES} more on the Calendar page</i>")
    return lines


def section_earnings_ahead(rows: list) -> list[str]:
    """Tickers only, one line per day."""
    if not rows:
        return []
    days: dict[str, list[str]] = {}
    for r in rows:
        days.setdefault(r["date"], []).append(f"<b>{_e(r['ticker'])}</b> ({_e(r.get('time_of_day') or '?')})")
    return ["<b>🔎 This week: theme-ETF stocks reporting</b>"] + [f"<u>{_day(d):%a %b %d}</u>: {' · '.join(t)}" for d, t in days.items()]


# ── assembly ────────────────────────────────────────────────────────────────────────────────────────────────────────────────────

def build_wrap(now_et: datetime, prices: dict | None = None, news_fn=fetch_news, words_fn=ai_words, info: dict | None = None) -> list[str]:
    start, end = week_bounds(now_et)
    nstart, nend = start + timedelta(days=7), end + timedelta(days=7)
    etf_rs, thematic = md._read("etf_rs.json"), md._read("thematic_data.json")
    universe = tga.build_universe(etf_rs, thematic, md._read("spdr_holdings.json"))
    industry = md._read("industry_stocks.json") or {}
    fresh = (_day(industry.get("date")) or date.min) >= end          # weekly returns must include the week's last session
    hidden = set(((md._read("pending_deals.json") or {}).get("deals") or {}))
    stocks = theme_stocks(universe, industry, hidden) if fresh else {}
    up, down = top_movers(stocks)
    reports = next_reports(md._read("earnings_calendar.json"), universe, nstart, nend)
    prices = fetch_index_week(start, end) if prices is None else prices

    movers = up + down
    news = news_fn({**{m["t"]: f"{m['t']} stock" for m in movers}, **MACRO_TOPICS}, now_et)
    mi = md._read("market_intelligence.json")

    releases = key_releases(md._read("econ_calendar.json"), nstart, nend)
    market, breadth = section_market(prices), section_breadth(md._read("breadth_monitor.json"), start, end)
    themes = section_themes(etf_rs) if fresh else []
    facts = "\n".join(re.sub(r"<[^>]+>", "", ln) for s in (market, breadth, themes) for ln in s)
    facts += "\nThis week's releases: " + "; ".join(f"{e['date']} {e['event']}" for e in releases[:12])
    words = words_fn(facts, movers, news) if facts.strip() else {}
    if info is not None:
        info["ai_error"] = words.get("error", "")

    summary = str(words.get("summary") or "").strip()
    sections = [
        ["<b>📝 In short</b>", _e(_short(summary, 900))] if summary else [],
        market,
        section_macro(words, mi, now_et),
        breadth,
        md.section_stage(md._read("stage_analysis.json"), now_et),
        md.cot_extremes(md._read("cot_data.json"), now_et),
        themes,
        section_movers(up, down, words),
        section_gappers(gap_ups(md._read("earnings_gaps.json"), stocks, start, end),
                        gap_downs(md._read("theme_gap_alerts.json"), stocks, start, end)),
        section_reported(reported(md._read("earnings_history.json"), stocks, start, end)),
        section_calendar_ahead(releases, nstart, nend),
        section_earnings_ahead(reports),
        [f"<i>AI summary and reasons unavailable ({_e(words['error'])}).</i>"] if words.get("error") else [],
    ]
    blocks = ["\n".join(s) for s in sections if s]
    if not blocks:
        return []
    header = f"🗓️ <b>Weekly wrap - week to {end:%a %b %d}</b>"
    if not fresh:
        header += f"\n<i>Stock figures are older than this week ({_e(industry.get('date'))}), so the stock sections are left out.</i>"
    return md.split_messages([header] + blocks)


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print the wrap, send nothing, change no state")
    ap.add_argument("--force", action="store_true", help="send even if this week's wrap was already sent")
    args = ap.parse_args(argv)

    now_et = datetime.now(ET)
    week = week_bounds(now_et)[1].isoformat()
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        state = {}
    if not args.force and not args.dry_run and state.get("last_sent") == week:
        logger.info("The wrap for the week to %s was already sent - nothing to do", week)
        return 0
    info: dict = {}
    messages = build_wrap(now_et, info=info)
    if not messages:
        logger.warning("Nothing to report (every data file missing or stale)")
        return 1
    if args.dry_run:
        for m in messages:
            print(m, "\n" + "-" * 60)
        return 0
    if not md.send_telegram(messages):
        return 1
    STATE_FILE.write_text(json.dumps({"last_sent": week, "sent_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                                      "messages": len(messages), "ai_error": info.get("ai_error", "")}, indent=1), encoding="utf-8")
    logger.info("Sent %d message(s)", len(messages))
    return 0


if __name__ == "__main__":
    sys.exit(main())
