import sys; sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows encoding fix
"""
validate_data.py — Post-scrape data quality gate.

Checks that every breadth filter JSON file has a minimum viable stock count.
Exits with code 1 (fails the GitHub Actions step) if any critical check fails,
so the deployment is blocked and the team sees a loud failure instead of silent
empty data reaching production.

Run after breadth_stocks_builder.py:
    python validate_data.py
"""
import json
import sys
from pathlib import Path

PUBLIC_DIR = Path(__file__).parent / "public"

# Minimum stocks each filter must have for the data to be considered valid.
# These are conservative floors — on a normal trading day counts are much higher.
MIN_COUNTS: dict[str, int] = {
    "up4":         1,   # quiet / half sessions are real: 2026-11-27 had exactly 1 stock down 4% (checked against every liquid stock)
    "dn4":         0,
    "up25q":       5,
    "dn25q":       5,
    "up25m":       3,
    "dn25m":       3,
    "up50m":       1,
    "dn50m":       0,   # 0 is valid in bull markets — stocks down 50%+ monthly are genuinely rare
    "up13_34":     5,
    "dn13_34":     5,
    "atr_ext":     1,   # 10x-ATR-extended stocks are rare and thin out after a pullback: 7 → 5 → 4 over
                        # 27-30 Nov 2026, so a floor of 5 raised a false warning (10 did the same earlier).
                        # 1 still catches an empty list; a failed pull is caught by ok=False.
    "above50dma":  1,   # ≥50% above the 50-day MA is an extreme threshold — the recent
                        # archive shows 4-6 stocks on every normal day, never near 10
}


def main() -> None:
    failures: list[str] = []
    warnings: list[str] = []

    for fkey, min_n in MIN_COUNTS.items():
        path = PUBLIC_DIR / f"breadth_stocks_{fkey}.json"

        if not path.exists():
            failures.append(f"MISSING FILE: {path.name}")
            continue

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            failures.append(f"CORRUPT JSON: {path.name}: {exc}")
            continue

        count  = data.get("count", 0)
        ok     = data.get("ok", False)
        source = data.get("source", "finviz")

        if not ok:
            failures.append(f"NOT OK: {fkey} — ok=False [source: {source}]")
            continue

        if count < min_n:
            failures.append(
                f"LOW COUNT: {fkey} has {count} stocks (min {min_n}) [source: {source}]"
            )
        else:
            src_tag = f" [{source}]" if source != "finviz" else ""
            print(f"  OK  {fkey:12s}: {count:4d} stocks{src_tag}")
            if source == "tv_fallback":
                warnings.append(
                    f"{fkey}: used the TradingView APPROXIMATION ({count} stocks) — "
                    "Yahoo price history could not be read for most of the universe"
                )

    # ── Thematic data completeness ───────────────────────────────────────────
    # The scraper builds theme_rankings (light) separately from the hierarchical
    # `themes` (per-stock detail). A broken Finviz quote-page parse silently
    # empties `themes` while theme_rankings stays populated — which blanks Leading
    # Themes, Clean Bases and Short Candidates. Guard against shipping empty themes.
    tpath = PUBLIC_DIR / "thematic_data.json"
    if tpath.exists():
        try:
            td = json.loads(tpath.read_text(encoding="utf-8"))
            n_themes = len(td.get("themes", []))
            n_stocks = sum(len(s.get("stocks", []))
                           for t in td.get("themes", [])
                           for s in t.get("subthemes", []))
            if n_themes == 0:
                failures.append("THEMATIC: themes[] is EMPTY — per-stock theme drill failed "
                                "(check _tv_batch_detail / TradingView)")
            elif n_stocks < 100:
                failures.append(f"THEMATIC: only {n_stocks} stocks across {n_themes} themes "
                                "(need ≥100 — per-stock detail step degraded)")
            else:
                print(f"  OK  {'thematic':12s}: {n_themes} themes, {n_stocks} stocks")
        except json.JSONDecodeError as exc:
            failures.append(f"CORRUPT JSON: thematic_data.json: {exc}")

    if warnings:
        print("\nWARNINGS (non-fatal):")
        for w in warnings:
            print(f"  ⚠  {w}")

    if failures:
        print("\nDATA QUALITY FAILURES:")
        for f in failures:
            print(f"  ✗  {f}")
        print(
            "\nPossible causes: TradingView screener or Yahoo price download failed. "
            "Check breadth_stocks_builder.py logs above."
        )
        sys.exit(1)
    else:
        print("\nAll data quality checks passed.")


if __name__ == "__main__":
    main()
