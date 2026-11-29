"""
finviz_screener.py - the tickers matching a Finviz screener filter string.

Used by the Focus List's three Finviz scans (focus_list_scanner.py): short interest and institutional transactions are not in TradingView's screener.

Finviz's current screener (/screener/stocks, 2026-11) is a div grid: one role="row" per stock with the ticker in data-row-key, 20 per page (r=21, 41 ...),
a "N Total" counter, and "0 Total / No stocks match" when nothing passes.  GitHub's runners are sometimes refused (HTTP 403), so the Cloudflare Worker relay
(cloudflare-worker/worker.js) is asked first when FINVIZ_PROXY_URL or TV_PROXY_URL is set.

Anything that is not a readable result list raises FinvizUnavailable - a blocked or redesigned page must never look like "no stocks matched".
"""
import logging
import os
import re
import time

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

SCREENER_URL = "https://finviz.com/screener/stocks"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"}
PAGE_SIZE = 20
MAX_RESULTS = 300       # these scans return a few dozen; far more means Finviz dropped some of the filters


class FinvizUnavailable(RuntimeError):
    """Finviz could not be read, or answered with something that is not the requested screen."""


def parse_page(html: str) -> tuple[list[str], int | None]:
    """Pure (tested). (tickers on the page, total matches or None when the page has no counter)."""
    total = re.search(r"(\d[\d,]*)\s+Total", html)
    rows = BeautifulSoup(html, "html.parser").select('[role="row"][data-row-key]')
    tickers = [r.get("data-row-key", "").strip().upper() for r in rows]
    return [t for t in dict.fromkeys(tickers) if t], int(total.group(1).replace(",", "")) if total else None


def _routes() -> list[tuple[str, dict]]:
    routes: list[tuple[str, dict]] = []
    base = (os.environ.get("FINVIZ_PROXY_URL") or os.environ.get("TV_PROXY_URL") or "").strip().rstrip("/")
    if base.startswith("http"):
        key = os.environ.get("FINVIZ_RELAY_KEY", "").strip()
        routes.append((f"{base}/finviz/screener/stocks", {"x-relay-key": key} if key else {}))
    routes.append((SCREENER_URL, {}))
    return routes


def _fetch_page(query: str, timeout: int = 30) -> tuple[list[str], int]:
    """One result page through the first route that returns a readable list."""
    problem = "no route tried"
    for url, extra in _routes():
        route = "relay" if url != SCREENER_URL else "finviz.com"
        try:
            r = requests.get(f"{url}?{query}", headers={**HEADERS, **extra}, timeout=timeout)
            r.raise_for_status()
            tickers, total = parse_page(r.text)
            if total is not None and (tickers or total == 0):
                return tickers, total
            problem = f"{route}: HTTP {r.status_code} without a result list"
        except Exception as exc:        # noqa: BLE001
            problem = f"{route}: {type(exc).__name__} {getattr(getattr(exc, 'response', None), 'status_code', '')}".strip()
        logger.warning("Finviz screener %s", problem)
    raise FinvizUnavailable(problem)


def screener_tickers(filters: str, pause: float = 1.5) -> list[str]:
    """Every ticker matching `filters` (Finviz's own filter codes, comma separated).  [] means Finviz answered and nothing matched."""
    found: list[str] = []
    for start in range(1, MAX_RESULTS + 1, PAGE_SIZE):
        tickers, total = _fetch_page(f"v=111&ft=4&f={filters}&r={start}")
        if total > MAX_RESULTS:
            raise FinvizUnavailable(f"{total} matches - Finviz probably ignored some filters")
        new = [t for t in tickers if t not in found]
        found.extend(new)
        if len(found) >= total or not new:
            break
        time.sleep(pause)
    if len(found) < total:
        raise FinvizUnavailable(f"only {len(found)} of {total} matches could be read")
    return found
