import { addList, removeList, toColumns, toTsv, toCsvText, makeSnapshot, addSnapshot, localDate, filenameFor, CLIP_HISTORY_MAX } from "./screenerClipboard";

const L = (label, tickers, data = "") => ({ label, tickers, data, added: "x" });

describe("addList", () => {
  test("adds a list, de-duplicates tickers, keeps order", () => {
    const r = addList([], { label: "1D Up 5%", tickers: ["NVDA", "AMD", "NVDA", " MU "] });
    expect(r).toHaveLength(1);
    expect(r[0].tickers).toEqual(["NVDA", "AMD", "MU"]);
  });
  test("the same heading (any case) replaces the list in place", () => {
    let r = addList([], { label: "1D Up 5%", tickers: ["A"] });
    r = addList(r, { label: "1W Up 15%", tickers: ["B"] });
    r = addList(r, { label: "1d up 5%", tickers: ["C", "D"] });
    expect(r.map(l => l.label)).toEqual(["1d up 5%", "1W Up 15%"]);
    expect(r[0].tickers).toEqual(["C", "D"]);
  });
  test("an empty heading or empty list changes nothing", () => {
    const base = [L("x", ["A"])];
    expect(addList(base, { label: "  ", tickers: ["A"] })).toBe(base);
    expect(addList(base, { label: "y", tickers: [] })).toBe(base);
  });
});

describe("layout", () => {
  const lists = [L("Intraday 5%", ["A", "B", "C"]), L("1W Up 15%", ["D"])];
  test("headings first, tickers below, shorter lists padded", () => {
    expect(toColumns(lists)).toEqual({ header: ["Intraday 5%", "1W Up 15%"], rows: [["A", "D"], ["B", ""], ["C", ""]] });
  });
  test("tsv puts each list in its own column", () => {
    expect(toTsv(lists)).toBe("Intraday 5%\t1W Up 15%\nA\tD\nB\t\nC\t");
  });
  test("csv quotes every cell", () => {
    expect(toCsvText(lists).split("\n")[0]).toBe('"Intraday 5%","1W Up 15%"');
  });
  test("remove by heading", () => {
    expect(removeList(lists, "1W Up 15%").map(l => l.label)).toEqual(["Intraday 5%"]);
  });
  test("nothing in the clipboard gives an empty sheet", () => {
    expect(toColumns([])).toEqual({ header: [], rows: [] });
  });
});

describe("history", () => {
  const now = new Date(2026, 11, 6, 7, 5);   // 6 Dec 2026 07:05 local
  test("snapshot carries the export day, time and the data stamp", () => {
    const s = makeSnapshot([L("a", ["A"], "data 2026-12-04 23:19 ET")], now);
    expect(s.date).toBe("2026-12-06");
    expect(s.time).toBe("07:05");
    expect(s.data).toBe("data 2026-12-04 23:19 ET");
    expect(filenameFor(s, "csv")).toBe("screener-clipboard-2026-12-06-0705.csv");
  });
  test("a snapshot is a copy: later edits to the clipboard don't change it", () => {
    const lists = [L("a", ["A"])];
    const s = makeSnapshot(lists, now);
    lists[0].tickers.push("B");
    expect(s.lists[0].tickers).toEqual(["A"]);
  });
  test("newest first; same minute replaces; capped", () => {
    const a = makeSnapshot([L("a", ["A"])], new Date(2026, 11, 6, 7, 5));
    const b = makeSnapshot([L("b", ["B"])], new Date(2026, 11, 6, 7, 5, 30));
    const c = makeSnapshot([L("c", ["C"])], new Date(2026, 11, 7, 7, 5));
    expect(addSnapshot(addSnapshot([], a), b).map(h => h.lists[0].label)).toEqual(["b"]);
    expect(addSnapshot(addSnapshot([], a), c).map(h => h.date)).toEqual(["2026-12-07", "2026-12-06"]);
    const many = Array.from({ length: CLIP_HISTORY_MAX + 5 }, (_, i) => ({ ...a, id: String(i), date: `d${i}`, time: "00:00" }));
    expect(addSnapshot(many, c)).toHaveLength(CLIP_HISTORY_MAX);
  });
  test("localDate pads month and day", () => {
    expect(localDate(new Date(2026, 0, 3))).toBe("2026-01-03");
  });
});
