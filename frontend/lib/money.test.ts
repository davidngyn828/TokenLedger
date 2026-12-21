import { describe, expect, it } from "vitest";
import { formatMicros, sumMicros, toMicros, usd, usdCompact } from "./money";

describe("money formatting is exact", () => {
  it("parses decimal strings to micro-dollars without float error", () => {
    expect(toMicros("0.000001")).toBe(1n);
    expect(toMicros("15315.780849")).toBe(15_315_780_849n);
    expect(toMicros("-2.5")).toBe(-2_500_000n);
    expect(toMicros(null)).toBe(0n);
  });
  it("formats with grouping and rounds half away from zero", () => {
    expect(usd("1234567.894999")).toBe("$1,234,567.89");
    expect(usd("1234567.895000")).toBe("$1,234,567.90");
    expect(usd("-0.005")).toBe("-$0.01");
    expect(usd("-0.004999")).toBe("$0.00");
    expect(usd("66924.055942", 6)).toBe("$66,924.055942");
    expect(usd("9500", 0)).toBe("$9,500");
  });
  it("sums without the 0.1 + 0.2 problem", () => {
    expect(formatMicros(sumMicros(["0.1", "0.2"]), 6)).toBe("$0.300000");
  });
  it("compacts axis labels", () => {
    expect(usdCompact("1000")).toBe("$1k");
    expect(usdCompact("12345.67")).toBe("$12.3k");
    expect(usdCompact("950")).toBe("$950");
  });
  it("rejects garbage rather than showing NaN", () => {
    expect(() => toMicros("abc")).toThrow();
  });
});
