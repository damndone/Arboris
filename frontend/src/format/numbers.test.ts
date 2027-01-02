import { describe, expect, it } from "vitest";

import { formatCount, formatEstimate, formatInterval, formatPValue, groupCounts } from "./numbers";

describe("formatEstimate", () => {
  it("keeps about four significant digits", () => {
    expect(formatEstimate(0.9928945017762245)).toBe("0.9929");
    expect(formatEstimate(0.048964733752123804)).toBe("0.04896");
    expect(formatEstimate(-12.3456)).toBe("-12.35");
  });

  it("does not round away the digits of a large number", () => {
    expect(formatEstimate(33762.3)).toBe("33,762");
    expect(formatEstimate(-1234.56)).toBe("-1,235");
  });

  it("uses scientific notation for tiny non-zero values", () => {
    expect(formatEstimate(0.0000321)).toBe("3.21e-5");
    expect(formatEstimate(0)).toBe("0");
  });

  it("shows a dash for missing or non-finite values", () => {
    expect(formatEstimate(null)).toBe("—");
    expect(formatEstimate(undefined)).toBe("—");
    expect(formatEstimate(Number.NaN)).toBe("—");
    expect(formatEstimate(Number.POSITIVE_INFINITY)).toBe("—");
  });
});

describe("formatPValue", () => {
  it("never shows a p-value of zero", () => {
    expect(formatPValue(0)).toBe("< 0.001");
    expect(formatPValue(0.000046)).toBe("< 0.001");
  });

  it("shows three decimals otherwise", () => {
    expect(formatPValue(0.0123)).toBe("0.012");
    expect(formatPValue(0.7091)).toBe("0.709");
    expect(formatPValue(1)).toBe("1.000");
  });

  it("shows a dash for missing values", () => {
    expect(formatPValue(null)).toBe("—");
    expect(formatPValue(Number.NaN)).toBe("—");
  });
});

describe("formatInterval", () => {
  it("formats both ends with the estimate rule", () => {
    expect(formatInterval(0.8969253871094691, 1.08886361644298)).toBe("[0.8969, 1.089]");
  });

  it("shows a dash when either end is missing", () => {
    expect(formatInterval(null, 1)).toBe("—");
    expect(formatInterval(0.1, undefined)).toBe("—");
  });
});

it("rejects reversed intervals instead of swapping the limits", () => {
  expect(formatInterval(2, 1)).toBe("—");
});

describe("counts", () => {
  it("writes every count with the same grouping", () => {
    expect(formatCount(3200)).toBe("3,200");
    expect(formatCount(0)).toBe("0");
    expect(formatCount(undefined)).toBe("—");
  });

  it("groups only the sample counts inside a ready-made line", () => {
    expect(groupCounts("Raw: 3200 rows × 14 cols")).toBe("Raw: 3,200 rows × 14 cols");
    expect(groupCounts("ols_clustered (n=3200) · Run e83eda54")).toBe("ols_clustered (n=3,200) · Run e83eda54");
    expect(groupCounts("year_2020 · from 2015 to 2023 · 999 rows")).toBe("year_2020 · from 2015 to 2023 · 999 rows");
    expect(groupCounts("n=3200.5 · 12,500 rows")).toBe("n=3200.5 · 12,500 rows");
  });
});
