"""Morning digest -> Telegram (one message before the open).

Built ONLY from the files the dashboard already produces (no new data source, no AI needed), so it is quick and
the numbers are the same ones the pages show:

  * trend signal + SPY / QQQ / IWM            thematic_data.json  market_condition
  * breadth (movers, ratios, T2108, >50DMA)   breadth_monitor.json
  * Weinstein stages (S2 / S4 share)          stage_analysis.json
  * COT extremes (3Y index of the main group) cot_data.json
  * latest market brief (mood + narrative)    market_intelligence.json
  * breaking-news alerts of the last 24 h     breaking_news.json
  * today's key economic releases + earnings  econ_calendar.json / earnings_calendar.json

Each section is skipped (and says so) when its file is missing or stale, so a broken feed never produces wrong numbers.
Sent once per day (public/morning_digest.json); --force sends anyway, --dry-run prints only.
"""
from __future__ import annotations

import sys; sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import argparse
import html
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("morning_digest")

PUBLIC = Path(__file__).parent / "public"
STATE_FILE = PUBLIC / "morning_digest.json"
ET = ZoneInfo("America/New_York")
TELEGRAM_LIMIT = 3800
MAX_AGE_DAYS = {"breadth": 4, "stage": 9, "cot": 10, "brief": 3}   # older than this -> section skipped
CROWDED_HI, CROWDED_LO = 90, 10
SKIP_COT = {"MES", "MNQ", "MBT"}                                   # micro contracts mirror the full-size ones
COT_YEARS_BARS = 156                                               # 3 years of weekly rows
KEY_RELEASES = ("cpi", "nonfarm", "non farm", "payroll", "unemployment rate", "pce", "fomc", "fed interest", "gdp",
                "retail sales", "ppi", "producer price", "ism ", "jobless claims", "core inflation", "powell",
                "consumer confidence", "michigan", "jolts", "adp")
SKIP_RELEASES = ("government", "manufacturing payrolls", "private", "u6", "5 year", "cpi-w", "cpi seasonally", "cleveland",
                 "4-week", "employment change weekly")
FED_DECISION = "interest rate"                                    # the calendar names the FOMC rate decision just "Interest Rate"

EMOJI = {"green": "🟢", "yellow": "🟡", "orange": "🟠", "red": "🔴"}


def _read(name: str):
    try:
        return json.loads((PUBLIC / name).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _e(text) -> str:
    return html.escape(str(text), quote=False)


def _age_days(date_str: str, today: datetime) -> int | None:
    try:
        return (today.date() - datetime.strptime(str(date_str)[:10], "%Y-%m-%d").date()).days
    except Exception:  # noqa: BLE001
        return None


def _pct(v, digits=1, sign=True):
    try:
        return f"{float(v):{'+' if sign else ''}.{digits}f}%"
    except (TypeError, ValueError):
        return "n/a"


def is_key_release(name) -> bool:
    n = str(name or "").strip().lower()
    if n == FED_DECISION:
        return True
    return n != "cpi" and any(k in n for k in KEY_RELEASES) and not any(k in n for k in SKIP_RELEASES)


# ── sections: each returns a list of lines, or [] to be skipped ─────────────────────────────────────────────────────────────────

def section_market(thematic) -> list[str]:
    mc = (thematic or {}).get("market_condition") or {}
    if not mc.get("signal"):
        return []
    lines = [f"{EMOJI.get(mc['signal'], '⚪')} <b>Trend signal: {_e(str(mc['signal']).upper())}</b>"]
    parts = []
    for key, label in (("spy", "SPY"), ("qqq", "QQQ"), ("iwm", "IWM")):
        d = mc.get(key) or {}
        if d.get("price") is None:
            continue
        parts.append(f"{label} {d['price']:.2f} ({_pct(d.get('change_pct'), 2)}; 50d {_pct(d.get('sma50_pct'))}, 200d {_pct(d.get('sma200_pct'))})")
    return lines + [_e(p) for p in parts]


def section_breadth(breadth, today) -> list[str]:
    rows = (breadth or {}).get("rows") or []
    if not rows:
        return []
    r = rows[0]
    age = _age_days(r.get("date"), today)
    if age is None or age > MAX_AGE_DAYS["breadth"]:
        return []
    up, dn = r.get("up_4_pct"), r.get("down_4_pct")
    bits = [f"Up/Down 4%: <b>{up}/{dn}</b>", f"5D {r.get('ratio_5d')} · 10D {r.get('ratio_10d')}"]
    if r.get("t2108") is not None:
        bits.append(f"T2108 {r['t2108']:.0f}%")
    if r.get("above_50dma_pct") is not None:
        bits.append(f">50DMA {r['above_50dma_pct']:.0f}%")
    return [f"<b>Breadth</b> ({_e(r.get('date'))})", " · ".join(bits)]


def section_stage(stage, today) -> list[str]:
    all_ = ((stage or {}).get("groups") or {}).get("All") or {}
    try:
        n = len(all_["s2"])
        if n < 2 or _age_days(stage.get("as_of"), today) > MAX_AGE_DAYS["stage"]:
            return []
        now = {k: all_[k][-1] for k in ("s1", "s2", "s3", "s4")}
        prev = {k: all_[k][-2] for k in ("s1", "s2", "s3", "s4")}
        tot, ptot = sum(now.values()), sum(prev.values())
    except Exception:  # noqa: BLE001
        return []
    if not tot or not ptot:
        return []

    def share(k):
        return now[k] / tot * 100

    def delta(k):
        return share(k) - prev[k] / ptot * 100

    return ["<b>Stage analysis</b> (share of stocks)",
            f"Stage 2 {share('s2'):.0f}% ({delta('s2'):+.1f} pts w/w) · Stage 4 {share('s4'):.0f}% ({delta('s4'):+.1f} pts w/w)"]


def cot_extremes(cot, today, limit=5) -> list[str]:
    """Markets whose main group (Large Specs; Asset Managers for Treasuries) sits at a 3Y extreme of its net position."""
    if not cot or _age_days(cot.get("report_date"), today) is None or _age_days(cot.get("report_date"), today) > MAX_AGE_DAYS["cot"]:
        return []
    out = []
    for m in cot.get("markets") or []:
        if m.get("symbol") in SKIP_COT:
            continue
        rows = (m.get("rows") or [])[-COT_YEARS_BARS:]
        if len(rows) < 52:
            continue
        nets = [(r[2] or 0) - (r[3] or 0) for r in rows]
        lo, hi, cur = min(nets), max(nets), nets[-1]
        if hi == lo:
            continue
        idx = (cur - lo) / (hi - lo) * 100
        who = "asset managers" if m.get("report") == "tff" else "large specs"
        if idx >= CROWDED_HI:
            out.append((idx, f"{m['symbol']}: {who} crowded long (3Y index {idx:.0f})"))
        elif idx <= CROWDED_LO:
            out.append((100 - idx, f"{m['symbol']}: {who} crowded short (3Y index {idx:.0f})"))
    out.sort(reverse=True)
    if not out:
        return []
    return [f"<b>COT extremes</b> (report {_e(cot.get('report_date'))})"] + [_e(t) for _, t in out[:limit]]


def section_brief(mi, today) -> list[str]:
    an = (mi or {}).get("analysis") or {}
    if not an.get("narrative"):
        return []
    stamp = str(mi.get("generated_at", ""))
    age = _age_days(stamp, today)
    if age is None or age > MAX_AGE_DAYS["brief"]:
        return []
    narrative = " ".join(str(an["narrative"]).split())
    if len(narrative) > 420:
        narrative = narrative[:417].rsplit(" ", 1)[0] + "..."
    lines = [f"<b>{_e(an.get('mood_emoji', ''))} {_e(an.get('title', 'Market brief'))}</b>"]
    if an.get("mood"):
        lines.append(f"<i>{_e(an['mood'])}</i>")
    lines.append(_e(narrative))
    signal = " ".join(str(an.get("technical_signal") or "").split())
    if signal:
        lines.append("<i>Technical:</i> " + _e(signal if len(signal) <= 260 else signal[:257].rsplit(" ", 1)[0] + "..."))
    return lines


def section_news(news, today_et: str) -> list[str]:
    """Alerts the news monitor HELD for this digest (grade 9, before the digest). Anything it pushed on its own is not repeated."""
    out = []
    for a in (news or {}).get("alerts") or []:
        if not a.get("held") or a.get("delivered"):
            continue
        try:
            ts = datetime.fromisoformat(str(a.get("timestamp")))
            if ts.astimezone(ET).strftime("%Y-%m-%d") != today_et:
                continue
        except Exception:  # noqa: BLE001
            continue
        title = a.get("headline") or ""
        if title:
            icon = {"bullish": "🟢", "bearish": "🔴"}.get(a.get("direction"), "•")
            out.append(f"{icon} {_e(title[:170])} <i>({_e(a.get('source', ''))}, grade {_e(a.get('grade', ''))})</i>")
    return (["<b>Breaking news held for this digest</b>"] + out[:6]) if out else []


def section_gaps(movers: list[dict], gemini_error: str = "", cap_chars: int = 2600) -> list[str]:
    """Pre-market gaps of stocks held by theme ETFs, kept by theme_gap_alerts.py --defer."""
    if not movers:
        return []
    try:
        import theme_gap_alerts as tga
    except Exception:  # noqa: BLE001
        return []
    lines, used = [f"<b>🌅 Pre-market gaps in theme-ETF holdings</b> ({len(movers)})"], 0
    for k, m in enumerate(sorted(movers, key=lambda x: -abs(x.get("change") or 0))):
        block = tga.format_mover_block(m)
        if used + len(block) > cap_chars:
            lines.append(f"<i>+{len(movers) - k} more - see the dashboard</i>")
            break
        lines.append(block)
        used += len(block)
    if gemini_error:
        lines.append(f"<i>AI summaries unavailable ({_e(gemini_error)}) - raw headlines shown.</i>")
    return lines


def section_calendar(econ, earnings, today_str) -> list[str]:
    lines = []
    events = [e for e in (econ or {}).get("events") or []
              if e.get("date") == today_str and e.get("currency", "USD") == "USD" and is_key_release(e.get("event"))]
    events.sort(key=lambda e: e.get("time_et") or "")
    if events:
        lines.append("<b>Key releases today (ET)</b>")
        for e in events[:8]:
            extra = []
            if e.get("forecast") not in (None, ""):
                extra.append(f"fcst {e['forecast']}")
            if e.get("previous") not in (None, ""):
                extra.append(f"prev {e['previous']}")
            lines.append(f"• {_e(e.get('time_et', ''))} {_e(e.get('event', ''))}" + (f" ({_e(', '.join(extra))})" if extra else ""))
    today_reports = [x for x in (earnings or {}).get("earnings") or [] if x.get("date") == today_str]
    today_reports.sort(key=lambda x: -(x.get("mkt_cap") or 0))
    if today_reports:
        names = [f"{x['ticker']} ({x.get('time_of_day', '?')})" for x in today_reports[:10]]
        lines.append(f"<b>Earnings today</b> (largest first): {_e(', '.join(names))}")
    return lines


# ── assembly / sending ────────────────────────────────────────────────────────────────────────────────────────────────────────────

def build_digest(now_et: datetime, gap_movers: list[dict] | None = None, gemini_error: str = "") -> list[str]:
    today_str = now_et.strftime("%Y-%m-%d")
    sections = [
        section_market(_read("thematic_data.json")),
        section_breadth(_read("breadth_monitor.json"), now_et),
        section_stage(_read("stage_analysis.json"), now_et),
        cot_extremes(_read("cot_data.json"), now_et),
        section_brief(_read("market_intelligence.json"), now_et),
        section_news(_read("breaking_news.json"), today_str),
        section_gaps(gap_movers or [], gemini_error),
        section_calendar(_read("econ_calendar.json"), _read("earnings_calendar.json"), today_str),
    ]
    blocks = ["\n".join(s) for s in sections if s]
    if not blocks:
        return []
    header = f"☀️ <b>Morning digest - {now_et:%a %b %d}</b>"
    return split_messages([header] + blocks)


def split_messages(blocks: list[str], limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Join blocks with blank lines, starting a new message rather than cutting a block."""
    messages, cur = [], ""
    for b in blocks:
        add = b if not cur else "\n\n" + b
        if cur and len(cur) + len(add) > limit:
            messages.append(cur)
            cur, add = "", b
        cur += add
    if cur:
        messages.append(cur)
    return messages


def send_telegram(messages: list[str]) -> bool:
    import requests
    token, chats = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_CHAT_ID", "")
    if not token or not chats:
        logger.warning("Telegram not configured (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID) - nothing sent")
        return False
    ok = True
    for chat in [c.strip() for c in chats.split(",") if c.strip()]:
        for text in messages:
            try:
                r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", timeout=20,
                                  json={"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True})
                r.raise_for_status()
            except Exception as exc:  # noqa: BLE001
                logger.error("Telegram send to %s failed: %s", chat, str(exc).replace(token, "***"))
                ok = False
    return ok


def _gap_state() -> dict:
    try:
        return json.loads((PUBLIC / "theme_gap_alerts.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _pending_gaps(state: dict, day: str) -> list[dict]:
    try:
        import theme_gap_alerts as tga
        return tga.pending_movers(state, day, "pre")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read the deferred gap alerts: %s", exc)
        return []


def _flush_gaps(state: dict, day: str, movers: list[dict], now_et: datetime) -> None:
    """The digest carried these gaps, so record them as sent (same once-per-day rule as a stand-alone alert) and clear the queue."""
    if not movers:
        return
    try:
        import theme_gap_alerts as tga
        state = tga.remember(state, day, "pre", movers, now_et.strftime("%Y-%m-%d %H:%M ET"))
        state.pop("pending", None)
        (PUBLIC / "theme_gap_alerts.json").write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not record the digest's gap alerts as sent: %s", exc)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print the digest, send nothing, change no state")
    ap.add_argument("--force", action="store_true", help="send even if today's digest was already sent")
    args = ap.parse_args(argv)

    now_et = datetime.now(ET)
    day = now_et.strftime("%Y-%m-%d")
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        state = {}
    if not args.force and not args.dry_run and state.get("last_sent") == day:
        logger.info("Digest for %s was already sent - nothing to do", day)
        return 0

    state_gaps = _gap_state()
    gaps = _pending_gaps(state_gaps, day)
    messages = build_digest(now_et, gaps, (state_gaps.get("pending") or {}).get("gemini_error", "") if gaps else "")
    if not messages:
        logger.warning("Nothing to report (every data file missing or stale)")
        return 1
    if args.dry_run:
        for m in messages:
            print(m, "\n" + "-" * 60)
        return 0
    if not send_telegram(messages):
        return 1
    _flush_gaps(state_gaps, day, gaps, now_et)
    STATE_FILE.write_text(json.dumps({"last_sent": day, "sent_at": now_et.strftime("%Y-%m-%d %H:%M ET"), "messages": len(messages)}, indent=1), encoding="utf-8")
    logger.info("Sent %d message(s)", len(messages))
    return 0


if __name__ == "__main__":
    sys.exit(main())
