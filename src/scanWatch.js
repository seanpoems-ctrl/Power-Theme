// Pure helpers for Stocks → Scan Watchlist (public/scan_watchlist.json, scan_watchlist_builder.py).
// Row keys: t ticker, ind industry, cap $B, p price, dv today's $ volume, av 10-day avg shares, adv avg $ volume, adr %, chg 1D %, intra open→close %,
// m 1M %, e9d/e9w/e9m above the 9 EMA (day / week / month), ext ATR extension, idx ATR index, tight, b bucket, s superliquid, src {scan: date}.
import { adrDollarVol } from "./adrDollarVol";

export const BUCKETS = ["Leading", "Mediocre", "Lagging", "Unclassified"];
export const SCAN_NAMES = { potent: "Momentum", premarket: "Gap", leader: "1M leader" };
export const NO_FILTERS = { search: "", industry: "", minAdr: "", maxExt: "", minDvM: "", e9d: false, e9w: false, e9m: false, liquid: false, superLiquid: false, tight: false };

const num = v => (v === "" || v == null || !Number.isFinite(Number(v)) ? null : Number(v));

export function matches(row, f) {
  const search = (f.search || "").trim().toLowerCase();
  if (search && !`${row.t} ${row.co || ""} ${row.ind || ""}`.toLowerCase().includes(search)) return false;
  if (f.industry && row.ind !== f.industry) return false;
  const minAdr = num(f.minAdr), maxExt = num(f.maxExt), minDv = num(f.minDvM);
  if (minAdr != null && !(row.adr >= minAdr)) return false;
  if (maxExt != null && !(row.ext != null && row.ext < maxExt)) return false;
  if (minDv != null && !(row.adv >= minDv * 1e6)) return false;
  if ((f.e9d && row.e9d !== true) || (f.e9w && row.e9w !== true) || (f.e9m && row.e9m !== true)) return false;
  if (f.liquid && !(row.adv >= 100e6 && row.av >= 1e6)) return false;
  if (f.superLiquid && !(row.adv >= 500e6)) return false;
  if (f.tight && row.tight !== true) return false;
  return true;
}

/** Newest scan date on the row and the scans that caught it that day. */
export function lastScan(row) {
  const entries = Object.entries(row.src || {});
  if (!entries.length) return { date: "", names: "" };
  const date = entries.map(e => e[1]).sort().at(-1);
  return { date, names: entries.filter(e => e[1] === date).map(e => SCAN_NAMES[e[0]] || e[0]).join(" + ") };
}

export const sortValue = (row, col) =>
  col === "t" ? row.t : col === "ind" ? (row.ind || "") : col === "adrDv" ? adrDollarVol(row.adr, row.adv) : col === "scan" ? lastScan(row).date : row[col];

/** col null = superliquid stocks first, then today's $ volume. Missing values always sort last. */
export function sortRows(rows, col, dir = "desc") {
  return [...rows].sort((a, b) => {
    if (!col) return (b.s ? 1 : 0) - (a.s ? 1 : 0) || (b.dv || 0) - (a.dv || 0) || a.t.localeCompare(b.t);
    const av = sortValue(a, col), bv = sortValue(b, col);
    if (av == null || av === "") return bv == null || bv === "" ? a.t.localeCompare(b.t) : 1;
    if (bv == null || bv === "") return -1;
    const d = typeof av === "string" ? av.localeCompare(bv) : av - bv;
    return (dir === "asc" ? d : -d) || a.t.localeCompare(b.t);
  });
}

/**
 * The numbers on a bucket card. `shown` = the rows after every filter; `all` / `before` = today's and the previous session's rows with only the
 * page-wide rules applied, so "in / out" counts bucket moves and not stocks crossing a filter button.
 */
export function bucketSummary(bucket, shown, all, before) {
  const rows = shown.filter(r => r.b === bucket);
  const industries = {};
  let up = 0, down = 0;
  for (const r of rows) {
    if (r.chg > 0) up += 1; else if (r.chg < 0) down += 1;
    const name = r.ind || "Unknown";
    industries[name] = (industries[name] || 0) + 1;
  }
  let change = null;
  if (before) {
    const was = new Set(before.filter(r => r.b === bucket).map(r => r.t));
    const is = new Set(all.filter(r => r.b === bucket).map(r => r.t));
    const entered = [...is].filter(t => !was.has(t)).length, left = [...was].filter(t => !is.has(t)).length;
    change = { entered, left, net: entered - left };
  }
  return {
    count: rows.length, superliquid: rows.filter(r => r.s).length, up, down, change,
    top: Object.entries(industries).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).slice(0, 3),
  };
}
