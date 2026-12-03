// Distance from the 52-week high, for the Custom Screener (Stocks → Custom Screener). Pure helpers so the maths is tested.
// All results are percentages <= 0 (0 = at the high; -73 = 73% below it), or null when an input is missing.

/** Price vs the 52-week high: how far below it the stock is now. */
export const offHigh = (price, high) => (price > 0 && high > 0 ? Math.min(0, (price / high - 1) * 100) : null);

/**
 * Where the stock stood relative to TODAY'S 52-week high at the START of a window.
 * `retPct` is the stock's return over the window (e.g. +33 for 1W); price then = price now ÷ (1 + return).
 * Measured against the current high on purpose (the high that applied back then isn't stored), and capped at 0:
 * a price from before the 52-week window can't be "above the high".
 */
export const gapAtStart = (price, high, retPct) => {
  if (retPct == null || !(price > 0) || !(high > 0)) return null;
  const f = 1 + retPct / 100;
  if (!(f > 0)) return null;
  return Math.min(0, (price / f / high - 1) * 100);
};
