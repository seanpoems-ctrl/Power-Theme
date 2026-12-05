import React from "react";
import { createPortal } from "react-dom";
import { downloadText, toCsv } from "./screenerExport";

// Screener clipboard (2026-12-05, Custom Screener): collect several screens (Intraday 5%, 1D Up 5%, 1W Up 15% ...) under their own heading, then copy / export them
// together as columns - heading on top, the tickers below it - and keep every export in a dated history to look back at later.
// Stored in this browser's localStorage (the history is not synced between computers; the exported .csv is the portable copy).

export const CLIP_KEY = "screener_clipboard_v1";
export const CLIP_HISTORY_KEY = "screener_clipboard_history_v1";
export const CLIP_HISTORY_MAX = 200;

const readJson = (key, fallback) => { try { const v = JSON.parse(localStorage.getItem(key)); return v == null ? fallback : v; } catch { return fallback; } };
const writeJson = (key, v) => { try { localStorage.setItem(key, JSON.stringify(v)); } catch { /* storage full or unavailable */ } };
const cleanLists = v => (Array.isArray(v) ? v.filter(l => l && typeof l.label === "string" && Array.isArray(l.tickers)) : []);

/** YYYY-MM-DD in the browser's own time zone (the day the user pressed Export). */
export const localDate = (d = new Date()) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
export const localTime = (d = new Date()) => `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;

/**
 * Add a screen to the clipboard. A list with the same heading (any case) is REPLACED in place, so re-adding "1D Up 5%" after a refresh updates it
 * instead of stacking a second copy. Tickers are de-duplicated, order kept.
 */
export function addList(lists, { label, tickers, data = "", added = new Date().toISOString() }) {
  const name = String(label || "").trim();
  const uniq = [...new Set((tickers || []).map(t => String(t).trim()).filter(Boolean))];
  if (!name || !uniq.length) return lists;
  const entry = { label: name, tickers: uniq, data, added };
  const at = lists.findIndex(l => l.label.toLowerCase() === name.toLowerCase());
  if (at < 0) return [...lists, entry];
  const next = lists.slice(); next[at] = entry; return next;
}

export const removeList = (lists, label) => lists.filter(l => l.label !== label);

/** Headings in the first row, each list's tickers underneath; shorter lists are padded with empty cells so the rows line up. */
export function toColumns(lists) {
  const header = lists.map(l => l.label);
  const depth = Math.max(0, ...lists.map(l => l.tickers.length));
  const rows = Array.from({ length: depth }, (_, i) => lists.map(l => l.tickers[i] ?? ""));
  return { header, rows };
}

/** Tab-separated, so pasting into Excel / Google Sheets puts each list in its own column. */
export function toTsv(lists) {
  const { header, rows } = toColumns(lists);
  return [header, ...rows].map(r => r.join("\t")).join("\n");
}

export const toCsvText = lists => { const { header, rows } = toColumns(lists); return toCsv(header, rows); };

/** One saved export: when it was exported (the user's day) and which data the screens were built from. */
export function makeSnapshot(lists, now = new Date()) {
  const data = lists.map(l => l.data).find(Boolean) || "";
  return { id: now.toISOString(), date: localDate(now), time: localTime(now), data, lists: lists.map(l => ({ ...l, tickers: [...l.tickers] })) };
}

/** Newest first; capped. An export made twice in the same minute replaces the earlier one. */
export function addSnapshot(history, snap) {
  const rest = history.filter(h => !(h.date === snap.date && h.time === snap.time));
  return [snap, ...rest].slice(0, CLIP_HISTORY_MAX);
}

export const filenameFor = (snap, ext) => `screener-clipboard-${snap.date}-${snap.time.replace(":", "")}.${ext}`;

// ── UI ──────────────────────────────────────────────────────────────────────────────────────────────────────────────────

const Columns = ({ lists, onRemove = null }) => (
  <div className="flex gap-2 overflow-x-auto pb-1">
    {lists.map(l => (
      <div key={l.label} className="shrink-0 w-28 rounded border border-zinc-800 bg-zinc-950/60">
        <div className="flex items-start justify-between gap-1 px-2 py-1 border-b border-zinc-800">
          <div className="min-w-0">
            <div className="text-[11px] font-semibold text-zinc-200 break-words leading-tight">{l.label}</div>
            <div className="text-[10px] text-zinc-600">{l.tickers.length} tickers</div>
          </div>
          {onRemove && <button type="button" onClick={() => onRemove(l.label)} title={`Remove "${l.label}" from the clipboard`} aria-label={`Remove ${l.label}`} className="text-zinc-600 hover:text-rose-400 text-[12px] leading-none">×</button>}
        </div>
        <div className="max-h-56 overflow-y-auto px-2 py-1 font-mono text-[11px] text-zinc-300 leading-[1.35]">
          {l.tickers.map(t => <div key={t}>{t}</div>)}
        </div>
      </div>
    ))}
  </div>
);

/**
 * `tickers` = the rows currently shown; `getLabel()` = the heading for them (the lit saved preset's name, else a summary of the filters);
 * `dataStamp` = the data's own date, kept with each list ("data 2026-12-04 23:19 ET").
 */
export const ScreenerClipboard = ({ tickers, getLabel, dataStamp = "" }) => {
  const [open, setOpen] = React.useState(false);
  const [lists, setLists] = React.useState(() => cleanLists(readJson(CLIP_KEY, [])));
  const [history, setHistory] = React.useState(() => (Array.isArray(readJson(CLIP_HISTORY_KEY, [])) ? readJson(CLIP_HISTORY_KEY, []).filter(h => h && Array.isArray(h.lists)) : []));
  const [note, setNote] = React.useState("");
  const [showHist, setShowHist] = React.useState(false);
  const [viewId, setViewId] = React.useState(null);
  const box = React.useRef(null);
  const panel = React.useRef(null);
  React.useEffect(() => {
    if (!open) return undefined;
    const away = e => { if (box.current?.contains(e.target) || panel.current?.contains(e.target)) return; setOpen(false); };
    const esc = e => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away); document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", esc); };
  }, [open]);
  const flash = msg => { setNote(msg); setTimeout(() => setNote(""), 3000); };
  const setClip = n => { setLists(n); writeJson(CLIP_KEY, n); };
  const setHist = n => { setHistory(n); writeJson(CLIP_HISTORY_KEY, n); };
  const copy = (text, msg) => { (navigator.clipboard?.writeText(text) || Promise.reject()).then(() => flash(msg)).catch(() => flash("The browser blocked copying")); };

  const uniq = React.useMemo(() => [...new Set(tickers)], [tickers]);
  const add = () => {
    const label = getLabel();
    if (!uniq.length) return;
    const replaced = lists.some(l => l.label.toLowerCase() === String(label).trim().toLowerCase());
    setClip(addList(lists, { label, tickers: uniq, data: dataStamp }));
    flash(`${replaced ? "Updated" : "Added"} "${label}" · ${uniq.length} tickers ✓`);
  };
  const exportAll = () => {
    if (!lists.length) return;
    const snap = makeSnapshot(lists);
    downloadText(filenameFor(snap, "csv"), "﻿" + toCsvText(lists), "text/csv;charset=utf-8");
    setHist(addSnapshot(history, snap));
    flash(`Exported ${lists.length} lists and saved to history (${snap.date}) ✓`);
  };
  const btn = "text-[11px] px-2 py-1 rounded border border-zinc-700 text-zinc-400 hover:text-zinc-200 hover:bg-zinc-800 transition-colors disabled:opacity-40";
  return (
    <div className="relative flex items-center gap-2" ref={box}>
      {note && <span className="text-[11px] text-emerald-300 whitespace-nowrap">{note}</span>}
      <button type="button" disabled={!uniq.length} onClick={add} title="Add the stocks shown to the clipboard under the name of the lit preset (or a summary of the filters)" className={btn}>+ Clipboard</button>
      <button type="button" onClick={() => setOpen(o => !o)} aria-expanded={open} title="Open the clipboard: the saved screens as columns, with Copy / Export and the dated history" className={`${btn} ${lists.length ? "border-blue-500/40 text-blue-300" : ""}`}>Clipboard{lists.length ? ` (${lists.length})` : ""}</button>
      {open && createPortal(
        <div ref={panel} className="fixed left-1/2 top-24 z-[95] -translate-x-1/2 w-[min(860px,80vw)] max-h-[80vh] overflow-y-auto rounded-lg border border-zinc-700 bg-zinc-900 shadow-2xl p-3 space-y-3">
          <div className="flex items-center gap-2 flex-wrap">
            <span className="text-[12px] font-semibold text-zinc-200">Clipboard</span>
            <span className="text-[11px] text-zinc-600">{lists.length ? `${lists.length} list${lists.length > 1 ? "s" : ""}, headings on top, tickers below` : "empty"}</span>
            <div className="ml-auto flex items-center gap-1.5">
              <button type="button" disabled={!lists.length} onClick={() => copy(toTsv(lists), `Copied ${lists.length} lists — paste into Excel / Sheets ✓`)} className={btn} title="Copy all lists, tab-separated: each list becomes a column when pasted into Excel or Google Sheets">Copy all</button>
              <button type="button" disabled={!lists.length} onClick={exportAll} className={btn} title="Download a .csv (one column per list) and keep a copy in the dated history below">Export + save to history</button>
              <button type="button" disabled={!lists.length} onClick={() => { setClip([]); flash("Clipboard cleared"); }} className={btn}>Clear</button>
              <button type="button" onClick={() => setOpen(false)} aria-label="Close the clipboard" className={btn}>✕</button>
            </div>
          </div>
          {lists.length > 0 && <Columns lists={lists} onRemove={label => setClip(removeList(lists, label))} />}
          <div className="border-t border-zinc-800 pt-2">
            <button type="button" onClick={() => setShowHist(s => !s)} className="text-[11px] text-zinc-400 hover:text-zinc-200">{showHist ? "▾" : "▸"} History ({history.length})</button>
            {showHist && (
              <div className="mt-2 space-y-1.5 max-h-80 overflow-y-auto">
                {!history.length && <p className="text-[11px] text-zinc-600">Nothing saved yet — “Export + save to history” keeps each export here, by the date you made it.</p>}
                {history.map(h => (
                  <div key={h.id} className="rounded border border-zinc-800 bg-zinc-950/40 px-2 py-1.5">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-[11px] font-mono text-zinc-200">{h.date} {h.time}</span>
                      {h.data && <span className="text-[10px] text-zinc-600">{h.data}</span>}
                      <span className="text-[11px] text-zinc-500 truncate max-w-[340px]" title={h.lists.map(l => `${l.label} (${l.tickers.length})`).join(", ")}>{h.lists.map(l => `${l.label} (${l.tickers.length})`).join(" · ")}</span>
                      <span className="ml-auto flex items-center gap-1.5">
                        <button type="button" onClick={() => setViewId(v => (v === h.id ? null : h.id))} className="text-[11px] text-blue-400 hover:text-blue-300">{viewId === h.id ? "Hide" : "View"}</button>
                        <button type="button" onClick={() => copy(toTsv(h.lists), `Copied ${h.date} ✓`)} className="text-[11px] text-blue-400 hover:text-blue-300">Copy</button>
                        <button type="button" onClick={() => downloadText(filenameFor(h, "csv"), "﻿" + toCsvText(h.lists), "text/csv;charset=utf-8")} className="text-[11px] text-blue-400 hover:text-blue-300">.csv</button>
                        <button type="button" onClick={() => setHist(history.filter(x => x.id !== h.id))} title="Delete this saved export" aria-label="Delete saved export" className="text-zinc-600 hover:text-rose-400 text-[12px]">×</button>
                      </span>
                    </div>
                    {viewId === h.id && <div className="mt-2"><Columns lists={h.lists} /></div>}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>, document.body)}
    </div>
  );
};
