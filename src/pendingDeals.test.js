import { dealSet, dropDeals, isDeal, stripEarningsGaps, stripFocus, stripLeadership, stripList, stripQqqMovers, stripThematic } from "./pendingDeals";

const deals = dealSet({ deals: { INSM: {}, BILL: {}, "MOG.A": {} } });
const rows = (...t) => t.map(ticker => ({ ticker }));
const names = list => list.map(r => r.ticker);

test("registry tickers match either class-share spelling", () => {
  expect(isDeal(deals, "insm")).toBe(true);
  expect(isDeal(deals, "MOG-A")).toBe(true);
  expect(isDeal(deals, "AAPL")).toBe(false);
  expect(dealSet(null).size).toBe(0);
  const same = rows("INSM");
  expect(dropDeals(same, new Set())).toBe(same);
});

test("a stock list keeps a complete note of what was left out", () => {
  const out = stripList({ stocks: rows("AAPL", "INSM"), pending_deals_hidden: ["BRZE"] }, deals);
  expect(names(out.stocks)).toEqual(["AAPL"]);
  expect(out.pending_deals_hidden).toEqual(["BRZE", "INSM"]);
  expect(names(stripList({ gappers: rows("BILL", "NVDA") }, deals, "gappers").gappers)).toEqual(["NVDA"]);
});

test("themes, heatmap themes and ETF holdings", () => {
  const out = stripThematic({
    themes: [{ name: "A", subthemes: [{ name: "s", stocks: rows("INSM", "AAPL") }] }],
    heatmap_themes: [{ name: "B", subthemes: [{ stocks: rows("BILL") }] }],
    etf_holdings: { XBI: rows("INSM", "MRNA") }, last_updated: "x",
  }, deals);
  expect(names(out.themes[0].subthemes[0].stocks)).toEqual(["AAPL"]);
  expect(out.heatmap_themes[0].subthemes[0].stocks).toEqual([]);
  expect(names(out.etf_holdings.XBI)).toEqual(["MRNA"]);
  expect(out.last_updated).toBe("x");
});

test("focus list scans and the combined result", () => {
  const out = stripFocus({ scans: [{ key: "a", stocks: rows("BILL", "KYMR") }], scan_result: { stocks: rows("INSM", "BILL", "U") } }, deals);
  expect(names(out.scans[0].stocks)).toEqual(["KYMR"]);
  expect(names(out.scan_result.stocks)).toEqual(["U"]);
  expect(out.pending_deals_hidden).toEqual(["BILL", "INSM"]);
});

test("leader lists, gap-ups and QQQ movers", () => {
  const lead = stripLeadership({ leaders: { "1M": rows("INSM", "U") }, super_leaders: { "1M": rows("BILL") } }, deals);
  expect(names(lead.leaders["1M"])).toEqual(["U"]);
  expect(lead.super_leaders["1M"]).toEqual([]);
  expect(lead.pending_deals_hidden).toEqual(["BILL", "INSM"]);
  const gaps = stripEarningsGaps({ seasons: [{ key: "q", events: [{ t: "INSM" }, { t: "ANF" }] }] }, deals);
  expect(gaps.seasons[0].events).toEqual([{ t: "ANF" }]);
  const qqq = stripQqqMovers({ funds: { QQQ: { total: { w: 99 }, themes: [{ w: 5, top: [["INSM", 1], ["NVDA", 2]] }] } } }, deals);
  expect(qqq.funds.QQQ.themes[0]).toEqual({ w: 5, top: [["NVDA", 2]] });
  expect(qqq.funds.QQQ.total).toEqual({ w: 99 });
});
