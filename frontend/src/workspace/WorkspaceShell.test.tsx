import { getButton, clickButton, clickByTestId, getByTestId, queryByTestId } from "../fixtures/testControls";
import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { beforeEach, describe, expect, test, vi } from "vitest";
import { WorkspaceShell, type LayoutControls } from "./WorkspaceShell";
import type { ViewMode } from "../workbench/state/urlSchema";

function Counter({ testId }: { testId: string }) {
  const [count, setCount] = useState(0);
  return (
    <button type="button" data-testid={testId} onClick={() => setCount((c) => c + 1)}>
      {count}
    </button>
  );
}

function Topbar({ controls }: { controls: LayoutControls }) {
  return (
    <div>
      <button type="button" aria-pressed={controls.layout === "results"} onClick={() => controls.setLayout("results")}>
        Results first
      </button>
      <button type="button" aria-pressed={controls.layout === "lineage"} onClick={() => controls.setLayout("lineage")}>
        Lineage first
      </button>
      {controls.mapFoldable && <button type="button" onClick={controls.toggleMap}>
        {controls.mapHidden ? "Show the map" : "Hide the map"}
      </button>}
    </div>
  );
}

function renderShell(view: ViewMode = "graph", projectRoot = "/p") {
  return render(
    <WorkspaceShell
      projectRoot={projectRoot}
      view={view}
      topbar={(controls) => <Topbar controls={controls} />}
      stageOpen
      map={() => <Counter testId="map-state" />}
      stage={<Counter testId="stage-state" />}
      agent={<Counter testId="agent-state" />}
      bottom={<div>bottom</div>}
    />,
  );
}

const shell = () => getByTestId("workspace-shell");

// jsdom has no PointerEvent; a MouseEvent with a pointer id carries the gesture.
if (typeof window.PointerEvent === "undefined") {
  class TestPointerEvent extends MouseEvent {
    pointerId: number;
    constructor(type: string, init: PointerEventInit = {}) {
      super(type, init);
      this.pointerId = init.pointerId ?? 0;
    }
  }
  Object.defineProperty(window, "PointerEvent", { configurable: true, value: TestPointerEvent });
}

describe("WorkspaceShell", () => {
  beforeEach(() => localStorage.clear());

  test("switching on optional chat preserves the manual workspace", () => {
    const show = (online: boolean) => <WorkspaceShell projectRoot="/p" view="graph" topbar={() => null}
      stageOpen map={() => null} stage={<Counter testId="manual" />} agent={online ? <Counter testId="chat" /> : null} bottom={null} />;
    const page = render(show(false));
    expect(screen.queryByRole("complementary", { name: "Agent" })).toBeNull();
    fireEvent.keyDown(window, { key: ".", metaKey: true });
    expect(screen.queryByRole("button", { name: "Show the Agent" })).toBeNull();
    const manual = getByTestId("manual");
    fireEvent.click(manual);
    page.rerender(show(true));
    expect(getByTestId("manual")).toBe(manual);
    expect(manual).toHaveTextContent("1");
    expect(getByTestId("chat")).toBeVisible();
    page.rerender(show(false));
    expect(getByTestId("manual")).toBe(manual);
    expect(queryByTestId("chat")).toBeNull();
  });

  test("keeps the same Agent panel across project home and document views", () => {
    const show = (view: ViewMode) => <WorkspaceShell projectRoot="/p" view={view} topbar={() => null}
      stageOpen map={() => null} stage={<Counter testId="manual" />} agent={<Counter testId="chat" />} bottom={null} />;
    const page = render(show("graph"));
    const chat = getByTestId("chat");
    fireEvent.click(chat);
    for (const view of ["home", "data", "table", "report", "plans", "graph"] as const) {
      page.rerender(show(view));
      expect(getByTestId("chat")).toBe(chat);
      expect(chat).toBeVisible();
      expect(chat).toHaveTextContent("1");
      if (view === "home") {
        expect(screen.getByRole("main", { name: "Project home" })).toBeVisible();
        expect(screen.queryByRole("navigation", { name: "Map" })).toBeNull();
        expect(screen.queryByRole("region", { name: "Bottom panel" })).toBeNull();
      }
    }
  });

  test("lays out the five regions as landmarks", () => {
    renderShell();
    expect(screen.getByRole("banner")).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Map" })).toContainElement(getByTestId("map-state"));
    expect(screen.getByRole("main", { name: "Stage" })).toContainElement(getByTestId("stage-state"));
    expect(screen.getByRole("complementary", { name: "Agent" })).toContainElement(getByTestId("agent-state"));
    expect(screen.getByRole("region", { name: "Bottom panel" })).toHaveTextContent("bottom");
    expect(shell()).toHaveAttribute("data-layout", "results");
  });

  test("switching layouts keeps every region mounted and remembers the choice per project", () => {
    renderShell();
    clickByTestId("map-state");
    clickByTestId("agent-state");
    clickButton("Lineage first");
    expect(shell()).toHaveAttribute("data-layout", "lineage");
    expect(getByTestId("map-state")).toHaveTextContent("1");
    expect(getByTestId("agent-state")).toHaveTextContent("1");
    expect(localStorage.getItem("workbench:layout:/p")).toBe("lineage");
  });

  test("⌘\\ toggles the layout, and in lineage first the divider gives the step panel any width", () => {
    vi.stubGlobal("innerWidth", 1600);
    renderShell();
    fireEvent.keyDown(window, { key: "\\", metaKey: true });
    expect(shell()).toHaveAttribute("data-layout", "lineage");
    const divider = screen.getByRole("separator", { name: /map width/i });
    const mapWidth = () => Number.parseInt(shell().style.getPropertyValue("--ws-map"), 10);
    const before = mapWidth();
    fireEvent.pointerDown(divider, { pointerId: 1, clientX: 600 });
    fireEvent.pointerMove(divider, { pointerId: 1, clientX: 560 });
    fireEvent.pointerUp(divider, { pointerId: 1, clientX: 560 });
    expect(shell()).toHaveAttribute("data-layout", "lineage");
    expect(mapWidth()).toBe(before - 40);
    expect(Number(localStorage.getItem("workbench:inspector-width"))).toBeGreaterThan(320);
    fireEvent.keyDown(divider, { key: "ArrowRight" });
    expect(mapWidth()).toBe(before - 16);
    fireEvent.pointerDown(divider, { pointerId: 2, clientX: 560 });
    fireEvent.pointerMove(divider, { pointerId: 2, clientX: 0 });
    fireEvent.pointerUp(divider, { pointerId: 2, clientX: 0 });
    expect(shell()).toHaveAttribute("data-layout", "results");
    fireEvent.keyDown(divider, { key: "ArrowRight" });
    expect(shell()).toHaveAttribute("data-layout", "lineage");
    expect(mapWidth()).toBe(before - 16);
    vi.stubGlobal("innerWidth", 1024);
  });

  test("⌘. folds the Agent into a floating bubble without losing its state", () => {
    renderShell();
    clickByTestId("agent-state");
    fireEvent.keyDown(window, { key: ".", metaKey: true });
    expect(shell()).toHaveAttribute("data-agent", "folded");
    expect(getByTestId("agent-state")).not.toBeVisible();
    clickButton("Show the Agent");
    expect(shell()).toHaveAttribute("data-agent", "open");
    expect(getByTestId("agent-state")).toHaveTextContent("1");
  });


  test("bubble and floating modes release the grid column and keep conversation state", () => {
    renderShell();
    clickByTestId("agent-state");
    clickButton("Fold the Agent");
    expect(shell().style.getPropertyValue("--ws-agent")).toBe("0px");
    clickButton("Show the Agent");
    expect(screen.getByRole("complementary", { name: "Agent" })).toHaveAttribute("data-mode", "floating");
    expect(shell().style.getPropertyValue("--ws-agent")).toBe("0px");
    clickButton("Collapse conversation history");
    expect(screen.getByRole("complementary", { name: "Agent" })).toHaveAttribute("data-compact", "true");
    clickButton("Dock the Agent");
    expect(shell().style.getPropertyValue("--ws-agent")).toBe("440px");
    expect(getByTestId("agent-state")).toHaveTextContent("1");
    expect(screen.getByRole("complementary", { name: "Agent" })).toHaveAttribute("data-compact", "false");
  });
  test("width is adjustable in both docked and floating modes", () => {
    renderShell();
    fireEvent.keyDown(screen.getByRole("separator", { name: "Agent width" }), { key: "ArrowLeft" });
    expect(shell().style.getPropertyValue("--ws-agent")).toBe("460px");
    clickButton("Float the Agent");
    fireEvent.keyDown(screen.getByRole("separator", { name: "Agent width" }), { key: "ArrowRight" });
    expect(screen.getByRole("separator", { name: "Agent width" })).toHaveAttribute("aria-valuenow", "440");
    for (let i = 0; i < 40; i++) fireEvent.keyDown(screen.getByRole("separator", { name: "Agent width" }), { key: "ArrowRight" });
    expect(screen.getByRole("separator", { name: "Agent width" })).toHaveAttribute("aria-valuenow", "320");
    fireEvent.doubleClick(screen.getByRole("separator", { name: "Agent width" }));
    expect(screen.getByRole("separator", { name: "Agent width" })).toHaveAttribute("aria-valuenow", "440");
  });
  test("reserve the stage on narrow screens without resetting the conversation or desktop preferences", () => {
    const previous = window.innerWidth;
    const observer = globalThis.ResizeObserver;
    vi.stubGlobal("ResizeObserver", undefined);
    const resize = (width: number) => {
      Object.defineProperty(window, "innerWidth", { configurable: true, value: width });
      fireEvent(window, new Event("resize"));
    };
    try {
      localStorage.setItem("workbench:agent-mode", "docked");
      resize(1280);
      renderShell();
      clickByTestId("agent-state");
      resize(390);
      expect(shell().style.getPropertyValue("--ws-agent")).toBe("0px");
      expect(shell().style.getPropertyValue("--ws-map")).toBe("0px");
      expect(screen.queryByRole("separator", { name: /map width/i })).toBeNull();
      clickButton("Show the map");
      expect(screen.getByRole("navigation", { name: "Map" })).toBeVisible();
      clickButton("Show the Agent");
      expect(getByTestId("agent-state")).toHaveTextContent("1");
      expect(screen.queryByRole("button", { name: "Dock the Agent" })).toBeNull();
      clickButton("Fold the Agent");
      resize(1280);
      expect(shell().style.getPropertyValue("--ws-agent")).toBe("440px");
      expect(shell().style.getPropertyValue("--ws-map")).toBe("240px");
      expect(getByTestId("agent-state")).toHaveTextContent("1");
      expect(localStorage.getItem("workbench:agent-mode")).toBe("docked");
    } finally {
      resize(previous);
      vi.stubGlobal("ResizeObserver", observer);
    }
  });

  test("docked resizing reserves space for the map and results", () => {
    const previous = window.innerWidth;
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 900 });
    try {
      renderShell();
      for (let i = 0; i < 30; i++) fireEvent.keyDown(screen.getByRole("separator", { name: "Agent width" }), { key: "ArrowLeft" });
      expect(shell().style.getPropertyValue("--ws-agent")).toBe("420px");
      expect(screen.getByRole("separator", { name: "Agent width" })).toHaveAttribute("aria-valuemax", "420");
    } finally {
      Object.defineProperty(window, "innerWidth", { configurable: true, value: previous });
    }
  });
  test("bubble moves with the keyboard without opening and stays in bounds", () => {
    localStorage.setItem("workbench:agent-open", "false");
    renderShell();
    const bubble = getButton("Show the Agent");
    for (let i = 0; i < 80; i++) fireEvent.keyDown(bubble, { key: "ArrowLeft" });
    expect(screen.getByRole("complementary", { name: "Agent" }).style.left).toBe("12px");
    expect(shell()).toHaveAttribute("data-agent", "folded");
  });

  test("the bubble measures its parent after mount and follows later window resizing", () => {
    const original = {width: window.innerWidth, height: window.innerHeight};
    Object.defineProperty(window, "innerWidth", {configurable: true, value: 1512});
    Object.defineProperty(window, "innerHeight", {configurable: true, value: 982});
    try {
      localStorage.setItem("workbench:agent-open", "false");
      renderShell();
      const bubble = screen.getByRole("button", {name: "Show the Agent"});
      for (let i = 0; i < 100; i++) {
        fireEvent.keyDown(bubble, {key: "ArrowRight"});
        fireEvent.keyDown(bubble, {key: "ArrowDown"});
      }
      const panel = screen.getByRole("complementary", {name: "Agent"});
      expect(panel).toHaveStyle({left: "1452px", top: "922px"});
      Object.defineProperty(window, "innerWidth", {configurable: true, value: 1280});
      Object.defineProperty(window, "innerHeight", {configurable: true, value: 800});
      fireEvent(window, new Event("resize"));
      expect(panel).toHaveStyle({left: "1220px", top: "740px"});
      expect(panel).toHaveAttribute("data-mode", "bubble");
    } finally {
      Object.defineProperty(window, "innerWidth", {configurable: true, value: original.width});
      Object.defineProperty(window, "innerHeight", {configurable: true, value: original.height});
    }
  });

  test("⌘. reopens the Agent the way it was last open, and a reload keeps mode and width", () => {
    const { unmount } = renderShell();
    const agent = () => screen.getByRole("complementary", { name: "Agent" });
    fireEvent.keyDown(screen.getByRole("separator", { name: "Agent width" }), { key: "ArrowLeft" });
    fireEvent.keyDown(window, { key: ".", metaKey: true });
    expect(agent()).toHaveAttribute("data-mode", "bubble");
    fireEvent.keyDown(window, { key: ".", metaKey: true });
    expect(agent()).toHaveAttribute("data-mode", "docked");
    clickButton("Float the Agent");
    unmount();
    renderShell();
    expect(agent()).toHaveAttribute("data-mode", "floating");
    expect(screen.getByRole("separator", { name: "Agent width" })).toHaveAttribute("aria-valuenow", "460");
  });

  test("a dragged bubble comes to rest on the nearer side edge", () => {
    const original = { width: window.innerWidth, height: window.innerHeight };
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 1512 });
    Object.defineProperty(window, "innerHeight", { configurable: true, value: 982 });
    try {
      localStorage.setItem("workbench:agent-mode", "bubble");
      renderShell();
      const bubble = getButton("Show the Agent");
      const agent = screen.getByRole("complementary", { name: "Agent" });
      fireEvent.pointerDown(bubble, { button: 0, pointerId: 1, clientX: 1476, clientY: 900 });
      fireEvent.pointerMove(bubble, { pointerId: 1, clientX: 600, clientY: 500 });
      fireEvent.pointerUp(bubble, { pointerId: 1, clientX: 600, clientY: 500 });
      expect(agent.style.left).toBe("12px");
      fireEvent.click(bubble);
      expect(agent).toHaveAttribute("data-mode", "bubble");
    } finally {
      Object.defineProperty(window, "innerWidth", { configurable: true, value: original.width });
      Object.defineProperty(window, "innerHeight", { configurable: true, value: original.height });
    }
  });

  test("wide views borrow the wide stage in lineage first and give it back", () => {
    localStorage.setItem("workbench:layout:/p", "lineage");
    const { rerender } = renderShell("data");
    expect(shell()).toHaveAttribute("data-layout", "results");
    expect(getButton("Lineage first")).toHaveAttribute("aria-pressed", "true");
    rerender(
      <WorkspaceShell
        projectRoot="/p"
        view="graph"
        topbar={(controls) => <Topbar controls={controls} />}
        stageOpen
        map={() => <Counter testId="map-state" />}
        stage={<Counter testId="stage-state" />}
        agent={<Counter testId="agent-state" />}
        bottom={<div>bottom</div>}
      />,
    );
    expect(shell()).toHaveAttribute("data-layout", "lineage");
  });

  test("opening a view or the Agent arriving sets the columns without easing; folding the map eases them", () => {
    const eased: string[] = [];
    const measure = vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
      if (this.dataset.testid === "workspace-shell") eased.push(this.style.transition);
      return { width: 1512, height: 900, left: 0, top: 0, right: 1512, bottom: 900, x: 0, y: 0, toJSON: () => ({}) } as DOMRect;
    });
    const show = (view: ViewMode, online: boolean) => <WorkspaceShell projectRoot="/p" view={view} topbar={(controls) => <Topbar controls={controls} />}
      stageOpen map={() => null} stage={null} agent={online ? <span>chat</span> : null} bottom={null} />;
    const page = render(show("data", false));
    for (const next of [show("graph", false), show("graph", true)]) {
      eased.length = 0;
      page.rerender(next);
      expect(eased).toContain("none");
      expect(shell().style.transition).toBe("");
    }
    eased.length = 0;
    clickButton("Hide the map");
    expect(eased).not.toContain("none");
    measure.mockRestore();
  });

  test("each project opens in the layout it was left in", () => {
    localStorage.setItem("workbench:layout:/q", "lineage");
    renderShell("graph", "/q");
    expect(shell()).toHaveAttribute("data-layout", "lineage");
  });

  test("with nothing open the stage steps aside and the map shows the full graph", () => {
    render(
      <WorkspaceShell
        projectRoot="/p"
        view="graph"
        topbar={(controls) => <Topbar controls={controls} />}
        stageOpen={false}
        map={(presentation) => <span data-testid="presentation">{presentation}</span>}
        stage={<div>stage</div>}
        agent={<div>agent</div>}
        bottom={<div>bottom</div>}
      />,
    );
    expect(shell()).toHaveAttribute("data-stage", "closed");
    expect(getByTestId("presentation")).toHaveTextContent("graph");
    expect(screen.queryByRole("separator", { name: /map width/i })).not.toBeInTheDocument();
  });

  test("an open stage in results first narrows the map to the tree", () => {
    render(
      <WorkspaceShell
        projectRoot="/p"
        view="graph"
        topbar={(controls) => <Topbar controls={controls} />}
        stageOpen
        map={(presentation) => <span data-testid="presentation">{presentation}</span>}
        stage={<div>stage</div>}
        agent={<div>agent</div>}
        bottom={<div>bottom</div>}
      />,
    );
    expect(getByTestId("presentation")).toHaveTextContent("tree");
    clickButton("Hide the map");
    expect(getByTestId("presentation")).toHaveTextContent("none");
    clickButton("Show the map");
    expect(getByTestId("presentation")).toHaveTextContent("tree");
  });
});
