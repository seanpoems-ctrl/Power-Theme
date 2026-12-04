import { capPasses, dollarsToB, getMinCapB, setMinCapB, DEFAULT_MIN_CAP_B } from "./minCap";

test("a floor of 0 lets everything through, even a missing cap", () => {
  expect(capPasses(null, 0)).toBe(true);
  expect(capPasses(0.3, 0)).toBe(true);
});
test("a cap must reach the floor; a missing cap does not pass while a floor is set", () => {
  expect(capPasses(5, 5)).toBe(true);
  expect(capPasses(4.99, 5)).toBe(false);
  expect(capPasses(null, 5)).toBe(false);
  expect(capPasses(undefined, 5)).toBe(false);
});
test("dollars convert to billions, null stays null", () => {
  expect(dollarsToB(5e9)).toBe(5);
  expect(dollarsToB(null)).toBeNull();
});
test("the default is 5B and the setting is remembered", () => {
  expect(DEFAULT_MIN_CAP_B).toBe(5);
  setMinCapB(8);
  expect(getMinCapB()).toBe(8);
  expect(localStorage.getItem("stocks_min_cap_b_v1")).toBe("8");
  setMinCapB(-3);
  expect(getMinCapB()).toBe(0);
});
