from __future__ import annotations
import sys; sys.stdout.reconfigure(encoding="utf-8", errors="replace")
"""
theme_gap_alerts.py - Telegram alert when a stock held by a THEME ETF gaps 8 %+ (up or down) after hours or pre-market
==========================================================================================================================
Universe: every holding of every non-benchmark ETF in public/etf_rs.json (the dashboard's thematic ETFs). Holdings come from
`thematic_data.json` `etf_holdings` (Yahoo's top ~10 per ETF) plus `spdr_holdings.json` (the full lists of the State Street funds,
e.g. XBI / XHB / XSD). Broad-market funds (SPY, QQQ, the sector SPDRs ...) are marked `benchmark` and left out, otherwise
the "universe" would be the whole S&P 500.

Sessions
  --session post   after-hours move vs the regular-session close  (TradingView `postmarket_change`)   run ~6 PM ET
  --session pre    pre-market move vs the prior close             (TradingView `premarket_change`)    run ~8:55 AM ET

For every hit the message gives the move, price, extended-hours volume, the theme ETFs that hold it, and a short REASON:
Google News headlines of the last ~36 h summarised by Gemini (falls back to the raw headlines when there is no key / the call fails;
"no news found" is said plainly, nothing is invented).

A stock is alerted once per day per session (public/theme_gap_alerts.json keeps what was sent), so a second run only reports new names.
Telegram uses the same TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID secrets as the breaking-news alerts (chat ids may be comma separated).

    python theme_gap_alerts.py --session post            # send
    python theme_gap_alerts.py --session pre --dry-run   # print only, nothing sent or written
    python theme_gap_alerts.py --session post --threshold 6 --min-volume 100000
"""
import argparse
import html
import json
import logging
import math
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("theme_gap_alerts")

ROOT = Path(__file__).resolve().parent
PUBLIC = ROOT / "public"
STATE_PATH = PUBLIC / "theme_gap_alerts.json"
ET = ZoneInfo("America/New_York")

DEFAULT_THRESHOLD = 8.0        # % move, either direction
DEFAULT_MIN_VOLUME = 20_000    # shares traded in the extended session - filters out single stray prints
MIN_MARKET_CAP = 5e8           # same floor as the rest of the dashboard
KEEP_DAYS = 7
NEWS_HOURS = 36
MAX_STOCKS_WITH_NEWS = 25      # the rest are listed without a reason line (a very wild day must not mean hundreds of requests)
TELEGRAM_LIMIT = 3800          # Telegram's hard limit is 4096 characters per message

FIELDS = {"pre": ("premarket_change", "premarket_volume", "Pre-market"), "post": ("postmarket_change", "postmarket_volume", "After-hours")}


# ── universe ────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def _read(name: str):
    try:
        return json.loads((PUBLIC / name).read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read %s: %s", name, exc)
        return None


def build_universe(etf_rs, thematic, spdr) -> dict[str, dict]:
    """ticker -> {"etfs": [theme ETF tickers that hold it], "themes": [their theme names]} for non-benchmark ETFs only."""
    theme_of = {e["ticker"]: (e.get("fine_theme") or e.get("theme") or "") for e in (etf_rs or {}).get("etfs", []) if not e.get("benchmark")}
    out: dict[str, dict] = {}

    def add(etf: str, ticker: str | None) -> None:
        if not ticker or etf not in theme_of:
            return
        row = out.setdefault(str(ticker).strip(), {"etfs": set(), "themes": set()})
        row["etfs"].add(etf)
        if theme_of[etf]:
            row["themes"].add(theme_of[etf])

    for etf, holdings in ((thematic or {}).get("etf_holdings") or {}).items():
        for h in holdings or []:
            add(etf, h.get("ticker"))
    for etf, holdings in ((spdr or {}).get("etfs") or {}).items():
        for h in holdings or []:
            add(etf, h.get("t"))
    return {t: {"etfs": sorted(v["etfs"]), "themes": sorted(v["themes"])} for t, v in out.items()}


# ── movers ──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def _num(v):
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def pick_movers(rows: list[dict], universe: dict, threshold: float, min_volume: float) -> list[dict]:
    """rows: [{ticker, name, price, change, volume, cap}]. Keeps universe members whose |change| >= threshold with enough volume."""
    out = []
    for r in rows:
        t = r.get("ticker")
        chg, vol, cap = _num(r.get("change")), _num(r.get("volume")) or 0, _num(r.get("cap"))
        if t not in universe or chg is None or abs(chg) < threshold or vol < min_volume:
            continue
        if cap is not None and cap < MIN_MARKET_CAP:
            continue
        out.append({**r, "change": round(chg, 2), "volume": int(vol), "etfs": universe[t]["etfs"], "themes": universe[t]["themes"]})
    out.sort(key=lambda x: -abs(x["change"]))
    return out


def fetch_rows(session: str, tickers: list[str]) -> list[dict]:
    from tradingview_screener import Query, col
    change_f, vol_f, _ = FIELDS[session]
    rows: list[dict] = []
    for i in range(0, len(tickers), 400):
        chunk = tickers[i:i + 400]
        q = (Query().set_markets("america").select("name", "description", "close", change_f, vol_f, "market_cap_basic")
             .where(col("name").isin(chunk)).limit(len(chunk) + 200))
        _, df = q.get_scanner_data()
        for _, r in df.iterrows():
            rows.append({"ticker": str(r["name"]), "name": str(r.get("description") or ""), "price": _num(r.get("close")),
                         "change": r.get(change_f), "volume": r.get(vol_f), "cap": r.get("market_cap_basic")})
    return rows


# ── state (one alert per ticker per session per day) ─────────────────────────────────────────────────────────────────────────────
def load_state() -> dict:
    s = _read("theme_gap_alerts.json") if STATE_PATH.exists() else None
    return s if isinstance(s, dict) and isinstance(s.get("sent"), dict) else {"sent": {}, "alerts": []}


def only_new(state: dict, day: str, session: str, movers: list[dict]) -> list[dict]:
    done = state.get("sent", {}).get(day, {}).get(session, {})
    return [m for m in movers if m["ticker"] not in done]


def remember(state: dict, day: str, session: str, movers: list[dict], now_label: str) -> dict:
    sent = state.setdefault("sent", {})
    sent.setdefault(day, {}).setdefault(session, {}).update({m["ticker"]: m["change"] for m in movers})
    keep = sorted(sent)[-KEEP_DAYS:]
    state["sent"] = {d: sent[d] for d in keep}
    state["alerts"] = [a for a in state.get("alerts", []) if a.get("day") in keep] + [
        {"day": day, "session": session, "time": now_label, "ticker": m["ticker"], "name": m.get("name", ""), "change": m["change"], "price": m.get("price"),
         "volume": m["volume"], "etfs": m["etfs"], "themes": m["themes"], "reason": m.get("reason", "")} for m in movers]
    state["updated"] = now_label
    return state


_KEEP_FIELDS = ("ticker", "name", "change", "price", "volume", "etfs", "themes", "reason")


def store_pending(state: dict, day: str, session: str, movers: list[dict], now_label: str, gemini_error: str = "") -> dict:
    """--defer: keep the alerts (with their reasons) for the morning digest instead of sending them on their own."""
    cur = state.get("pending") if isinstance(state.get("pending"), dict) else {}
    old = cur.get("movers", []) if cur.get("day") == day and cur.get("session") == session else []
    have = {m["ticker"] for m in old}
    new = [{k: m.get(k) for k in _KEEP_FIELDS} for m in movers if m["ticker"] not in have]
    state["pending"] = {"day": day, "session": session, "time": now_label, "gemini_error": gemini_error or "", "movers": old + new}
    return state


def pending_movers(state: dict, day: str, session: str = "pre") -> list[dict]:
    p = state.get("pending") if isinstance(state, dict) else None
    if isinstance(p, dict) and p.get("day") == day and p.get("session") == session:
        return [m for m in p.get("movers", []) if m.get("ticker") not in state.get("sent", {}).get(day, {}).get(session, {})]
    return []


def digest_sent_today(day: str) -> bool:
    try:
        return json.loads((PUBLIC / "morning_digest.json").read_text(encoding="utf-8")).get("last_sent") == day
    except Exception:  # noqa: BLE001
        return False


# ── reasons ─────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def _clean_title(title: str) -> str:
    if " - " in title:
        head, tail = title.rsplit(" - ", 1)
        if len(tail) < 40 and not any(c.isdigit() for c in tail):
            return head.strip()
    return title.strip()


def fetch_headlines(tickers: list[str]) -> dict[str, list[str]]:
    import gapper_service as gs   # reuse its Google News RSS reader
    cutoff = datetime.now(timezone.utc) - timedelta(hours=NEWS_HOURS)
    out: dict[str, list[str]] = {}
    for t in tickers:
        try:
            out[t] = [_clean_title(h["title"]) for h in gs._fetch_google_news(t, cutoff, limit=5)]
        except Exception as exc:  # noqa: BLE001
            logger.warning("news for %s failed: %s", t, exc)
            out[t] = []
    return out


def _json_from(text: str):
    m = re.search(r"\{.*\}", text or "", re.S)
    return json.loads(m.group(0)) if m else {}


GEMINI_ERROR = ""   # why the AI summaries were not used on this run (shown in the message and stored in the state file)


def _short_error(exc: Exception, key: str) -> str:
    text = " ".join(f"{type(exc).__name__}: {exc}".split())
    return (text.replace(key, "***") if key else text)[:160]


def gemini_reasons(movers: list[dict], news: dict[str, list[str]]) -> dict[str, str]:
    global GEMINI_ERROR
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY", "")
    if not movers:
        return {}
    if not key:
        GEMINI_ERROR = "no GEMINI_API_KEY in this run"
        return {}
    try:
        from google import genai
        client = genai.Client(api_key=key)
        blocks = []
        for m in movers:
            heads = "\n".join(f"  - {h}" for h in news.get(m["ticker"], [])) or "  (no headlines found)"
            blocks.append(f"{m['ticker']} ({m['name']}) moved {m['change']:+.1f}% {m['session_label'].lower()}:\n{heads}")
        prompt = (
            "For each stock below, state in ONE short sentence (max 30 words) why it moved, using ONLY the headlines given. "
            "Name the specific event (earnings beat/miss, guidance, upgrade/downgrade, FDA, deal, offering, contract ...) with any numbers in the headlines. "
            "If the headlines do not explain the move, answer exactly: No clear news found. "
            "Never invent facts. Reply with JSON only: {\"TICKER\": \"sentence\", ...}\n\n" + "\n\n".join(blocks))
        resp = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        data = _json_from(resp.text)
        return {str(k).upper(): str(v).strip() for k, v in data.items() if isinstance(v, str) and v.strip()}
    except Exception as exc:  # noqa: BLE001
        GEMINI_ERROR = _short_error(exc, key)
        logger.warning("Gemini reasons failed (%s) - falling back to headlines", GEMINI_ERROR)
        return {}


def attach_reasons(movers: list[dict]) -> None:
    top = movers[:MAX_STOCKS_WITH_NEWS]
    news = fetch_headlines([m["ticker"] for m in top])
    ai = gemini_reasons(top, news)
    for m in movers:
        if m["ticker"] in ai:
            m["reason"] = ai[m["ticker"]]
        elif news.get(m["ticker"]):
            m["reason"] = "Headlines: " + " | ".join(news[m["ticker"]][:2])
        elif m in top:
            m["reason"] = "No clear news found."
        else:
            m["reason"] = ""


# ── message ─────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def _vol(v: int) -> str:
    return f"{v / 1e6:.1f}M" if v >= 1e6 else f"{v / 1e3:.0f}K"


def format_mover_block(m: dict) -> str:
    """One stock as a Telegram HTML block (shared by the stand-alone alert and the morning digest)."""
    arrow = "🟢▲" if m["change"] > 0 else "🔴▼"
    price = f" ${m['price']:.2f}" if m.get("price") else ""
    etfs = ", ".join(m["etfs"][:6]) + (f" +{len(m['etfs']) - 6}" if len(m["etfs"]) > 6 else "")
    theme = f" · {html.escape(', '.join(m['themes'][:2]))}" if m["themes"] else ""
    lines = [f"{arrow} <b>{html.escape(m['ticker'])}</b> {m['change']:+.1f}%{price} · vol {_vol(m['volume'])}",
             f"   ETFs: {html.escape(etfs)}{theme}"]
    if m.get("reason"):
        lines.append(f"   <i>Why:</i> {html.escape(m['reason'])}")
    return "\n".join(lines)


def format_messages(movers: list[dict], session: str, day: str, threshold: float) -> list[str]:
    label = FIELDS[session][2]
    head = f"<b>{'🌙' if session == 'post' else '🌅'} Theme-ETF gaps · {label} · {day}</b>\n{len(movers)} stock(s) held by theme ETFs moved ≥ {threshold:g}%\n"
    blocks = [format_mover_block(m) for m in movers]
    messages, cur = [], head
    for b in blocks:
        if len(cur) + len(b) + 2 > TELEGRAM_LIMIT:
            messages.append(cur)
            cur = f"<b>{label} gaps (continued)</b>\n"
        cur += "\n" + b + "\n"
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


# ── main ────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", choices=["pre", "post"], required=True)
    ap.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    ap.add_argument("--min-volume", type=float, default=DEFAULT_MIN_VOLUME)
    ap.add_argument("--dry-run", action="store_true", help="print the alert, send nothing, write nothing")
    ap.add_argument("--resend", action="store_true",
                    help="TEST: ignore what was already reported, mark the message as a test and remember nothing")
    ap.add_argument("--defer", action="store_true",
                    help="do not send: keep the alerts for the morning digest (falls back to sending when today's digest is already out)")
    args = ap.parse_args(argv)

    universe = build_universe(_read("etf_rs.json"), _read("thematic_data.json"), _read("spdr_holdings.json"))
    if len(universe) < 200:
        logger.error("Universe only has %d tickers - refusing to run on incomplete data", len(universe))
        return 1
    logger.info("Universe: %d stocks held by theme ETFs", len(universe))
    rows = fetch_rows(args.session, sorted(universe))
    if len(rows) < 0.5 * len(universe):
        logger.error("TradingView answered for only %d of %d tickers - not alerting on partial data", len(rows), len(universe))
        return 1
    movers = pick_movers(rows, universe, args.threshold, args.min_volume)
    now = datetime.now(ET)
    day, now_label = now.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d %H:%M ET")
    state = load_state()
    fresh = movers if args.resend else only_new(state, day, args.session, movers)
    logger.info("%d stocks moved >= %g%% (%d new since the last run today)", len(movers), args.threshold, len(fresh))
    if not fresh:
        return 0
    for m in fresh:
        m["session_label"] = FIELDS[args.session][2]
    attach_reasons(fresh)
    if args.defer and not args.resend and not args.dry_run and not digest_sent_today(day):
        state = store_pending(state, day, args.session, fresh, now_label, GEMINI_ERROR)
        STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        logger.info("%d alert(s) kept for the morning digest", len(fresh))
        return 0
    messages = format_messages(fresh, args.session, day, args.threshold)
    if GEMINI_ERROR:   # say so in the message: otherwise raw headlines look like a feature, and the cause is invisible
        messages[-1] += "\n<i>ℹ️ AI summaries unavailable (" + html.escape(GEMINI_ERROR) + ") - showing raw headlines.</i>"
    if args.dry_run:
        print("\n\n".join(re.sub(r"</?[a-z]+>", "", m) for m in messages))
        return 0
    if args.resend:
        messages[0] = "🧪 <b>TEST</b> - repeats today's movers, nothing is recorded\n" + messages[0]
    sent = send_telegram(messages)
    if sent and args.resend:
        return 0
    if sent:                      # only remember what was actually delivered, so a failed send is retried on the next run
        state = remember(state, day, args.session, fresh, now_label)
        state["gemini_error"] = GEMINI_ERROR
        STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        return 0
    logger.error("::error::%d alert(s) found but Telegram did not deliver them (check TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)", len(fresh))
    return 1                      # a red run, not a silent green one: the alert exists but nobody was told


if __name__ == "__main__":
    sys.exit(main())
