import React from "react";

// Shared Copy + Export menu (Custom Screener, Pullback, Gap-Ups, Leadership, NEL ETFs, Stage Movers, Breadth lists): Copy puts the tickers on the clipboard; Export ▾ offers TradingView (tickers-only .txt for its Import list),
// DeepVue (tickers copied to paste into its watchlist Import box - it reads symbols separated by commas, spaces or new lines) and Excel (every column, as a UTF-8 .csv).
// Always the rows currently shown, in the current sort.
export const downloadText = (filename, text, mime = "text/plain") => {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type: mime }));
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
};
export const ScreenerExport = ({ tickers, onExcel, name }) => {
  const [open, setOpen] = React.useState(false);
  const [note, setNote] = React.useState("");
  const box = React.useRef(null);
  React.useEffect(() => {
    if (!open) return undefined;
    const away = e => { if (box.current && !box.current.contains(e.target)) setOpen(false); };
    const esc = e => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away); document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", esc); };
  }, [open]);
  const uniqTickers = React.useMemo(() => [...new Set(tickers)], [tickers]);   // a stock can appear on several rows (Gap-Ups: one per gap event)
  const list = uniqTickers.join(",");
  const flash = msg => { setNote(msg); setTimeout(() => setNote(""), 2500); };
  const copyList = msg => { (navigator.clipboard?.writeText(list) || Promise.reject()).then(() => flash(msg)).catch(() => flash("The browser blocked copying")); };
  const btn = "text-[11px] px-2 py-1 rounded border border-zinc-700 text-zinc-400 hover:text-zinc-200 hover:bg-zinc-800 transition-colors disabled:opacity-40";
  const item = "w-full text-left px-3 py-2 hover:bg-zinc-800 transition-colors";
  const n = uniqTickers.length, rowsN = tickers.length;
  return (
    <div className="flex items-center gap-2" ref={box}>
      {note && <span className="text-[11px] text-emerald-300 whitespace-nowrap">{note}</span>}
      <button type="button" disabled={!n} onClick={() => copyList(`Copied ${n} tickers ✓`)} title="Copy the tickers shown, comma-separated" className={btn}>Copy</button>
      <div className="relative">
        <button type="button" disabled={!n} onClick={() => setOpen(o => !o)} aria-haspopup="menu" aria-expanded={open} className={btn}>Export ▾</button>
        {open && (
          <div role="menu" className="absolute right-0 top-full mt-1 z-30 w-72 rounded-lg border border-zinc-700 bg-zinc-900 shadow-xl text-[11px] overflow-hidden">
            <button type="button" role="menuitem" className={item} onClick={() => { downloadText(`${name}-tradingview-${new Date().toISOString().slice(0, 10)}.txt`, list); setOpen(false); flash(`Saved ${n} tickers for TradingView ✓`); }}>
              <div className="text-zinc-200 font-medium">TradingView</div>
              <div className="text-zinc-500">Tickers only · .txt file · TradingView → Watchlist → Import list</div>
            </button>
            <button type="button" role="menuitem" className={`${item} border-t border-zinc-800`} onClick={() => { copyList(`Copied ${n} tickers for DeepVue ✓`); setOpen(false); }}>
              <div className="text-zinc-200 font-medium">DeepVue</div>
              <div className="text-zinc-500">Tickers only · copied to the clipboard · paste into DeepVue → Watchlist → Import</div>
            </button>
            <button type="button" role="menuitem" className={`${item} border-t border-zinc-800`} onClick={() => { onExcel(); setOpen(false); flash(`Exported ${rowsN} rows to .csv ✓`); }}>
              <div className="text-zinc-200 font-medium">Excel</div>
              <div className="text-zinc-500">Every column · .csv file · opens in Excel</div>
            </button>
          </div>
        )}
      </div>
    </div>
  );
};

/** CSV text from a header row and data rows (every cell quoted). downloadCsv adds the UTF-8 BOM so Excel reads accented names. */
export const toCsv = (header, rows) => [header, ...rows].map(r => r.map(v => `"${String(v ?? "").replace(/"/g, '""')}"`).join(",")).join("\n");
export const downloadCsv = (filename, header, rows) => downloadText(filename, "﻿" + toCsv(header, rows), "text/csv;charset=utf-8");
