import { render, screen } from "@testing-library/react";
import { it, expect } from "vitest";
import { ModelNodeBadge } from "./ModelNodeBadge";

it("names the run as the rest of the interface does and keeps exact identity in collapsed Source", () => {
  render(
    <ModelNodeBadge runId="20260630_021506_881210_d5cbd8a7" nodeHash="bb21bce…" role="source" />,
  );
  expect(screen.getByText("Run d5cbd8a7")).toBeVisible();
  expect(screen.getByText(/bb21b/)).not.toBeVisible();
  expect(screen.getByText("Source")).toBeVisible();
  expect(screen.getByText(/source/)).toBeInTheDocument();
});

it("falls back to the whole run id when shape is unexpected", () => {
  render(<ModelNodeBadge runId="weirdid" nodeHash="hhhhh" role="source" />);
  expect(screen.getByText("Run weirdid")).toBeVisible();
});

it("tags the badge with the rerun role", () => {
  render(<ModelNodeBadge runId="a_b" nodeHash="hhhhh" role="rerun" />);
  expect(screen.getByTestId("model-node-badge")).toHaveAttribute("data-role", "rerun");
});
