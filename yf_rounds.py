"""
yf_rounds.py — batched downloads that survive rate limiting
============================================================
Yahoo refuses GitHub's runners for stretches ("429 Too Many Requests"); yfinance then returns the batch with those symbols simply missing.  On
2026-11-29 whole first batches (tickers A-D) vanished that way and two builders published the partial result.  `fetch_in_rounds` asks for the
missing symbols again after a pause, in smaller batches.  Callers must still check how much came back before publishing.
"""
from __future__ import annotations

import logging
import time
from typing import Callable, Optional

logger = logging.getLogger(__name__)


def fetch_in_rounds(symbols: list, fetch_batch: Callable[[list], dict], batch: int = 250, retry_batch: int = 60,
                    waits: tuple = (45, 120), sleep: Callable[[float], None] = time.sleep, log: Optional[logging.Logger] = None) -> dict:
    """`fetch_batch(part)` returns {symbol: data} for the symbols it got.  One full pass, then one more per entry in `waits` (seconds to pause
    first) over whatever is still missing.  Returns everything received; never raises."""
    log = log or logger
    got: dict = {}
    todo = list(symbols)
    for number, wait in enumerate((0, *waits)):
        if not todo:
            break
        if wait:
            log.warning("%d of %d symbols missing - retrying in %ds", len(todo), len(symbols), wait)
            sleep(wait)
        size = batch if number == 0 else retry_batch
        for i in range(0, len(todo), size):
            part = todo[i:i + size]
            try:
                got.update(fetch_batch(part))
            except Exception as exc:        # noqa: BLE001
                log.warning("download batch failed: %s", exc)
            log.info("received %d / %d (pass %d)", len(got), len(symbols), number + 1)
        todo = [s for s in todo if s not in got]
    if todo:
        log.warning("%d of %d symbols still missing after %d passes, e.g. %s", len(todo), len(symbols), len(waits) + 1, todo[:8])
    return got
