// "Other matters" for the Market Situation write-up: Bitcoin, gold, oil, the dollar and a few more instruments, passed to Gemini ONLY when
// they made a big one-day move (2026-12-05; before this the write-up never saw them, so they appeared only if a headline happened to name them).
//
// Threshold: 2.5 % in a day for commodities, crypto and country funds (the user's rule). Two instruments move far less than that on a normal
// day, so a 2.5 % rule would never fire for them: the US dollar (DXY) uses 0.7 % and long Treasuries (TLT) 1.5 %.
// Sources: market_condition (btc, gld, oil, dxy: nightly scrape) and etf_rs.json perf_1d (the ETFs listed below).

export const CROSS_ASSETS = [
  { key: "btc",        label: "Bitcoin",                   mc: "btc", min: 2.5, news: /bitcoin|crypto|ethereum|\bether\b|quantum/i },
  { key: "gold",       label: "Gold",                      mc: "gld", min: 2.5, news: /\bgold\b|bullion/i },
  { key: "oil",        label: "Crude oil",                 mc: "oil", min: 2.5, news: /\boil\b|crude|\bOPEC\b/i },
  { key: "dollar",     label: "US dollar (DXY)",           mc: "dxy", min: 0.7, news: /dollar index|\bDXY\b|greenback|\bdollar\b/i },
  { key: "silver",     label: "Silver (SLV)",              etf: "SLV",  min: 2.5, news: /\bsilver\b/i },
  { key: "natgas",     label: "Natural gas (UNG)",         etf: "UNG",  min: 2.5, news: /natural gas|\bLNG\b/i },
  { key: "palladium",  label: "Palladium (PALL)",          etf: "PALL", min: 2.5, news: /palladium/i },
  { key: "ether",      label: "Ethereum (ETHA)",           etf: "ETHA", min: 2.5, news: /ethereum|\bether\b|crypto|bitcoin/i },
  { key: "treasuries", label: "Long Treasuries (TLT)",     etf: "TLT",  min: 1.5, news: /treasur|bond yields?|\byields?\b/i },
  { key: "em",         label: "Emerging markets (EEM)",    etf: "EEM",  min: 2.5, news: /emerging market/i },
  { key: "china",      label: "China stocks (FXI)",        etf: "FXI",  min: 2.5, news: /\bChina\b|Chinese|Hang Seng|yuan/i },
];

/**
 * The instruments that moved by at least their threshold today, biggest first.
 *   mc   = thematic_data.json market_condition ({btc: {change_pct}, ...}); etfs = etf_rs.json `etfs` array (may be null).
 * Returns [{ key, name, change_pct, threshold_pct }].
 */
export function crossAssetMoves(mc, etfs) {
  const byTicker = new Map((Array.isArray(etfs) ? etfs : []).map(e => [e.ticker, e]));
  const out = [];
  for (const a of CROSS_ASSETS) {
    const chg = a.mc ? mc?.[a.mc]?.change_pct : byTicker.get(a.etf)?.perf_1d;
    if (!Number.isFinite(chg) || Math.abs(chg) < a.min) continue;
    out.push({ key: a.key, name: a.label, change_pct: +chg.toFixed(2), threshold_pct: a.min });
  }
  return out.sort((x, y) => Math.abs(y.change_pct) - Math.abs(x.change_pct));
}

/** A headline pattern covering ONLY the instruments that moved (null when none), so quiet assets never crowd the news list. */
export function movedAssetNews(moves) {
  const keys = new Set((moves || []).map(m => m.key));
  const parts = CROSS_ASSETS.filter(a => keys.has(a.key)).map(a => a.news.source);
  return parts.length ? new RegExp(parts.join("|"), "i") : null;
}

/** Shared fetch of etf_rs.json (the page loads it elsewhere too; this one is only for the daily moves). */
let _etfRs = null;
export function loadEtfRsEtfs() {
  if (!_etfRs) {
    _etfRs = fetch(`${process.env.PUBLIC_URL || ""}/etf_rs.json?v=${Date.now()}`)
      .then(r => (r.ok ? r.json() : null))
      .then(j => j?.etfs || null)
      .catch(() => null);
  }
  return _etfRs;
}
