import { offHigh, gapAtStart } from "./highGap";

describe("offHigh", () => {
  it("is how far below the 52-week high the price is", () => {
    expect(offHigh(26.9, 100)).toBeCloseTo(-73.1, 1);
    expect(offHigh(100, 100)).toBe(0);
  });
  it("never goes above 0 and returns null without data", () => {
    expect(offHigh(105, 100)).toBe(0);
    expect(offHigh(null, 100)).toBeNull();
    expect(offHigh(50, null)).toBeNull();
    expect(offHigh(0, 100)).toBeNull();
  });
});

describe("gapAtStart", () => {
  // AXTI-style example: now 73.1% below the high, up 33% over the last week => a week ago it was ~80% below.
  it("measures where the stock stood at the start of the window against today's high", () => {
    expect(gapAtStart(26.9, 100, 33)).toBeCloseTo(-79.8, 1);
    expect(gapAtStart(26.9, 100, -32)).toBeCloseTo(-60.4, 1);   // a month ago it was closer to the high
  });
  it("with a 0% return the gap is unchanged", () => {
    expect(gapAtStart(60, 100, 0)).toBeCloseTo(-40, 5);
  });
  it("is capped at 0 when the price back then was above today's 52-week high (older than the 52-week window)", () => {
    expect(gapAtStart(50, 100, -60)).toBe(0);
  });
  it("returns null for missing or impossible inputs", () => {
    expect(gapAtStart(50, 100, null)).toBeNull();
    expect(gapAtStart(50, null, 10)).toBeNull();
    expect(gapAtStart(50, 100, -100)).toBeNull();
    expect(gapAtStart(50, 100, -150)).toBeNull();
  });
});
