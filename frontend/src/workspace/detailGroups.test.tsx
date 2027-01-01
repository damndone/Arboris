import "@testing-library/jest-dom/vitest";
import { useContext } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { LineageContext } from "../lineage/LineageContext";
import type { GraphViewNode } from "../lineage/api/graphViewTypes";
import { DetailDrawer } from "../lineage/detail/DetailDrawer";
import { DetailNavigationContext, DetailSlotsContext } from "../lineage/detail/detailSlots";
import { sectionRegistry } from "../workbench/registry/sectionRegistry";
import { detailGroups } from "./detailGroups";

const node = (over: Partial<GraphViewNode>): GraphViewNode => ({
  id: "n", nodeKey: "n", raw: null, stage: "transform", kind: "variable", title: "Step", parentStageId: null, trust: "ok", decisions: [], createdAt: "2026-07-30T00:00:00Z", ...over,
} as GraphViewNode);

it.each(["model", "dataset_stage", "report", "variable"])("names every section a %s tab holds and never twice", (kind) => {
  const sections = detailGroups(node({ kind })).flatMap((group) => group.sections);
  const known = new Set(sectionRegistry.map((section) => section.id));
  expect(sections.filter((id) => !known.has(id))).toEqual([]);
  expect(new Set(sections).size).toBe(sections.length);
});

function Lead() {
  const reveal = useContext(DetailNavigationContext);
  return <button type="button" onClick={() => reveal("basic")}>Jump</button>;
}

it("opens one tab at a time and jumps to the tab that holds a section", () => {
  const model = { runId: "r", nodes: [node({ kind: "model", stage: "model" })], edges: [] } as never;
  render(
    <LineageContext.Provider value={{ model, selectedKey: "n", select: () => undefined }}>
      <DetailSlotsContext.Provider value={{ groups: detailGroups, lead: () => <Lead /> }}>
        <DetailDrawer onClose={() => undefined} />
      </DetailSlotsContext.Provider>
    </LineageContext.Provider>,
  );
  expect(screen.getByRole("tab", { name: "Result" })).toHaveAttribute("aria-selected", "true");
  expect(screen.getByTestId("basic-info-section")).not.toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Jump" }));
  expect(screen.getByRole("tab", { name: "History" })).toHaveAttribute("aria-selected", "true");
  expect(screen.getByTestId("basic-info-section")).toBeVisible();
  fireEvent.keyDown(screen.getByRole("tab", { name: "History" }), { key: "ArrowRight" });
  expect(screen.getByRole("tab", { name: "Result" })).toHaveFocus();
});
