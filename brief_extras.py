"""
Helpers for market_briefing_engine.py's Telegram brief (2026-12-05) - kept apart so they can be tested without yfinance / httpx:

  * post_close_ok()      - the Post-Market brief only goes out after the 4 PM ET close, once per day.
  * breadth_cycle()      - Breadth Cycle strength (0-100) + phase + confirmed regime, a Python port of src/breadthCycle.js.
  * market_conditions()  - the dashboard's Short-term and Quarterly verdicts (port of the Daily Brief card in src/App.js).
  * fetch_headlines()    - last-24h Google News headlines on the market and on Bitcoin / quantum-computing worries.
"""
from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")

POST_AFTER_ET = (16, 15)          # 4:15 PM ET - the close is 4:00 PM, the daily bars are final a little later
CONFIRM_SESSIONS = 3              # same as breadthCycle.js CONFIRM_SESSIONS
REGIME_NAME = {"Expansion": "Risk-on", "Repair": "Recovery", "Distribution": "Caution", "Contraction": "Risk-off"}


# ── Post-market timing ──────────────────────────────────────────────────────────────────────────────────────────────────

def post_close_ok(now_et: datetime, briefs: list | None, force: bool = False) -> tuple[bool, str]:
    """
    May the Post-Market brief be sent now? Yes after 4:15 PM ET on a weekday, and only if none has gone out today.
    Why: the schedule is fixed in UTC (20:45), which is 3:45 PM in winter (EST) - before the close - and GitHub also
    started extra runs an hour early; both produced a "post-market" brief while the market was still open.
    """
    if force:
        return True, "forced"
    if now_et.weekday() >= 5:
        return False, "weekend"
    if (now_et.hour, now_et.minute) < POST_AFTER_ET:
        return False, f"market not closed yet ({now_et:%H:%M} ET, brief goes out after 16:15 ET)"
    today = now_et.strftime("%Y-%m-%d")
    for e in briefs or []:
        if e.get("phase") == "POST" and str(e.get("generated_at", "")).startswith(today):
            return False, f"Post-Market brief for {today} already sent"
    return True, "ok"


# ── Breadth Cycle (port of src/breadthCycle.js) ─────────────────────────────────────────────────────────────────────────

def _share(a, b) -> float:
    a, b = a or 0, b or 0
    return a / (a + b) * 100 if (a + b) > 0 else 50.0


def _ratio(x) -> float:
    return max(0.0, min(100.0, 50 + 50 * math.log2(x))) if x and x > 0 else 0.0


def breadth_score(r: dict) -> float | None:
    parts = [
        _share(r.get("up_4_pct"), r.get("down_4_pct")), _ratio(r.get("ratio_5d")), _ratio(r.get("ratio_10d")),
        _share(r.get("up_25_q"), r.get("down_25_q")), _share(r.get("up_13_34d"), r.get("down_13_34d")), r.get("t2108"),
    ]
    ok = [p for p in parts if p is not None and isinstance(p, (int, float)) and math.isfinite(p)]
    return sum(ok) / len(ok) if ok else None


def breadth_phase(strength: float, change: float) -> str:
    if strength >= 55 and change >= 0:
        return "Expansion"
    if strength >= 45 and change < 0:
        return "Distribution"
    if strength >= 55:
        return "Distribution"
    if change >= 5:
        return "Repair"
    return "Contraction"


def breadth_cycle(rows: list | None) -> dict | None:
    """Latest Breadth Cycle reading from the Stockbee rows (any order). None when there is not enough data."""
    asc = sorted((r for r in (rows or []) if r and r.get("date")), key=lambda r: r["date"])
    if not asc:
        return None
    strengths = [breadth_score(r) for r in asc]
    phases: list[str] = []
    changes: list[float] = []
    for i, s in enumerate(strengths):
        prev = strengths[i - 5] if i >= 5 else None
        ch = s - prev if (s is not None and prev is not None) else 0.0
        changes.append(ch)
        phases.append(breadth_phase(s, ch) if s is not None else "Contraction")

    # confirmed regime: a new phase is adopted after CONFIRM_SESSIONS sessions in a row (addConfirmedPhase)
    shown, cand, cnt, start = phases[0], None, 0, 0
    confirmed_series: list[tuple[str, int]] = []
    for i, ph in enumerate(phases):
        if ph == shown:
            cand, cnt = None, 0
        elif ph == cand:
            cnt += 1
            if cnt >= CONFIRM_SESSIONS:
                shown, start, cand, cnt = ph, i - (CONFIRM_SESSIONS - 1), None, 0
        else:
            cand, cnt = ph, 1
        confirmed_series.append((shown, i - start + 1))

    i = len(asc) - 1
    s = strengths[i]
    if s is None:
        return None
    confirmed, days = confirmed_series[i]
    return {
        "date": asc[i]["date"],
        "strength": round(s, 1),
        "change_5d": round(changes[i], 1),
        "phase": phases[i],
        "regime": REGIME_NAME[phases[i]],
        "confirmed": confirmed,
        "confirmed_regime": REGIME_NAME[confirmed],
        "days_in_regime": days,
        "t2108": asc[i].get("t2108"),
    }


# ── Short-term / Quarterly verdicts (port of the Daily Brief card in src/App.js) ──────────────────────────────────────────

def market_conditions(mc: dict | None) -> dict | None:
    """
    mc = thematic_data.json["market_condition"]. Same rules as the dashboard:
      short-term: green signal and 50-day breadth >= 55 -> Bullish; red signal or 50-day breadth < 35 -> Bearish; else Neutral
      quarterly : 200-day breadth >= 65 and signal not red -> Stage 2 Uptrend; < 40 -> Stage 4 Downtrend; else Transition Zone
    """
    if not mc:
        return None
    signal = mc.get("signal")
    s50 = (mc.get("sma50_counts") or {}).get("above_pct")
    s200 = (mc.get("sma200_counts") or {}).get("above_pct")
    if s50 is None:
        s50 = mc.get("breadth_50d")
    if s200 is None:
        s200 = mc.get("breadth_200d")

    if signal == "green" and (s50 or 0) >= 55:
        short = ("Bullish", "Breadth expanding, momentum leaders valid")
    elif signal == "red" or (50 if s50 is None else s50) < 35:
        short = ("Bearish", "Breadth contracting, avoid new longs")
    else:
        short = ("Neutral", "Mixed signals - selective entries only")

    if (s200 or 0) >= 65 and signal != "red":
        quarterly = ("Stage 2 Uptrend", "Majority of stocks above their 200-day average")
    elif (50 if s200 is None else s200) < 40:
        quarterly = ("Stage 4 Downtrend", "Broad distribution, cash preservation")
    else:
        quarterly = ("Transition Zone", "Trend undefined - reduce size")

    return {
        "signal": signal, "above_50d_pct": s50, "above_200d_pct": s200,
        "short_term": {"label": short[0], "detail": short[1]},
        "quarterly": {"label": quarterly[0], "detail": quarterly[1]},
    }


# ── Headlines ───────────────────────────────────────────────────────────────────────────────────────────────────────────

# Google News queries: what moved the broad market, and the Bitcoin angle (a Bitcoin-led sell-off, e.g. on worries that quantum
# computers could break its cryptography, can weigh on the whole risk complex).
NEWS_QUERIES = [
    ("Market", "stock market today Wall Street"),
    ("Bitcoin / crypto", "bitcoin price sell-off"),
    ("Bitcoin / quantum", "bitcoin quantum computing threat"),
]


def fetch_headlines(hours: int = 26, per_query: int = 4, queries=None) -> list[dict]:
    """Recent headlines, newest first within each query, de-duplicated. Never raises: no headlines = an empty list."""
    try:
        import requests
        from urllib.parse import quote_plus
        from xml.etree import ElementTree as ET_xml
    except Exception as e:  # pragma: no cover
        log.warning(f"headlines: {e}")
        return []
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    seen: set[str] = set()
    out: list[dict] = []
    for topic, q in (queries or NEWS_QUERIES):
        try:
            url = f"https://news.google.com/rss/search?q={quote_plus(q)}+when:1d&hl=en-US&gl=US&ceid=US:en"
            r = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            n = 0
            for item in ET_xml.fromstring(r.content).findall(".//item"):
                title = (item.findtext("title") or "").strip()
                if not title or title.lower() in seen:
                    continue
                try:
                    pub = parsedate_to_datetime(item.findtext("pubDate", ""))
                except Exception:
                    continue
                if pub < cutoff:
                    continue
                seen.add(title.lower())
                out.append({"topic": topic, "title": title, "published": pub.strftime("%Y-%m-%d %H:%M UTC")})
                n += 1
                if n >= per_query:
                    break
        except Exception as e:
            log.warning(f"headlines [{topic}]: {e}")
    return out


# ── Local files ─────────────────────────────────────────────────────────────────────────────────────────────────────────

def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    except Exception as e:
        log.warning(f"{path}: {e}")
        return None


def load_situation(public: Path = Path("public")) -> dict:
    """Breadth Cycle reading + Short-term / Quarterly verdicts from the files already in the repo (each may be None)."""
    bm = _read_json(public / "breadth_monitor.json") or {}
    td = _read_json(public / "thematic_data.json") or {}
    cond = market_conditions(td.get("market_condition"))
    if cond:
        cond["as_of"] = td.get("last_updated")
    return {"breadth_cycle": breadth_cycle(bm.get("rows")), "conditions": cond}
