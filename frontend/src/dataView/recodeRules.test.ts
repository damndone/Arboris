import { describe, expect, it } from "vitest";

import { parseRecodeRules } from "./recodeRules";

describe("parseRecodeRules", () => {
  it("parses ranges, values, missing, else and copy", () => {
    expect(parseRecodeRules("18..29 = 1\n30..49=2\n-9..-1 = missing\nbj = north\nmissing = 9\nelse = copy")).toEqual([
      { from: { low: 18, high: 29 }, to: 1 },
      { from: { low: 30, high: 49 }, to: 2 },
      { from: { low: -9, high: -1 }, to: null },
      { from: "bj", to: "north" },
      { from: "missing", to: 9 },
      { from: "else", to: "copy" },
    ]);
  });

  it("keeps a code with leading zeros as text", () => {
    expect(parseRecodeRules("007 = 012\n0 = 0.5\n-0.5 = 10")).toEqual([
      { from: "007", to: "012" },
      { from: 0, to: 0.5 },
      { from: -0.5, to: 10 },
    ]);
  });

  it("sends a whole number the browser would round as text", () => {
    expect(parseRecodeRules("9007199254740993 = 9007199254740995\n9007199254740991 = 1")).toEqual([
      { from: "9007199254740993", to: "9007199254740995" },
      { from: 9007199254740991, to: 1 },
    ]);
    expect(() => parseRecodeRules("1..9007199254740993 = 1")).toThrow(/too large to enter exactly/);
  });

  it("refuses unusable text", () => {
    expect(() => parseRecodeRules("")).toThrow(/at least one/);
    expect(() => parseRecodeRules("18..29")).toThrow(/from = to/);
    expect(() => parseRecodeRules("29..18 = 1")).toThrow(/backwards/);
    expect(() => parseRecodeRules("5 = ")).toThrow(/both sides/);
  });
});

it.each(["3 = 9007199254740993.0", "-9007199254740993.0 = 1", "1..9007199254740993.5 = 2"])(
  "refuses decimals beyond browser precision before submission for %s",
  (rule) => expect(() => parseRecodeRules(rule)).toThrow(/too large to enter exactly/),
);
