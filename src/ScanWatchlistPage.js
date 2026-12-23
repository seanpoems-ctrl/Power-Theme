import React from "react";
import { BUCKETS, NO_FILTERS, matches, sortRows, lastScan, bucketSummary } from "./scanWatch";
import { useMinCapB, capPasses } from "./minCap";
import { withoutDeals, dropDeals } from "./pendingDeals";
import { adrDollarVol, fmtAdrDollarVol, ADR_DVOL_LABEL, ADR_DVOL_TIP } from "./adrDollarVol";
import { ScreenerExport, downloadCsv } from "./screenerExport";
import { ScreenerClipboard } from "./screenerClipboard";

// Stocks → Scan Watchlist: every stock a momentum scan has caught, split into Leading / Mediocre / Lagging by trend (rules in scan_watchlist_builder.py,
// modelled on i-manage-risk.github.io/NEL "Liquid Leadership"). Saved closes come from public/scan_history/<date>.json.

const FILTER_KEY = "scan_watch_filters_v1";
const loadFilters = () => { try { return { ...NO_FILTERS, ...JSON.parse(localStorage.getItem(FILTER_KEY) || "{}"), search: "" }; } catch { return { ...NO_FILTERS }; } };

const getJson = url => fetch(url).then(r => (r.ok ? r.json() : null)).catch(() => null);
const loadFile = path => withoutDeals(getJson(`${process.env.PUBLIC_URL || ""}/${path}?v=${Math.floor(Date.now() / 3600e3)}`),
  (file, deals) => ({ ...file, rows: dropDeals(file.rows, deals, r => r.t), dealsHidden: (file.rows || []).length - dropDeals(file.rows, deals, r => r.t).length }));

const TONE = {
  Leading: { text: "text-emerald-400", border: "border-emerald-500/70", bg: "bg-emerald-500/5" },
  Mediocre: { text: "text-amber-300", border: "border-amber-400/70", bg: "bg-amber-500/5" },
  Lagging: { text: "text-rose-400", border: "border-rose-500/70", bg: "bg-rose-500/5" },
  Unclassified: { text: "text-zinc-200", border: "border-zinc-500/70", bg: "bg-zinc-500/5" },
};
const CHIPS = [["e9d", "> 9D EMA", "Price above the 9-day EMA"], ["e9w", "> 9W EMA", "Price above the 9-week EMA"], ["e9m", "> 9M EMA", "Price above the 9-month EMA"],
  ["liquid", "Liquid · $100M+ / 1M shares+", "30-day average $ volume ≥ $100M and 10-day average volume ≥ 1M shares"], ["superLiquid", "Superliquid · $500M+", "30-day average $ volume ≥ $500M"],
  ["tight", "Tight", "Close above the 9 EMA, last 5 days within 2.5 ATR, today under 1 ATR, and closes bunched (3 days within 2.5 % or 5 within 4 %) on shrinking range"]];

const pct = v => (v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(2)}%`);
const tone = v => (v == null ? "text-zinc-600" : v >= 0 ? "text-emerald-400" : "text-rose-400");
const money = v => (v == null ? "—" : v >= 1e9 ? `$${(v / 1e9).toFixed(1)}B` : `$${Math.round(v / 1e6)}M`);
const extCls = v => (v == null ? "text-zinc-600" : v >= 7 ? "text-rose-400" : v >= 4 ? "text-amber-300" : "text-zinc-300");
const input = "w-full text-[12px] bg-zinc-800/60 border border-zinc-700/50 rounded-md px-2 py-1 text-zinc-200 focus:outline-none focus:border-blue-500/50";

export default function ScanWatchlistPage({ StockCell = null, onMiniCharts = null }) {
  const [latest, setLatest] = React.useState(undefined);     // undefined = loading, null = no file
  const [dates, setDates] = React.useState([]);
  const [date, setDate] = React.useState("");                // "" = the current list
  const [past, setPast] = React.useState(null);
  const [before, setBefore] = React.useState(null);
  const [f, setF] = React.useState(loadFilters);
  const [bucket, setBucket] = React.useState("Leading");
  const [sort, setSort] = React.useState({ col: null, dir: "desc" });
  const minCap = useMinCapB();

  React.useEffect(() => {
    let dead = false;
    loadFile("scan_watchlist.json").then(d => { if (!dead) setLatest(d); });
    getJson(`${process.env.PUBLIC_URL || ""}/scan_history/index.json?v=${Date.now()}`).then(d => { if (!dead) setDates(d?.dates || []); });
    return () => { dead = true; };
  }, []);
  React.useEffect(() => {
    let dead = false;
    setPast(null);
    if (date) loadFile(`scan_history/${date}.json`).then(d => { if (!dead) setPast(d); });
    return () => { dead = true; };
  }, [date]);
  const file = date ? past : latest;
  React.useEffect(() => {
    let dead = false;
    setBefore(null);
    if (file?.baseline) loadFile(`scan_history/${file.baseline}.json`).then(d => { if (!dead) setBefore(d); });
    return () => { dead = true; };
  }, [file?.baseline]);
  React.useEffect(() => { try { localStorage.setItem(FILTER_KEY, JSON.stringify({ ...f, search: "" })); } catch { /* private mode */ } }, [f]);

  const set = patch => setF(prev => ({ ...prev, ...patch }));
  const all = React.useMemo(() => (file?.rows || []).filter(r => capPasses(r.cap, minCap)), [file, minCap]);
  const allBefore = React.useMemo(() => (before ? before.rows.filter(r => capPasses(r.cap, minCap)) : null), [before, minCap]);
  const shown = React.useMemo(() => all.filter(r => matches(r, f)), [all, f]);
  const rows = React.useMemo(() => sortRows(shown.filter(r => r.b === bucket), sort.col, sort.dir), [shown, bucket, sort]);
  const industries = React.useMemo(() => [...new Set(all.map(r => r.ind).filter(Boolean))].sort(), [all]);

  if (latest === undefined) return <p className="text-xs text-zinc-600 italic py-6">Loading the scan watchlist…</p>;
  if (!latest) return <p className="text-xs text-zinc-500 py-6">No scan watchlist yet — it is written by the nightly run (scan_watchlist_builder.py).</p>;

  const at = date ? dates.indexOf(date) : dates.length - 1;
  const goDate = i => { if (i >= 0 && i < dates.length) setDate(i === dates.length - 1 ? "" : dates[i]); };
  const hiddenByCap = (file?.rows?.length || 0) - all.length;
  const filtered = JSON.stringify({ ...f }) !== JSON.stringify(NO_FILTERS);
  const tickers = rows.map(r => r.t);
  const exportCsv = () => downloadCsv(`scan-watchlist-${bucket.toLowerCase()}-${file.session}`,
    ["Ticker", "Company", "Industry", "Bucket", "Superliquid", "Daily $ Vol", "Avg $ Vol", "ADR %", "ATR Index", "ATR Ext", "1D %", "Intraday %", "1M %", "Last scan", "Caught by"],
    rows.map(r => [r.t, r.co, r.ind, r.b, r.s ? "yes" : "", r.dv, r.adv, r.adr, r.idx, r.ext, r.chg, r.intra, r.m, lastScan(r).date, lastScan(r).names]));
  const clipLabel = () => ["Watchlist", bucket, ...CHIPS.filter(([k]) => f[k]).map(c => c[1].split(" · ")[0]), f.industry].filter(Boolean).join(" · ");

  const th = (col, label, align = "text-right", tip) => (
    <th title={tip} onClick={() => setSort(p => ({ col, dir: p.col === col && p.dir === "desc" ? "asc" : "desc" }))}
      className={`${align} px-2 py-2 font-medium cursor-pointer whitespace-nowrap hover:text-zinc-200 ${sort.col === col ? "text-blue-400" : ""}`}>
      {label}{sort.col === col ? (sort.dir === "asc" ? " ▲" : " ▼") : ""}
    </th>
  );

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        <h3 className="text-sm font-semibold text-zinc-100">Scan Watchlist</h3>
        <span className="text-xs text-zinc-500">Every stock a momentum, gap or 1M-leader scan has caught, split by trend</span>
        <div className="ml-auto flex items-center gap-1">
          <button onClick={() => goDate(at - 1)} disabled={at <= 0} title="Previous saved close" className="px-2 py-1 text-xs rounded border border-zinc-700 text-zinc-400 hover:bg-zinc-800 disabled:opacity-30">‹</button>
          <select value={date || dates.at(-1) || ""} onChange={e => goDate(dates.indexOf(e.target.value))} title="Saved close" className="text-[12px] bg-zinc-800 border border-zinc-700 rounded px-2 py-1 text-zinc-200">
            {[...dates].reverse().map(d => <option key={d} value={d}>{d}</option>)}
          </select>
          <button onClick={() => goDate(at + 1)} disabled={at >= dates.length - 1} title="Next saved close" className="px-2 py-1 text-xs rounded border border-zinc-700 text-zinc-400 hover:bg-zinc-800 disabled:opacity-30">›</button>
        </div>
      </div>

      <div className="rounded-lg border border-zinc-800 bg-zinc-900/40 p-3 space-y-2">
        <div className="grid grid-cols-2 md:grid-cols-5 gap-2 text-[11px] text-zinc-500">
          <label>Search<input className={input} value={f.search} onChange={e => set({ search: e.target.value })} placeholder="Ticker, company or industry" /></label>
          <label>Industry<select className={input} value={f.industry} onChange={e => set({ industry: e.target.value })}>
            <option value="">All industries</option>{industries.map(n => <option key={n} value={n}>{n}</option>)}</select></label>
          <label>Minimum ADR %<input type="number" step="0.5" min="0" className={input} value={f.minAdr} onChange={e => set({ minAdr: e.target.value })} placeholder="No minimum" /></label>
          <label>Maximum extension ×<input type="number" step="0.5" className={input} value={f.maxExt} onChange={e => set({ maxExt: e.target.value })} placeholder="No limit" /></label>
          <label>Minimum avg $ vol · $M<input type="number" step="10" min="0" className={input} value={f.minDvM} onChange={e => set({ minDvM: e.target.value })} placeholder="No minimum" /></label>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {CHIPS.map(([k, label, tip]) => (
            <button key={k} title={tip} aria-pressed={f[k]} onClick={() => set({ [k]: !f[k] })}
              className={`text-[11px] px-2.5 py-1 rounded-md border transition-colors ${f[k] ? "bg-blue-500/20 border-blue-500/50 text-blue-300" : "border-zinc-700 text-zinc-400 hover:text-zinc-200"}`}>{label}</button>
          ))}
          {filtered && <button onClick={() => setF({ ...NO_FILTERS })} className="text-[11px] px-2 py-1 text-zinc-500 hover:text-zinc-200 underline">Clear filters</button>}
        </div>
      </div>

      {!file ? <p className="text-xs text-zinc-600 italic py-6">{date ? "Loading that day…" : "No data."}</p> : <>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-zinc-500">
          <span>{shown.length} stocks · close of {file.session}{!date && latest.premarket?.date > file.session ? ` · pre-market gappers added ${latest.premarket.date}` : ""}</span>
          {hiddenByCap > 0 && <span title="The Mkt Cap box at the right of the Stocks menu">{hiddenByCap} hidden by Mkt Cap ≥ ${minCap}B</span>}
          {file.dealsHidden > 0 && <span className="text-amber-400">{file.dealsHidden} pending deals left out</span>}
          {file.baseline && <span className="ml-auto">Bucket changes vs. {file.baseline}</span>}
        </div>

        <div className="grid grid-cols-2 lg:grid-cols-4 gap-2">
          {BUCKETS.map(name => {
            const s = bucketSummary(name, shown, all, allBefore);
            const t = TONE[name], on = bucket === name;
            return (
              <button key={name} onClick={() => setBucket(name)} aria-pressed={on}
                className={`text-left rounded-lg border-t-2 border ${t.border} ${on ? `${t.bg} ring-1 ring-zinc-500/60` : "bg-zinc-900/40 hover:bg-zinc-800/50"} p-3 transition-colors`}>
                <div className={`text-sm font-semibold ${t.text}`}>{name}</div>
                <div className="flex items-baseline gap-2">
                  <span className="text-3xl font-bold font-mono text-zinc-100">{s.count}</span>
                  <span className="text-xs text-zinc-500">stocks</span>
                  <span className="ml-auto text-[11px] font-semibold text-blue-400">{s.superliquid} Superliquid</span>
                </div>
                <div className="flex justify-between gap-2 border-t border-zinc-800 mt-2 pt-1.5 text-[11px]">
                  <div>
                    <div className="text-zinc-500">Bucket change</div>
                    {s.change
                      ? <div><span className={`font-mono font-bold ${s.change.net > 0 ? "text-emerald-400" : s.change.net < 0 ? "text-rose-400" : "text-zinc-200"}`}>{s.change.net > 0 ? "+" : ""}{s.change.net}</span> <span className="text-zinc-500">{s.change.entered} in · {s.change.left} out</span></div>
                      : <div className="text-zinc-600">—</div>}
                  </div>
                  <div className="text-right">
                    <div className="text-zinc-500">1D breadth</div>
                    <div className="font-mono font-bold"><span className="text-emerald-400">{s.up} up</span> <span className="text-rose-400">{s.down} down</span></div>
                  </div>
                </div>
                <div className="border-t border-zinc-800 mt-1.5 pt-1.5 space-y-0.5 min-h-[54px]">
                  {s.top.map(([ind, n]) => <div key={ind} className="flex justify-between gap-2 text-[11px] text-zinc-400"><span className="truncate">{ind}</span><span className="font-mono text-zinc-200">{n}</span></div>)}
                </div>
              </button>
            );
          })}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <h4 className={`text-sm font-semibold ${TONE[bucket].text}`}>{bucket}</h4>
          <span className="text-xs text-zinc-500">{rows.length} stocks</span>
          {sort.col && <button onClick={() => setSort({ col: null, dir: "desc" })} className="text-[11px] text-zinc-500 hover:text-zinc-200 underline">Default order</button>}
          <div className="ml-auto flex items-center gap-2">
            <ScreenerClipboard tickers={tickers} getLabel={clipLabel} dataStamp={`data ${file.session} close`} />
            <ScreenerExport tickers={tickers} onExcel={exportCsv} name={`scan-watchlist-${bucket.toLowerCase()}`} />
            {onMiniCharts && rows.length > 0 && (
              <button onClick={() => onMiniCharts(rows.map(r => ({ ticker: r.t, category: r.ind })), `Scan Watchlist · ${bucket}`)}
                className="text-[11px] font-medium px-2 py-1 rounded border border-zinc-700 text-zinc-400 hover:text-zinc-200 hover:bg-zinc-800 transition-colors">▦ Mini Charts</button>
            )}
          </div>
        </div>

        <div className="rounded-lg border border-zinc-800 overflow-x-auto">
          <table className="w-full text-[12px]">
            <thead className="text-[11px] text-zinc-500 bg-zinc-900/70">
              <tr>
                {th("t", "Ticker", "text-left")}
                {th("ind", "Industry", "text-left")}
                {th("dv", "Daily $ Vol", "text-right", "Today's price × volume. Superliquid = $500M or more")}
                {th("adrDv", ADR_DVOL_LABEL, "text-right", ADR_DVOL_TIP)}
                {th("adr", "ADR%")}
                {th("idx", "ATR Index", "text-right", "Where today's extension ranks among this stock's own past readings on the same side of its 50-day average, −1 to +1. Near +1 = rarely this stretched.")}
                {th("ext", "ATR Ext", "text-right", "Distance from the 50-day average in ATRs (the dashboard's Extension)")}
                {th("chg", "1D %")}
                {th("intra", "Intraday %", "text-right", "Close vs the open")}
                {th("m", "1M %")}
                {th("scan", "Last scan", "text-right", "Which scan caught it most recently")}
              </tr>
            </thead>
            <tbody>
              {rows.map(r => {
                const seen = lastScan(r);
                return (
                  <tr key={r.t} className={`border-t border-zinc-800/60 ${r.s ? "bg-blue-500/10" : "hover:bg-zinc-800/40"}`}>
                    <td className={`px-2 py-1.5 whitespace-nowrap border-l-2 ${r.s ? "border-blue-400" : "border-transparent"}`} title={r.co || ""}>
                      {StockCell ? <StockCell ticker={r.t} /> : <span className="font-mono font-bold">{r.t}</span>}
                      {r.s && <span className="ml-1.5 text-[9px] font-bold uppercase text-blue-400">Superliquid</span>}
                      {r.tight && <span className="ml-1.5 text-[9px] font-bold uppercase text-violet-300">Tight</span>}
                    </td>
                    <td className="px-2 py-1.5 text-zinc-400 max-w-[220px] truncate" title={r.ind || ""}>{r.ind || "—"}</td>
                    <td className="px-2 py-1.5 text-right font-mono text-zinc-200">{money(r.dv)}</td>
                    <td className="px-2 py-1.5 text-right font-mono text-zinc-300">{fmtAdrDollarVol(adrDollarVol(r.adr, r.adv))}</td>
                    <td className="px-2 py-1.5 text-right font-mono text-zinc-300">{r.adr == null ? "—" : `${r.adr.toFixed(1)}%`}</td>
                    <td className={`px-2 py-1.5 text-right font-mono ${tone(r.idx)}`}>{r.idx == null ? "—" : `${r.idx > 0 ? "+" : ""}${r.idx.toFixed(2)}`}</td>
                    <td className={`px-2 py-1.5 text-right font-mono ${extCls(r.ext)}`}>{r.ext == null ? "—" : `${r.ext > 0 ? "+" : ""}${r.ext.toFixed(2)}×`}</td>
                    <td className={`px-2 py-1.5 text-right font-mono ${tone(r.chg)}`}>{pct(r.chg)}</td>
                    <td className={`px-2 py-1.5 text-right font-mono ${tone(r.intra)}`}>{pct(r.intra)}</td>
                    <td className={`px-2 py-1.5 text-right font-mono ${tone(r.m)}`}>{pct(r.m)}</td>
                    <td className="px-2 py-1.5 text-right text-[11px] text-zinc-500 whitespace-nowrap" title={seen.names}>{seen.names} · {seen.date.slice(5)}</td>
                  </tr>
                );
              })}
              {!rows.length && <tr><td colSpan={11} className="px-3 py-6 text-center text-xs text-zinc-600 italic">No {bucket.toLowerCase()} stocks match these filters.</td></tr>}
            </tbody>
          </table>
        </div>
      </>}
    </div>
  );
}
