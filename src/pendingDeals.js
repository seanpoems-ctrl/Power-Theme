// Stocks pinned under a pending cash takeover offer (public/pending_deals.json, written by deal_filter.py) are not tradeable setups, so EVERY list of
// stocks leaves them out. This is the one place that does it for the page: each loader passes its file through one of the strip* functions, which also
// covers files built before a deal was registered and old snapshots. Deliberate lookups (search, the stock panel, the Stock Screener's "Deals shown"
// toggle, your journal and Stalk / Focus marks) still show them.

const key = t => String(t ?? "").trim().toUpperCase().replace(/-/g, ".");   // BRK-B and BRK.B are one stock

export const dealSet = file => new Set(Object.keys(file?.deals || {}).map(key));
export const isDeal = (deals, ticker) => !!deals?.has(key(ticker));

let _p = null, _at = 0;
/** Shared fetch of the registry, refreshed hourly. An unreadable file means "nothing to hide" (the nightly builders filter as well). */
export const loadPendingDeals = () => {
  if (!_p || Date.now() - _at > 3600e3) {
    _at = Date.now();
    _p = fetch(`${process.env.PUBLIC_URL || ""}/pending_deals.json?v=${_at}`).then(r => (r.ok ? r.json() : null)).then(dealSet).catch(() => new Set());
  }
  return _p;
};

/** `promise` of a parsed data file -> the same file with the deal stocks removed by `strip(file, deals)`. */
export const withoutDeals = (promise, strip) =>
  Promise.all([promise, loadPendingDeals()]).then(([file, deals]) => (file && deals.size ? strip(file, deals) : file));

export const dropDeals = (rows, deals, tickerOf = r => r?.ticker) =>
  (Array.isArray(rows) && deals?.size ? rows.filter(r => !isDeal(deals, tickerOf(r))) : rows);

const mapValues = (obj, fn) => (obj ? Object.fromEntries(Object.entries(obj).map(([k, v]) => [k, fn(v)])) : obj);
/** { name: [rows] } -> the same without deal stocks. */
export const dropFromGroups = (groups, deals, tickerOf) => mapValues(groups, rows => dropDeals(rows, deals, tickerOf));

// The builders list what they already removed in `pending_deals_hidden`; add what was removed here so the page's note stays complete.
const noteHidden = (before, deals) => {
  const found = new Set(before || []);
  return rows => { for (const r of rows || []) if (isDeal(deals, r?.ticker)) found.add(r.ticker); return [...found].sort(); };
};

/** A file whose stock list sits under `field` (screener, universe, pullback, gappers, breadth lists). */
export const stripList = (file, deals, field = "stocks") => {
  const rows = file?.[field];
  if (!Array.isArray(rows)) return file;
  return { ...file, [field]: dropDeals(rows, deals), pending_deals_hidden: noteHidden(file.pending_deals_hidden, deals)(rows) };
};

export const stripThematic = (file, deals) => {
  const themes = list => list && list.map(t => ({ ...t, subthemes: (t.subthemes || []).map(s => ({ ...s, stocks: dropDeals(s.stocks || [], deals) })) }));
  return { ...file, themes: themes(file.themes), heatmap_themes: themes(file.heatmap_themes), etf_holdings: dropFromGroups(file.etf_holdings, deals) };
};

export const stripFocus = (file, deals) => {
  const hidden = noteHidden(file.pending_deals_hidden, deals);
  let all = file.pending_deals_hidden || [];
  const clean = scan => { if (!scan?.stocks) return scan; all = hidden(scan.stocks); return { ...scan, stocks: dropDeals(scan.stocks, deals) }; };
  const scans = (file.scans || []).map(clean);
  const scanResult = clean(file.scan_result);
  return { ...file, scans, scan_result: scanResult, pending_deals_hidden: all };
};

/** leadership.json and its daily snapshots: { leaders: { "1M": [...] }, super_leaders: {...} } */
export const stripLeadership = (file, deals) => {
  const hidden = noteHidden(file.pending_deals_hidden, deals);
  let all = file.pending_deals_hidden || [];
  const out = { ...file };
  for (const k of ["leaders", "super_leaders"]) {
    if (!file[k]) continue;
    for (const rows of Object.values(file[k])) all = hidden(rows);
    out[k] = dropFromGroups(file[k], deals);
  }
  return { ...out, pending_deals_hidden: all };
};

export const stripEarningsGaps = (file, deals) =>
  ({ ...file, seasons: (file.seasons || []).map(s => ({ ...s, events: dropDeals(s.events || [], deals, e => e.t) })) });

/** qqq_contribution.json: only the "biggest movers" names go; the theme and fund totals describe the fund and stay as they are. */
export const stripQqqMovers = (file, deals) =>
  ({ ...file, funds: mapValues(file.funds, f => ({ ...f, themes: (f.themes || []).map(t => ({ ...t, top: dropDeals(t.top || [], deals, r => r[0]) })) })) });
