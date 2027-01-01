import { beforeEach, describe, expect, test } from "vitest";
import {
  stageIsOpen,
  columnSpec,
  effectiveLayout,
  inspectorWidthFor,
  mapPresentation,
  mapWidthFor,
  readAgentOpen,
  readLayout,
  readInspectorWidth,
  releaseDivider,
  writeAgentOpen,
  writeInspectorWidth,
  writeLayout,
} from "./layoutModel";

describe("column widths", () => {
  test("a 14-inch MacBook Pro gets the full columns", () => {
    expect(columnSpec(1512)).toEqual({ map: 280, inspector: 520, agent: 380, rail: 52 });
    expect(columnSpec(1280)).toEqual({ map: 240, inspector: 420, agent: 340, rail: 52 });
  });

  test("results first keeps a map column; lineage first gives the map what the inspector and Agent leave", () => {
    const spec = columnSpec(1512);
    const open = { layout: "results" as const, stageOpen: true, mapHidden: false, agentOpen: true };
    expect(mapWidthFor(open, 1512, spec)).toBe(280);
    expect(mapWidthFor({ ...open, mapHidden: true }, 1512, spec)).toBe(0);
    expect(mapWidthFor({ ...open, layout: "lineage" }, 1512, spec)).toBe(1512 - 380 - 520);
    expect(mapWidthFor({ ...open, layout: "lineage", agentOpen: false }, 1512, spec)).toBe(1512 - 52 - 520);
    expect(mapWidthFor({ ...open, layout: "lineage" }, 600, spec)).toBe(280);
  });

  test("with the stage closed the map takes the whole width, as the full graph", () => {
    const spec = columnSpec(1512);
    const closed = { layout: "results" as const, stageOpen: false, mapHidden: false, agentOpen: true };
    expect(mapWidthFor(closed, 1512, spec)).toBe(1512 - 380);
    expect(mapPresentation(closed)).toBe("graph");
    expect(mapPresentation({ ...closed, stageOpen: true })).toBe("tree");
    expect(mapPresentation({ ...closed, stageOpen: true, mapHidden: true })).toBe("none");
    expect(mapPresentation({ ...closed, stageOpen: true, layout: "lineage" })).toBe("graph");
  });
});

describe("releasing the divider", () => {
  test("next to the map column it means results first; anywhere else keeps lineage first", () => {
    expect(releaseDivider(352, 280, 900)).toBe("results");
    expect(releaseDivider(353, 280, 900)).toBe("lineage");
    expect(releaseDivider(250, 240, 264)).toBe("results");
    expect(releaseDivider(258, 240, 264)).toBe("lineage");
  });

  test("the step panel takes the chosen width or the default, and always leaves a map to look at", () => {
    const spec = columnSpec(1512);
    expect(inspectorWidthFor(null, spec, 1512)).toBe(520);
    expect(inspectorWidthFor(null, spec, 800)).toBe(440);
    expect(inspectorWidthFor(760, spec, 1512)).toBe(760);
    expect(inspectorWidthFor(1400, spec, 1512)).toBe(1512 - 280 - 73);
    expect(inspectorWidthFor(null, spec, 584)).toBe(320);
  });
});

describe("wide views and memory", () => {
  beforeEach(() => localStorage.clear());

  test("Data, Tables, Report and Plans borrow the wide stage in lineage first", () => {
    expect(effectiveLayout("lineage", "data")).toBe("results");
    expect(effectiveLayout("lineage", "plans")).toBe("results");
    expect(effectiveLayout("lineage", "graph")).toBe("lineage");
    expect(effectiveLayout("results", "report")).toBe("results");
  });

  test("each project remembers its own layout; results first is the default", () => {
    expect(readLayout("/a")).toBe("results");
    writeLayout("/a", "lineage");
    expect(readLayout("/a")).toBe("lineage");
    expect(readLayout("/b")).toBe("results");
  });

  test("the step panel remembers the width the user gave it, and ignores one too narrow to use", () => {
    expect(readInspectorWidth()).toBeNull();
    writeInspectorWidth(612.4);
    expect(readInspectorWidth()).toBe(612);
    writeInspectorWidth(90);
    expect(readInspectorWidth()).toBeNull();
  });

  test("the Agent column starts open and remembers being folded", () => {
    expect(readAgentOpen()).toBe(true);
    writeAgentOpen(false);
    expect(readAgentOpen()).toBe(false);
  });
});

describe("stageIsOpen", () => {
  test("Analyze and document views always show the stage; Analysis only with an open, unfolded step", () => {
    const base = { analyzing: false, analysisView: true, hasOpenItem: false, folded: false };
    expect(stageIsOpen(base)).toBe(false);
    expect(stageIsOpen({ ...base, hasOpenItem: true })).toBe(true);
    expect(stageIsOpen({ ...base, hasOpenItem: true, folded: true })).toBe(false);
    expect(stageIsOpen({ ...base, analyzing: true })).toBe(true);
    expect(stageIsOpen({ ...base, analysisView: false })).toBe(true);
  });
});
