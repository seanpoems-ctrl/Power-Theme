import { matches, sortRows, lastScan, bucketSummary, NO_FILTERS } from "./scanWatch";

const row = over => ({ t: "A", co: "Alpha", ind: "Steel", adr: 4, ext: 2, adv: 2e8, av: 2e6, dv: 3e8, e9d: true, e9w: false, e9m: true, tight: false, b: "Leading", s: false, chg: 1, src: { potent: "2026-12-22" }, ...over });
const f = over => ({ ...NO_FILTERS, ...over });

test("filters", () => {
  expect(matches(row(), f({}))).toBe(true);
  expect(matches(row(), f({ search: "alph" }))).toBe(true);
  expect(matches(row(), f({ industry: "Banks" }))).toBe(false);
  expect(matches(row(), f({ minAdr: "5" }))).toBe(false);
  expect(matches(row(), f({ maxExt: "4" }))).toBe(true);
  expect(matches(row({ ext: null }), f({ maxExt: "4" }))).toBe(false);
  expect(matches(row(), f({ minDvM: "300" }))).toBe(false);
  expect(matches(row(), f({ e9d: true, e9m: true }))).toBe(true);
  expect(matches(row(), f({ e9w: true }))).toBe(false);
  expect(matches(row(), f({ liquid: true }))).toBe(true);
  expect(matches(row({ av: 5e5 }), f({ liquid: true }))).toBe(false);
  expect(matches(row(), f({ superLiquid: true }))).toBe(false);
  expect(matches(row(), f({ tight: true }))).toBe(false);
});

test("default order is superliquid first, then today's dollar volume; blanks sort last", () => {
  const rows = [row({ t: "BIG", dv: 9e8 }), row({ t: "SUP", dv: 6e8, s: true }), row({ t: "SML", dv: 1e8, ext: null })];
  expect(sortRows(rows, null).map(r => r.t)).toEqual(["SUP", "BIG", "SML"]);
  expect(sortRows(rows, "ext", "asc").map(r => r.t).at(-1)).toBe("SML");
});

test("last scan names every scan on the newest date", () => {
  expect(lastScan(row({ src: { potent: "2026-12-22", leader: "2026-12-22", premarket: "2026-12-01" } }))).toEqual({ date: "2026-12-22", names: "Momentum + 1M leader" });
});

test("bucket summary counts moves against the previous session", () => {
  const all = [row({ t: "A" }), row({ t: "B", chg: -1, s: true }), row({ t: "C", b: "Lagging" })];
  const before = [row({ t: "A" }), row({ t: "C" })];
  const s = bucketSummary("Leading", all, all, before);
  expect(s).toMatchObject({ count: 2, superliquid: 1, up: 1, down: 1, change: { entered: 1, left: 1, net: 0 }, top: [["Steel", 2]] });
  expect(bucketSummary("Leading", all, all, null).change).toBeNull();
});
