import { expect, it } from "vitest";
import { runModelName } from "./RunVersionPicker";
import type { ForestViewModel } from "../lineage/api/graphViewTypes";

const forest = {
  nodes: [
    { kind: "dataset_stage", title: "Cleaned data", runs: ["a", "b"] },
    { kind: "model", title: "ols_robust (primary)", runs: ["a"] },
    { kind: "model", title: "logit", runs: ["b"] },
    { kind: "model", title: "probit", runs: ["b"] },
    { kind: "model", title: "draft", runs: ["c"], isDraft: true },
  ],
} as unknown as ForestViewModel;

it("names a run by its models and leaves a run without one unnamed", () => {
  expect(runModelName(forest, "a")).toBe("ols_robust");
  expect(runModelName(forest, "b")).toBe("logit +1");
  expect(runModelName(forest, "c")).toBeNull();
  expect(runModelName(null, "a")).toBeNull();
});
