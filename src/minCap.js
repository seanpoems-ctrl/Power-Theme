// One market-cap floor for every page under Stocks (Scanner drill-down, Long / Short, Focus List, Liquid Leaders, Pullback Watchlist, Gap-Ups, Pre-Market
// Gappers). The user only trades larger companies, so the floor (in $ billions) is set once, in the Stocks sub-menu, and remembered here.
// 0 = no filter. Custom Screener keeps its own Mkt Cap box (its presets define the screen) and is not tied to this.
import React from "react";

const KEY = "stocks_min_cap_b_v1";
export const DEFAULT_MIN_CAP_B = 5;

const load = () => {
  try {
    const raw = localStorage.getItem(KEY);
    if (raw == null) return DEFAULT_MIN_CAP_B;
    const v = parseFloat(raw);
    return Number.isFinite(v) && v >= 0 ? v : DEFAULT_MIN_CAP_B;
  } catch { return DEFAULT_MIN_CAP_B; }
};

let value = load();
const subs = new Set();
const subscribe = fn => { subs.add(fn); return () => subs.delete(fn); };
export const getMinCapB = () => value;
export const setMinCapB = v => {
  const n = Number.isFinite(v) && v >= 0 ? v : 0;
  if (n === value) return;
  value = n;
  try { localStorage.setItem(KEY, String(n)); } catch { /* private mode / quota */ }
  subs.forEach(fn => fn());
};
/** The current floor in $B; every page that uses it re-renders when it changes. */
export const useMinCapB = () => React.useSyncExternalStore(subscribe, getMinCapB, getMinCapB);

/** True when a market cap (in $ billions) clears the floor. A missing cap can't be verified, so it does not pass while a floor is set. */
export const capPasses = (capB, minB) => !(minB > 0) || (Number.isFinite(capB) && capB >= minB);

/** Market cap in $B from a value in dollars (null stays null). */
export const dollarsToB = v => (Number.isFinite(v) ? v / 1e9 : null);

/** The compact "Mkt Cap ≥ [5] B" box shown at the right of the Stocks sub-menu. */
export const MinCapControl = () => {
  const min = useMinCapB();
  const [text, setText] = React.useState(String(min));
  React.useEffect(() => { setText(String(min)); }, [min]);
  return (
    <label className="ml-auto flex items-center gap-1.5 text-[11px] text-zinc-400 whitespace-nowrap"
      title="Market-cap floor for every page under Stocks (Scanner drill-down, Long / Short, Focus List, Liquid Leaders, Pullback Watchlist, Gap-Ups, Pre-Market Gappers). 0 = no filter. Stocks with no market cap on file are hidden while it is set. Custom Screener has its own Mkt Cap box.">
      Mkt Cap ≥
      <input type="number" min="0" step="1" value={text}
        onChange={e => { setText(e.target.value); const v = parseFloat(e.target.value); if (Number.isFinite(v)) setMinCapB(v); else if (e.target.value === "") setMinCapB(0); }}
        className="w-14 px-1.5 py-0.5 text-[12px] font-mono bg-zinc-800/60 border border-zinc-700/50 rounded text-zinc-200 focus:outline-none focus:border-blue-500/50 text-right" />
      <span className="text-zinc-600">B</span>
    </label>
  );
};
