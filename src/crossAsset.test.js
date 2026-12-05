import { crossAssetMoves, movedAssetNews, CROSS_ASSETS } from "./crossAsset";
import { pickMarketNews, pickCryptoNews } from "./marketNews";

const mc = { btc: { change_pct: -9.12 }, gld: { change_pct: 0.33 }, oil: { change_pct: -1.43 }, dxy: { change_pct: -0.1 } };
const etfs = [{ ticker: "SLV", perf_1d: 0.46 }, { ticker: "UNG", perf_1d: -3.01 }, { ticker: "TLT", perf_1d: 0.8 }, { ticker: "EEM", perf_1d: -2.35 }];

describe("crossAssetMoves", () => {
  test("only instruments past their threshold, biggest first", () => {
    const m = crossAssetMoves(mc, etfs);
    expect(m.map(x => x.key)).toEqual(["btc", "natgas"]);
    expect(m[0].change_pct).toBe(-9.12);
  });
  test("exactly 2.5 % counts, 2.49 % does not", () => {
    expect(crossAssetMoves({ gld: { change_pct: 2.5 } }, []).map(x => x.key)).toEqual(["gold"]);
    expect(crossAssetMoves({ gld: { change_pct: -2.49 } }, [])).toEqual([]);
  });
  test("the dollar and long Treasuries use lower thresholds", () => {
    expect(crossAssetMoves({ dxy: { change_pct: 0.8 } }, []).map(x => x.key)).toEqual(["dollar"]);
    expect(crossAssetMoves({ dxy: { change_pct: 0.6 } }, [])).toEqual([]);
    expect(crossAssetMoves({}, [{ ticker: "TLT", perf_1d: -1.6 }]).map(x => x.key)).toEqual(["treasuries"]);
  });
  test("missing data never throws or fires", () => {
    expect(crossAssetMoves(null, null)).toEqual([]);
    expect(crossAssetMoves({ btc: {} }, [{ ticker: "SLV" }])).toEqual([]);
  });
  test("every ETF rule has a ticker or a market_condition key", () => {
    CROSS_ASSETS.forEach(a => expect(Boolean(a.mc) !== Boolean(a.etf)).toBe(true));
  });
});

describe("headlines for moved assets", () => {
  const now = 1_800_000_000;
  const art = h => ({ headline: h, datetime: now - 3600 });
  test("no moves means no extra pattern", () => {
    expect(movedAssetNews([])).toBeNull();
  });
  test("a crypto headline passes only when Bitcoin moved", () => {
    const a = [art("Bitcoin slides below $50,000 as quantum fears grow")];
    expect(pickMarketNews(a, now)).toEqual([]);
    const extra = movedAssetNews(crossAssetMoves(mc, etfs));
    expect(pickMarketNews(a, now, 6, extra)).toHaveLength(1);
  });
  test("a gold headline stays out when gold did not move", () => {
    const extra = movedAssetNews(crossAssetMoves(mc, etfs));
    expect(pickMarketNews([art("Gold jewellery demand rises in India")], now, 6, extra)).toEqual([]);
  });
  test("listicles stay out even for moved assets", () => {
    const extra = movedAssetNews(crossAssetMoves(mc, etfs));
    expect(pickMarketNews([art("Top 10 things to watch: Bitcoin, Nvidia and more")], now, 6, extra)).toEqual([]);
  });
  test("crypto feed: newest few, de-duplicated, old ones dropped", () => {
    const a = [art("Bitcoin falls"), art("Bitcoin falls"), art("Ether follows"), { headline: "Old", datetime: now - 5 * 86400 }];
    expect(pickCryptoNews(a, now)).toEqual(["Bitcoin falls", "Ether follows"]);
  });
});
