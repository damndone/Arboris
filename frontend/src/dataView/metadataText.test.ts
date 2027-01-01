import { describe, expect, it } from "vitest";

import {
  formatMissingCodes,
  formatValueLabels,
  matchesMissingCode,
  parseMissingCodes,
  parseValueLabels,
  valueLabelFor,
} from "./metadataText";

describe("metadata text", () => {
  it("round-trips value labels", () => {
    const labels = { "1": "北方", "2": "South side" };
    expect(parseValueLabels(formatValueLabels(labels))).toEqual(labels);
    expect(parseValueLabels("")).toEqual({});
  });

  it("refuses malformed value labels", () => {
    expect(() => parseValueLabels("1 North")).toThrow(/value = label/);
    expect(() => parseValueLabels("1 = ")).toThrow(/both/);
    expect(() => parseValueLabels("1 = a; 1 = b")).toThrow(/twice/);
  });

  it("parses codes, negative numbers and ranges", () => {
    expect(parseMissingCodes("-99, 999, 900..999, NA, -9..-1")).toEqual([
      -99, 999, { low: 900, high: 999 }, "NA", { low: -9, high: -1 },
    ]);
    expect(formatMissingCodes([-99, { low: 900, high: 999 }])).toBe("-99, 900..999");
    expect(() => parseMissingCodes("10..1")).toThrow(/backwards/);
  });

  it("matches values the way the server does", () => {
    const codes = parseMissingCodes("-99, 900..999, NA");
    expect([-99, 950, 12, "NA", null].map((value) => matchesMissingCode(value, codes))).toEqual([
      true, true, false, true, false,
    ]);
    expect(valueLabelFor(2, { "2": "South" })).toBe("South");
    expect(valueLabelFor("x", { "2": "South" })).toBeUndefined();
  });
});

describe("exact missing codes", () => {
  it("keeps even quoted text and historical scalar codes literal for strings", () => {
    const codes = [" 7", "7 ", "a,b", '"a"', "900..999"];
    expect(parseMissingCodes(formatMissingCodes(codes), "string")).toEqual(codes);
    expect(parseMissingCodes("true, False", "boolean")).toEqual(["True", "False"]);
    expect(() => parseMissingCodes("2", "boolean")).toThrow(/true.*false/i);
    expect(["007", "7", "7.0", null].map((v) => matchesMissingCode(v, [7]))).toEqual([false, true, false, false]);
  });

  it.each(["9007199254740993", "-9223372036854775808", "18446744073709551615"])(
    "retains every digit of %s during entry, confirmation and comparison",
    (digits) => {
      const codes = parseMissingCodes(digits);
      expect(codes).toEqual([digits]);
      expect(formatMissingCodes(codes)).toBe(digits);
      expect(matchesMissingCode(digits, codes)).toBe(true);
      expect(matchesMissingCode(String(BigInt(digits) - 1n), codes)).toBe(false);
    },
  );

  it("uses exact decimal notation for numeric codes but leaves text alone", () => {
    expect(parseMissingCodes("9.007199254740993E15, -0.125e1")).toEqual(["9007199254740993", -1.25]);
    expect(parseMissingCodes("9.007199254740993E15, -0.125e1", "string")).toEqual(["9.007199254740993E15", "-0.125e1"]);
    expect(() => parseMissingCodes("1e-400")).toThrow(/exact/);
  });
  it("requires single codes when a numeric range would change", () => {
    expect(() => parseMissingCodes("9007199254740992..9007199254740993")).toThrow(/exact.*individual/i);
    expect(() => parseMissingCodes("-9223372036854775808..1")).toThrow(/exact.*individual/i);
    expect(() => parseMissingCodes("9007199254740993.1")).toThrow(/exact/i);
    expect(parseMissingCodes("9007199254740993.0")).toEqual(["9007199254740993"]);
    expect(parseMissingCodes("9007199254740991, 0.5")).toEqual([9007199254740991, 0.5]);
  });
});
