import { describe, expect, it } from "vitest";

import { parseExactJson, typedNumber } from "./exactIntegers";

describe("parseExactJson", () => {
  it("keeps every digit of a whole number JavaScript would round", () => {
    const body = '{"rows":[{"id":9007199254740993,"n":-9007199254740995,"k":1152921504606846976}, 9007199254740993 ],"top": 18446744073709551615}';
    expect(parseExactJson(body)).toEqual({
      rows: [{ id: "9007199254740993", n: "-9007199254740995", k: "1152921504606846976" }, "9007199254740993"],
      top: "18446744073709551615",
    });
  });

  it("leaves other numbers and every string as they are", () => {
    const value = {
      safe: 9007199254740991, share: 0.12345678901234567, tiny: 1.2345678901234567e-300, wide: 1e21, on: true, none: null,
      text: 'said "a, 9007199254740993, b" \\', "k:9007199254740993,": ["[9007199254740993]"], long: 9007199254740992.0,
    };
    const body = JSON.stringify(value).replace("}", ',"id":9007199254740993}');
    expect(parseExactJson(body)).toEqual({ ...value, long: "9007199254740992", id: "9007199254740993" });
  });

  it("refuses text that is not JSON", () => {
    expect(() => parseExactJson("<html>9007199254740993</html>")).toThrow(SyntaxError);
  });
});

describe("typedNumber", () => {
  it("reads decimals before testing whether they fit, including signed exponents", () => {
    for (const n of [2n ** 53n + 1n, -(2n ** 53n + 1n), -(2n ** 63n), 2n ** 64n - 1n]) {
      for (const s of [`${n}.00`, `${n}00E-2`, `${n}0.00e-1`]) expect(typedNumber(s)).toEqual(String(n));
    }
    expect(typedNumber(" +009.007199254740993e+15 ")).toEqual("9007199254740993");
    expect([".5", "2.e2", "0e-100000", "1e-7", "0xff"].map(typedNumber)).toEqual([0.5, 200, 0, 1e-7, "0xff"]);
    for (const s of ["9007199254740992.1", "1e-400", "-1e400", "1.0000000000000001", "1e999999999"]) {
      expect(() => typedNumber(s)).toThrow(/exact/i);
    }
  });
  it("reads a number, keeps long digits, and leaves other text", () => {
    expect([" 12 ", "-1.5", "9007199254740993", " 9007199254740993 ", "north", ""].map(typedNumber)).toEqual([
      12, -1.5, "9007199254740993", "9007199254740993", "north", "",
    ]);
  });
});
