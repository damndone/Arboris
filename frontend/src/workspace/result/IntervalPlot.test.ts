import { expect, test } from "vitest";
import { niceTicks, shortLabel } from "./IntervalPlot";

test("axis ticks are round numbers covering the range, zero included when inside", () => {
  expect(niceTicks(-130, 2900)).toEqual([0, 1000, 2000]);
  expect(niceTicks(-0.42, 0.9)).toEqual([-0.25, 0, 0.25, 0.5, 0.75]);
});

test("a long label is shortened without a space before the ellipsis", () => {
  expect(shortLabel("Survey year")).toBe("Survey year");
  expect(shortLabel("Years of schooling")).toBe("Years of school…");
  expect(shortLabel("Completed the 1 programme")).toBe("Completed the 1…");
});
