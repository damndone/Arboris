import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { RunVersionPicker } from "./RunVersionPicker";

const RUNS = ["run_c", "run_b", "run_a"];
const forest = { nodes: [], edges: [], heads: RUNS.map((runId) => ({ runId, createdAt: "2026-07-30T00:00:00Z" })) } as never;

function show(activeRunId: string | null) {
  const onPick = vi.fn();
  render(<RunVersionPicker forest={forest} runIds={RUNS} activeRunId={activeRunId} label="Versions" subject="results" testId="picker" onPick={onPick} />);
  return onPick;
}

it("keeps every version in one closed menu and marks the open one", () => {
  const onPick = show("run_b");
  expect(screen.queryByRole("button", { name: /^Show results/ })).toBeNull();
  const trigger = screen.getByRole("button", { name: /^Choose a version/ });
  expect(trigger).toHaveTextContent("2/3");
  fireEvent.click(trigger);
  expect(screen.getAllByRole("button", { name: /^Show results/ })).toHaveLength(3);
  expect(screen.getByRole("button", { name: /run_b/ })).toHaveFocus();
  fireEvent.click(screen.getByRole("button", { name: /run_a/ }));
  expect(onPick).toHaveBeenCalledWith("run_a");
  expect(trigger).toHaveAttribute("aria-expanded", "false");
});

it("steps to the older and newer version and stops at the ends", () => {
  const onPick = show("run_c");
  expect(screen.getByRole("button", { name: "Newer version" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Older version" }));
  expect(onPick).toHaveBeenCalledWith("run_b");
});

it("moves with the arrow keys and closes with Escape", () => {
  show("run_c");
  const trigger = screen.getByRole("button", { name: /^Choose a version/ });
  fireEvent.click(trigger);
  fireEvent.keyDown(document.activeElement!, { key: "ArrowDown" });
  expect(screen.getByRole("button", { name: /run_b/ })).toHaveFocus();
  fireEvent.keyDown(document.activeElement!, { key: "Escape" });
  expect(trigger).toHaveFocus();
  expect(trigger).toHaveAttribute("aria-expanded", "false");
});

it("shows no arrow targets when no version is open", () => {
  show(null);
  expect(screen.getByRole("button", { name: "Older version" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Choose a version" })).toBeInTheDocument();
});
