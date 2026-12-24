"""
deal_filter.py — spot stocks that are pinned under a pending cash takeover offer
=================================================================================
Stocks like BRZE (Salesforce, $47.50 cash) or ADT (Thrive, $10 cash) jump 30-50 % the day a deal is announced and then
sit within ~1 % of the offer until it closes. They top every momentum sort (1M +79 %) but are not tradeable setups.

TradingView has no "pending acquisition" flag, so the screener builder detects them itself:

  1. PATTERN (daily bars, Yahoo): the latest close-to-close jump of >= 15 % inside the lookback, after which at least MIN_PINNED_SESSIONS sessions
     all moved <= POST_MAX_MOVE and the whole stretch stayed within POST_MAX_BAND.
  2. NEWS (Google News RSS): a recent headline for the company says it is "to be acquired" / "take-private" / "per
     share in cash" ... A quiet gap-up after earnings has no such headline, so it is not flagged. ALL-STOCK mergers are not flagged either.
  1b. SECOND PATH (2026-11-29, INSM / BILL): a leak day and then the announcement split the jump, so no single day reaches 15 %.  A stock that rose
     >= 12 % inside 15 sessions (with one >= 7 % day) and has then traded very tightly for 2+ sessions is flagged when at least two headlines report
     a DEFINITIVE agreement to buy it (not "weighs / nears / in talks").
  3. PERSISTENCE: once flagged, a stock stays flagged (the 14-30 day windows above roll off) until it makes a >= 5 %
     one-day move - a broken deal or a rival bid - or leaves the screener. The caller carries the flag between runs.
  4. SEEDS: MANUAL_DEALS covers deals the pattern cannot see yet (announced yesterday) or news that failed to load. A
     seed is only used for tickers never evaluated before (not in `deals` and not in `cleared`), so a deal that later
     breaks is not re-flagged on the next run.

State lives in public/pending_deals.json ({"deals": {ticker: {note, since, source}}, "cleared": [...]}); the screener
builder updates it, and the other builders (leadership, focus list, pullback, universe, stage, breadth) only read it via
pending_deal_tickers() / drop_pending() to leave these stocks out of their lists.

Everything here is best-effort: any network failure just means no NEW flags this run, never a crash.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# ticker -> note. Only a starting point: see "SEEDS" above.
MANUAL_DEALS: dict[str, str] = {
    "BRZE": "Salesforce, $47.50 cash per share (announced 2026-10-20)",
    "ADT":  "Thrive Holdings, $10.00 cash per share (announced 2026-10-29)",
    "LIND": "Advance, $41.00 cash per share (announced 2026-11-30)",
}

JUMP_MIN = 0.15          # day-over-day gain that marks the announcement
JUMP_LOOKBACK = 120      # sessions to look back for it (deals stay pending for months)
POST_MAX_MOVE = 0.025    # largest daily move allowed after the jump (spreads move on regulatory news)
POST_MAX_BAND = 0.06     # max close / min close since the jump
BREAK_MOVE_PCT = 5.0     # a persisted flag is dropped on a one-day move this big
MIN_PINNED_SESSIONS = 3  # quiet sessions needed AFTER the jump before a new auto flag (ZS was flagged after 1, then kept moving)
BREAK_GRACE_DAYS = 4     # a hand-added deal can be this new and still show its own announcement jump, which is not a break (LIND, added on the day)

# second path: split jump (rumour day + announcement day), confirmed by definitive-agreement headlines
RECENT_MIN_SESSIONS = 2
TIGHT_MAX_MOVE = 0.015
TIGHT_MAX_BAND = 0.035
RUNUP_WINDOW = 15
RUNUP_MIN = 0.12
GAP_MIN = 0.07
MIN_DEFINITIVE_HEADLINES = 2
SETTLED_SESSIONS = 10    # ... or: this long very tight after any >= SETTLED_GAP day in the lookback (MG settled onto its offer after other moves)
SETTLED_GAP = 0.10
NEWS_WINDOW = "180d"     # deals stay pending for months; with 45d, ARX / BWIN / BOW / DSGR / DV had no headline left (2026-11-29)

# Target-side wording only ("to acquire X" would also match the BUYER, so it is deliberately absent).
_DEAL_RE = re.compile(
    r"to be (?:acquired|bought|purchased|taken private)|agrees? to be acquired|agreed to be acquired|"
    r"take[- ]private|go(?:ing)? private|per share in cash|in cash per share|cash per share|all[- ]cash (?:deal|offer|transaction)|"
    r"buyout|definitive (?:merger )?agreement to be|to be acquired by|take-?over bid|tender offer",
    re.IGNORECASE,
)

# An ALL-STOCK merger is not a pinned cash takeover: the target keeps moving with the buyer's shares and stays tradeable (CrowdStrike / Zscaler,
# announced 2026-11-23). Such a stock must not be hidden.
_STOCK_DEAL_RE = re.compile(r"all[- ]stock|stock[- ]swap|stock[- ]for[- ]stock|\bstock deal\b|share[- ]exchange|in an? stock (?:transaction|deal)", re.IGNORECASE)
_CASH_TERM_RE = re.compile(r"per share in cash|in cash per share|cash per share|all[- ]cash|in cash\b|cash[- ]and[- ]stock|cash deal", re.IGNORECASE)


def cash_deal_from_headlines(deal_titles: list[str], stock_titles: list[str], company_word: str) -> bool:
    """Pure (tested). `deal_titles`: results of the takeover search; `stock_titles`: results of the all-stock search. True when a target-side takeover
    headline names the company AND the deal is not clearly all-stock (two or more all-stock headlines and no cash terms anywhere)."""
    w = company_word.lower()
    plain = lambda t: re.sub("[‐-―]", "-", t)          # headlines often use non-breaking / en dashes ("all‑stock")
    deal_titles, stock_titles = [plain(t) for t in deal_titles], [plain(t) for t in stock_titles]
    buyer = _as_buyer_re(w)
    mine = [t for t in deal_titles if w in t.lower() and not buyer.search(t)]        # a buyer's headlines carry the TARGET's cash wording
    if not any(_DEAL_RE.search(t) or _as_target_re(w).search(t) for t in mine):
        return False
    everything = mine + [t for t in stock_titles if w in t.lower()]
    all_stock = sum(1 for t in everything if _STOCK_DEAL_RE.search(t)) >= 2 and not any(_CASH_TERM_RE.search(t) for t in everything)
    return not all_stock


def jump_then_pinned(closes: list[float]) -> Optional[dict]:
    """closes: daily closes, oldest -> newest. Returns {"jump_pct", "sessions_after"} when the latest big jump in the
    window is followed only by tiny moves, else None. Pure function (tested)."""
    c = [float(x) for x in closes if x is not None and float(x) > 0]
    if len(c) < 6:
        return None
    rets = [c[i] / c[i - 1] - 1 for i in range(1, len(c))]   # rets[i-1] = move into c[i]
    start = max(1, len(c) - JUMP_LOOKBACK)
    jump_idx = None
    for i in range(len(c) - 1, start - 1, -1):               # latest jump first
        if rets[i - 1] >= JUMP_MIN:
            jump_idx = i
            break
    if jump_idx is None:
        return None
    post = c[jump_idx:]
    if any(abs(post[k] / post[k - 1] - 1) > POST_MAX_MOVE for k in range(1, len(post))):
        return None
    if max(post) / min(post) - 1 > POST_MAX_BAND:
        return None
    return {"jump_pct": round(rets[jump_idx - 1] * 100, 1), "sessions_after": len(post) - 1}


def run_then_pinned(closes: list[float]) -> Optional[dict]:
    """The second price pattern: a very tight tail (>= RECENT_MIN_SESSIONS) reached by a run of >= RUNUP_MIN within RUNUP_WINDOW sessions that holds
    at least one >= GAP_MIN day. Returns {"runup_pct", "sessions_after"} or None. Pure function (tested)."""
    c = [float(x) for x in closes if x is not None and float(x) > 0]
    if len(c) < 6:
        return None
    start = len(c) - 1                                        # first index of the tight tail
    while start > 0 and abs(c[start] / c[start - 1] - 1) <= TIGHT_MAX_MOVE and max(c[start - 1:]) / min(c[start - 1:]) - 1 <= TIGHT_MAX_BAND:
        start -= 1
    sessions = len(c) - 1 - start
    if sessions < RECENT_MIN_SESSIONS or start == 0:
        return None
    window = c[max(0, start - RUNUP_WINDOW):start + 1]
    runup = c[start] / min(window) - 1
    gap = max(window[i] / window[i - 1] - 1 for i in range(1, len(window)))
    if runup < RUNUP_MIN or gap < GAP_MIN:
        return None
    return {"runup_pct": round(runup * 100, 1), "sessions_after": sessions}


def settled_after_gap(closes: list[float]) -> Optional[dict]:
    """The third price pattern: the last SETTLED_SESSIONS sessions are very tight and some day in the lookback gapped >= SETTLED_GAP.  Unlike the other
    two it allows ordinary moves in between.  Pure function (tested)."""
    c = [float(x) for x in closes if x is not None and float(x) > 0]
    if len(c) < SETTLED_SESSIONS + 2:
        return None
    tail = c[-(SETTLED_SESSIONS + 1):]
    if max(abs(tail[i] / tail[i - 1] - 1) for i in range(1, len(tail))) > TIGHT_MAX_MOVE or max(tail) / min(tail) - 1 > TIGHT_MAX_BAND:
        return None
    gap = max(c[i] / c[i - 1] - 1 for i in range(max(1, len(c) - JUMP_LOOKBACK), len(c)))
    return {"gap_pct": round(gap * 100, 1), "sessions_after": SETTLED_SESSIONS} if gap >= SETTLED_GAP else None


# Wording that only appears once a deal is agreed; headlines that hedge ("weighs", "nears", "in talks") do not count.
_DEFINITIVE_RE = re.compile(
    r"to be (?:acquired|bought|taken private)|agree(?:s|d)? to be (?:acquired|bought)|to take [^|]{0,40}?private\b|to go(?:ing)? private|"
    r"definitive (?:merger )?agreement|per share in cash|in cash per share|all[- ]cash (?:deal|offer|transaction|acquisition)|"
    r"take[- ]private (?:deal )?of|\$[\d.]+ ?(?:billion|bn|million) (?:take[- ]private|buyout)", re.IGNORECASE)
_RUMOUR_RE = re.compile(r"\b(?:weigh(?:s|ing)?|eye(?:s|ing)?|near(?:s|ing)?|in talks|talks to|explor(?:es|ing)|consider(?:s|ing)|reportedly|sources|"
                        r"may|might|could|rumou?r(?:s|ed)?|potential|possible|approach(?:es|ed)?|interest|closes in|"
                        # an unsolicited / contested bid is not an agreed deal: the target keeps trading on the odds of a higher bid (Quebecor / Telus, 2026-12-03)
                        r"unsolicited|proposals?|hostile|rebuff\w*|rejects?|rejected|concerns?|bidding war|scrutiny|strategic (?:alternatives|combination)|"
                        r"counter-?bid|counter-?offer)\b", re.IGNORECASE)


def _as_buyer_re(company_word: str) -> "re.Pattern":
    """Headlines where the company is the one doing the buying ("Sanofi to acquire Insmed for $X per share in cash").  Their cash wording describes the
    TARGET's deal, so they must not count for the buyer (SNY was flagged as a pending cash deal on 2026-12-01 because of the Insmed headlines)."""
    word = re.escape(company_word.lower())
    return re.compile(rf"\b{word}\b(?:(?!\bto be\b|\bbe\b|\bbeing\b|\bby\b)[^|]){{0,45}}?\b(?:acquires?|acquiring|to acquire|agrees? to (?:acquire|buy)|buys?|to buy|buying|bid for)\b|"
                      rf"\b(?:acquired|bought|purchased|taken private)\s+by\s+(?:\w+ ){{0,2}}{word}\b|"       # "Insmed to Be Acquired by Sanofi ..." names the BUYER too
                      # "Biogen's Apellis buyout": the possessive owns a deal for another, named company (not "Insmed's All-Cash Buyout" / "... Acquisition by X")
                      rf"\b{word}['\u2019]s\s+(?:(?!(?:pending|proposed|planned|all|cash|take|go|sale|billion|million)\b)(?-i:[A-Z])[\w\-]*\s+){{1,2}}"
                      rf"(?:buyout|acquisition|takeover|purchase)\b(?!\s+by\b)",
                      re.IGNORECASE)


def _as_target_re(company_word: str) -> "re.Pattern":
    """Headlines that name the company as the thing being bought ("Sanofi agrees to acquire Insmed ..."), never as the buyer."""
    word = re.escape(company_word.lower())
    return re.compile(rf"(?:agree(?:s|d)? to (?:acquire|buy)|agreement to (?:acquire|buy))\s+(?:\w+ )?{word}\b|"
                      rf"(?:to (?:acquire|buy)|acquisition of|takeover of)\s+(?:drugmaker |fintech |insurer |rival )?{word}\b[^|]*?(?:\$[\d.]+|all[- ]cash)",
                      re.IGNORECASE)


def definitive_cash_deal(titles: list[str], stock_titles: list[str], company_word: str, min_count: int = MIN_DEFINITIVE_HEADLINES) -> bool:
    """Pure (tested). At least `min_count` different headlines say the company IS being bought (as the target), and it is not clearly all-stock."""
    plain = lambda t: re.sub("[\u2010-\u2015]", "-", t)
    word = re.escape(company_word.lower())
    as_target = _as_target_re(company_word)
    named = {plain(t) for t in titles if re.search(rf"\b{word}\b", t, re.IGNORECASE)}
    buyer = _as_buyer_re(company_word)
    firm = [t for t in named if not _RUMOUR_RE.search(t) and not buyer.search(t) and (_DEFINITIVE_RE.search(t) or as_target.search(t))]
    if len(firm) < min_count:
        return False
    everything = list(named) + [plain(t) for t in stock_titles if re.search(rf"\b{word}\b", t, re.IGNORECASE)]
    all_stock = sum(1 for t in everything if _STOCK_DEAL_RE.search(t)) >= 2 and not any(_CASH_TERM_RE.search(t) for t in everything)
    return not all_stock


def _search_name(company: str) -> str:
    """'Silence Therapeutics Plc - ADR' -> 'Silence Therapeutics'; 'Pacira BioSciences, Inc.' -> 'Pacira BioSciences'."""
    name = (company or "").split(" - ")[0]
    return re.sub(r"\b(?:inc|incorporated|corp|corporation|co|company|ltd|plc|holdings|n\.?v|s\.?a|ag|class [a-z])\b\.?,?|\ba/s\b", "", name, flags=re.I).strip(" ,.")


def has_deal_headline(company: str, timeout: int = 10, definitive: bool = False) -> Optional[bool]:
    """True/False = headline found / not found; None = could not check (network error).  definitive=True applies the stricter second-path test."""
    try:
        import requests
        from urllib.parse import quote
        from xml.etree import ElementTree as ET
        name = _search_name(company)
        if not name:
            return None
        def search(terms: str) -> Optional[list[str]]:
            q = quote(f'"{name}" {terms} when:{NEWS_WINDOW}')
            r = requests.get(f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en", timeout=timeout, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code != 200:
                return None
            return [(it.findtext("title") or "") for it in ET.fromstring(r.content).iter("item")][:25]

        titles = search('acquired OR "take private" OR "per share"')
        if titles is None:
            return None
        first = name.split()[0].lower()
        judge = definitive_cash_deal if definitive else cash_deal_from_headlines
        if not judge(titles, [], first):
            return False
        stock_titles = search('"all-stock" OR "stock deal" OR "stock swap"')      # only asked when a takeover headline was found
        if stock_titles is None:
            return None
        return judge(titles, stock_titles, first)
    except Exception as e:                                    # noqa: BLE001 — best effort
        logger.warning("deal headline check failed for %s: %s", company, e)
        return None


def _candidates(stocks: list[dict], everything: bool = False) -> list[dict]:
    """Prefilter on the TradingView fields so only a modest number of tickers need daily bars. 3M / 6M performance is
    included because a deal stays pinned for months: after a month the 1M figure no longer shows the jump (PTC)."""
    if everything:            # short lists (e.g. the breadth scanners): check every row
        return list(stocks)
    out = []
    for s in stocks:
        big = max(s.get("perf_1w") or 0, s.get("perf_1m") or 0, s.get("perf_3m") or 0, s.get("perf_6m") or 0)
        if big >= RUNUP_MIN * 100 and abs(s.get("perf_1d") or 0) <= 2.5:
            out.append(s)
    return out


def _download_closes(tickers: list[str]) -> dict[str, list[float]]:
    try:
        import yfinance as yf
        yf_syms = [t.replace(".", "-") for t in tickers]
        df = yf.download(yf_syms, period="9mo", interval="1d", auto_adjust=False,
                         progress=False, threads=True, group_by="ticker")
    except Exception as e:                                    # noqa: BLE001
        logger.warning("deal filter: yfinance download failed: %s", e)
        return {}
    out: dict[str, list[float]] = {}
    for t, y in zip(tickers, yf_syms):
        try:
            col = df[y]["Close"] if len(tickers) > 1 else df["Close"]
            vals = [float(v) for v in col.dropna().tolist()]
            if vals:
                out[t] = vals
        except Exception:                                     # noqa: BLE001
            continue
    return out


REGISTRY_PATH = Path(__file__).resolve().parent / "public" / "pending_deals.json"
PRUNE_DAYS = 400         # a deal registered longer ago than this is dropped (closed deals delist; breaks are cleared)


def load_registry(path: Path | None = None) -> dict:
    """{"deals": {ticker: {"note", "since"}}, "cleared": [ticker, ...]} — empty when the file is missing/corrupt."""
    try:
        d = json.loads((path or REGISTRY_PATH).read_text(encoding="utf-8"))
        return {"deals": dict(d.get("deals") or {}), "cleared": list(d.get("cleared") or [])}
    except Exception:                                         # noqa: BLE001
        return {"deals": {}, "cleared": []}


def save_registry(reg: dict, path: Path | None = None) -> None:
    out = {"updated": date.today().isoformat(), "deals": dict(sorted(reg["deals"].items())),
           "cleared": sorted(set(reg["cleared"]))}
    (path or REGISTRY_PATH).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


def pending_deal_tickers(path: Path | None = None) -> dict[str, str]:
    """ticker -> note for every registered pending deal. What the other builders use to drop these stocks."""
    return {t: (v or {}).get("note") or "Pending cash deal" for t, v in load_registry(path)["deals"].items()}


def drop_pending(rows: list[dict], key: str = "ticker", deals: dict[str, str] | None = None) -> tuple[list[dict], list[str]]:
    """(rows without pending-deal tickers, sorted tickers that were removed). `deals` defaults to the registry."""
    deals = pending_deal_tickers() if deals is None else deals
    kept, hidden = [], []
    for r in rows:
        (hidden if r.get(key) in deals else kept).append(r)
    return kept, sorted({r[key] for r in hidden})


def update_registry(stocks: list[dict], reg: dict, today: Optional[str] = None, check_all: bool = False) -> dict:
    """Runs the full detection over one universe (`stocks`: dicts with ticker/company/perf_1d?/perf_1w?/perf_1m?) and
    returns the updated registry (not saved). Rows of `stocks` are NOT modified."""
    today = today or date.today().isoformat()
    deals = dict(reg["deals"])
    cleared = set(reg["cleared"])
    by_t = {s["ticker"]: s for s in stocks}

    # persistence: a flagged stock that makes a >= 5 % one-day move (deal broke / rival bid) is cleared. A stock that is
    # simply not in THIS universe keeps its flag (another builder's pool may be wider).
    for t in list(deals):
        row = by_t.get(t)
        info = deals[t] or {}
        age = date.fromisoformat(today).toordinal() - date.fromisoformat(info.get("since", "2000-01-01")).toordinal()
        if info.get("source") == "manual" and age <= BREAK_GRACE_DAYS:
            continue
        if row is not None and abs(row.get("perf_1d") or 0) >= BREAK_MOVE_PCT:
            del deals[t]
            cleared.add(t)
            logger.info("Pending deal cleared (%.1f%% move): %s", row.get("perf_1d"), t)

    # seeds: only for tickers never evaluated before
    for t, note in MANUAL_DEALS.items():
        if t not in deals and t not in cleared:
            deals[t] = {"note": note, "since": today, "source": "manual"}

    # new detections
    cands = [s for s in _candidates(stocks, check_all) if s["ticker"] not in deals]
    if cands:
        closes = _download_closes([s["ticker"] for s in cands])
        for s in cands:
            series = closes.get(s["ticker"], [])
            note = None
            hit = jump_then_pinned(series)
            if hit and hit["sessions_after"] >= MIN_PINNED_SESSIONS and has_deal_headline(s.get("company", "")) is True:
                note = f"Pending cash deal (auto-detected: +{hit['jump_pct']}% jump, flat for {hit['sessions_after']} sessions, deal headline)"
            else:
                run, settled = run_then_pinned(series), settled_after_gap(series)
                if (run or settled) and has_deal_headline(s.get("company", ""), definitive=True) is True:
                    shape = (f"+{run['runup_pct']}% run-up, pinned for {run['sessions_after']} sessions" if run
                             else f"+{settled['gap_pct']}% gap, flat for the last {settled['sessions_after']} sessions")
                    note = f"Pending cash deal (auto-detected: {shape}, agreement headlines)"
            if note:
                deals[s["ticker"]] = {"note": note, "since": today, "source": "auto"}
                cleared.discard(s["ticker"])
                logger.info("Pending deal detected: %s", s["ticker"])

    cutoff = date.fromisoformat(today).toordinal() - PRUNE_DAYS
    deals = {t: v for t, v in deals.items() if date.fromisoformat((v or {}).get("since", today)).toordinal() >= cutoff}
    return {"deals": deals, "cleared": sorted(cleared)}


def apply_pending_deals(stocks: list[dict], path: Path | None = None) -> int:
    """Screener entry point: updates + saves the registry from this universe and sets `pending_deal` / `deal_note` on
    every row of `stocks` (in place). Returns how many rows are flagged."""
    reg = update_registry(stocks, load_registry(path))
    save_registry(reg, path)
    for s in stocks:
        v = reg["deals"].get(s["ticker"])
        s["pending_deal"] = v is not None
        s["deal_note"] = (v or {}).get("note")
    return sum(1 for s in stocks if s["pending_deal"])


def hide_pending_in(rows: list[dict], key: str = "ticker", widen: bool = False, check_all: bool = False) -> tuple[list[dict], list[str]]:
    """Convenience for builders: optionally runs detection over `rows` first (`widen=True`, for pools wider than the
    screener's top 500), then returns (rows without pending deals, hidden tickers). Never raises."""
    try:
        if widen:
            reg = update_registry([{**r, "ticker": r[key]} for r in rows], load_registry(), check_all=check_all)
            save_registry(reg)
        return drop_pending(rows, key)
    except Exception as e:                                    # noqa: BLE001
        logger.warning("pending-deal filter failed (non-fatal): %s", e)
        return rows, []
