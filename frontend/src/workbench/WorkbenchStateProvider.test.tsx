// frontend/src/workbench/WorkbenchStateProvider.test.tsx
//
// V1.5.2 P2 — §7 transition table tests + URL integration.
//
// The §7 transition table is the spec; each row gets at least one
// test asserting the post-state of (selectedKey, activeTabId, focusKey,
// pinned). If a row drifts, this file fails — that's intentional.
//
// Test harness: <MemoryRouter><Provider><Probe/></Provider></MemoryRouter>.
// Probe captures the current `state` and `dispatch` into a ref so each
// `act(() => ref.current.dispatch.foo())` can be followed by ref reads.

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useRef, useState } from "react";
import { describe, expect, it } from "vitest";
import {
  MemoryRouter,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from "react-router-dom";
import {
  WorkbenchStateProvider,
  useWorkbench,
  type DocumentPanelMemory,
  type WorkbenchContextValue,
} from "./WorkbenchStateProvider";
import { REPORT_REVIEW_TAB_ID } from "./state/tabsSchema";

interface ProbeRef extends WorkbenchContextValue {
  search: string;
}

const ref: { current: ProbeRef | null } = { current: null };

function Probe() {
  const wb = useWorkbench();
  const loc = useLocation();
  ref.current = { ...wb, search: loc.search };
  return null;
}

function renderAt(initialPath: string, validNodeKeys?: ReadonlySet<string>) {
  ref.current = null;
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <Routes>
        <Route
          path="/"
          element={
            <WorkbenchStateProvider
              runId="r1"
              validNodeKeys={validNodeKeys}
            >
              <Probe />
            </WorkbenchStateProvider>
          }
        />
      </Routes>
    </MemoryRouter>,
  );
}

function renderLeavable(path: string) {
  function Owner() {
    const memory = useRef<DocumentPanelMemory | null>(null);
    const [settings, setSettings] = useState(false);
    const navigate = useNavigate();
    return (
      <>
        <button type="button" onClick={() => setSettings(!settings)}>Settings</button>
        <button type="button" onClick={() => navigate("/?view=table&tabs=n1,n2&active=n1")}>Other node</button>
        {!settings && <WorkbenchStateProvider runId="r1" documentPanelMemory={memory}><Probe /></WorkbenchStateProvider>}
      </>
    );
  }
  render(<MemoryRouter initialEntries={[path]}><Owner /></MemoryRouter>);
  return (name: string) => fireEvent.click(screen.getByRole("button", { name }));
}

function state() {
  return ref.current!.state;
}
function dispatch() {
  return ref.current!.dispatch;
}

describe("WorkbenchStateProvider — initial parsing", () => {
  it("starts with defaults on bare URL", () => {
    renderAt("/");
    expect(state().view).toBe("graph");
    expect(state().selectedKey).toBeNull();
    expect(state().focusKey).toBeNull();
    expect(state().pinned).toBe(false);
    expect(state().searchQuery).toBe("");
    expect(state().bottomPanel).toBe("logs");
  });

  it("hydrates tabs/active/view/focus/pinned/q/panel from URL", () => {
    renderAt(
      "/?view=table&tabs=n1,n2&active=n2&focus=n1&pinned=1&q=income&panel=ai&panelOpen=1",
    );
    expect(state().view).toBe("table");
    expect(state().tabs.map((t) => t.id)).toEqual(["n1", "n2"]);
    expect(state().activeTabId).toBe("n2");
    expect(state().selectedKey).toBe("n2");
    expect(state().focusKey).toBe("n1");
    expect(state().pinned).toBe(true);
    expect(state().searchQuery).toBe("income");
    expect(state().bottomPanel).toBe("ai");
  });

  it("normalizes legacy panelOpen out of the URL without changing the panel tab", async () => {
    renderAt("/?panel=ai&panelOpen=1");
    expect(state().bottomPanel).toBe("ai");
    await waitFor(() =>
      expect(new URLSearchParams(ref.current!.search).get("panelOpen")).toBeNull(),
    );
    expect(new URLSearchParams(ref.current!.search).get("panel")).toBe("ai");
  });

  it("drops focus when validNodeKeys excludes it (plan §7 last row)", () => {
    renderAt("/?focus=ghost&pinned=1", new Set(["real"]));
    expect(state().focusKey).toBeNull();
    expect(state().pinned).toBe(false);
  });

  it("migrates legacy ?node= to tabs/active (useTabs back-compat)", () => {
    renderAt("/?node=legacy");
    expect(state().tabs.map((t) => t.id)).toEqual(["legacy"]);
    expect(state().activeTabId).toBe("legacy");
    expect(state().selectedKey).toBe("legacy");
  });
});

describe("§7 row: Click node on canvas", () => {
  it("sets selected + active + focus when pinned=0", () => {
    renderAt("/");
    act(() => dispatch().selectByCanvasClick("nA"));
    expect(state().selectedKey).toBe("nA");
    expect(state().activeTabId).toBe("nA");
    expect(state().focusKey).toBe("nA");
    expect(state().pinned).toBe(false);
  });

  it("sets selected + active but leaves focus when pinned=1", () => {
    renderAt("/?tabs=nB&active=nB&focus=nB&pinned=1");
    act(() => dispatch().selectByCanvasClick("nA"));
    expect(state().selectedKey).toBe("nA");
    expect(state().activeTabId).toBe("nA");
    expect(state().focusKey).toBe("nB"); // unchanged
    expect(state().pinned).toBe(true);
  });
});

describe("§7 row: Switch drawer tab", () => {
  it("setActive + focus follows when pinned=0", () => {
    renderAt("/?tabs=n1,n2&active=n1");
    act(() => dispatch().selectByTabSwitch("n2"));
    expect(state().activeTabId).toBe("n2");
    expect(state().selectedKey).toBe("n2");
    expect(state().focusKey).toBe("n2");
  });

  it("setActive but focus unchanged when pinned=1", () => {
    renderAt("/?tabs=n1,n2&active=n1&focus=nX&pinned=1");
    act(() => dispatch().selectByTabSwitch("n2"));
    expect(state().activeTabId).toBe("n2");
    expect(state().focusKey).toBe("nX");
  });
});

describe("§7 row: Search result Enter/click", () => {
  it("opens/activates tab, sets focus, unpins, writes q", () => {
    renderAt("/?focus=other&pinned=1");
    act(() => dispatch().selectBySearchCommit("hit", "income"));
    expect(state().selectedKey).toBe("hit");
    expect(state().activeTabId).toBe("hit");
    expect(state().focusKey).toBe("hit");
    expect(state().pinned).toBe(false); // forced to 0
    expect(state().searchQuery).toBe("income");
  });
});

describe("§7 row: Pin upstream path", () => {
  it("sets focus + pinned=1 without touching selected/active", () => {
    renderAt("/?tabs=nA&active=nA");
    act(() => dispatch().pinFocus("nB"));
    expect(state().selectedKey).toBe("nA"); // unchanged
    expect(state().activeTabId).toBe("nA");
    expect(state().focusKey).toBe("nB");
    expect(state().pinned).toBe(true);
  });
});

describe("§7 row: F1 setFocusOnly (focus, not selection)", () => {
  it("sets focus + pinned=0 WITHOUT touching tabs/active/selected", () => {
    renderAt("/?tabs=nA&active=nA");
    act(() => dispatch().setFocusOnly("nB"));
    // The whole point vs selectByCanvasClick: selection is untouched.
    expect(state().tabs.map((t) => t.id)).toEqual(["nA"]);
    expect(state().activeTabId).toBe("nA");
    expect(state().selectedKey).toBe("nA");
    // Only focus moved; never pinned.
    expect(state().focusKey).toBe("nB");
    expect(state().pinned).toBe(false);
  });

  it("overrides an existing pinned focus back to unpinned", () => {
    renderAt("/?tabs=nA&active=nA&focus=nC&pinned=1");
    act(() => dispatch().setFocusOnly("nB"));
    expect(state().focusKey).toBe("nB");
    expect(state().pinned).toBe(false);
    expect(state().selectedKey).toBe("nA"); // still untouched
    expect(state().activeTabId).toBe("nA");
  });

  it("does not create or activate a tab for the focused node", () => {
    renderAt("/?tabs=nA&active=nA");
    act(() => dispatch().setFocusOnly("nB"));
    expect(state().tabs.find((t) => t.id === "nB")).toBeUndefined();
  });
});

describe("§7 row: Unpin path", () => {
  it("focus → selected, pinned → 0", () => {
    renderAt("/?tabs=nA&active=nA&focus=nB&pinned=1");
    act(() => dispatch().unpinFocus());
    expect(state().focusKey).toBe("nA"); // collapsed to selected
    expect(state().pinned).toBe(false);
  });

  it("focus → null when no tab is active", () => {
    renderAt("/?focus=nB&pinned=1");
    act(() => dispatch().unpinFocus());
    expect(state().focusKey).toBeNull();
    expect(state().pinned).toBe(false);
  });
});

describe("§7 row: Close tab containing focus (pinned=1)", () => {
  it("focus survives — anchor outlives the tab", () => {
    renderAt("/?tabs=nA,nB&active=nA&focus=nB&pinned=1");
    act(() => dispatch().closeTab("nB"));
    expect(state().tabs.map((t) => t.id)).toEqual(["nA"]);
    expect(state().focusKey).toBe("nB"); // still pinned even though tab gone
    expect(state().pinned).toBe(true);
  });
});

describe("§7 row: Close tab containing selected", () => {
  it("selected follows new active (useTabs LRU); focus follows when !pinned", () => {
    renderAt("/?tabs=nA,nB&active=nB");
    act(() => dispatch().closeTab("nB"));
    expect(state().tabs.map((t) => t.id)).toEqual(["nA"]);
    expect(state().activeTabId).toBe("nA");
    expect(state().selectedKey).toBe("nA");
    expect(state().focusKey).toBe("nA"); // !pinned → focus follows
  });

  it("when pinned=1, focus does NOT follow new selected", () => {
    renderAt("/?tabs=nA,nB&active=nB&focus=nB&pinned=1");
    act(() => dispatch().closeTab("nB"));
    expect(state().activeTabId).toBe("nA");
    expect(state().focusKey).toBe("nB"); // pinned wins
  });
});

describe("§7 row: Search hover (not committed)", () => {
  it("setHover does not touch URL", () => {
    renderAt("/?q=existing");
    const before = ref.current!.search;
    act(() => dispatch().setHover("preview"));
    expect(state().hoverKey).toBe("preview");
    expect(ref.current!.search).toBe(before); // URL unchanged
    expect(state().searchQuery).toBe("existing"); // q unchanged
  });
});

describe("View / panel / search dispatch", () => {
  it("folds details on each document switch and restores graph selection without changing pinned focus", () => {
    renderAt("/?tabs=n1,n2&active=n2&focus=n1&pinned=1");
    for (const page of ["data", "table", "plans", "report"] as const) {
      act(() => dispatch().setView(page));
      expect(state().documentPanelCollapsed).toBe(true);
      expect(state().selectedKey).toBe("n2");
      expect(state().focusKey).toBe("n1");
      act(() => dispatch().setDocumentPanelCollapsed(false));
      expect(state().documentPanelCollapsed).toBe(false);
    }
    act(() => dispatch().setView("graph"));
    expect(state().activeTabId).toBe("n2");
    expect(state().focusKey).toBe("n1");
    expect(state().pinned).toBe(true);
    expect(state().tabs.map(tab => tab.id)).toEqual(["n1", "n2", REPORT_REVIEW_TAB_ID]);
  });

  it("opens an explicit document deep link or selected node without revealing automatic selections", () => {
    renderAt("/?view=table&tabs=n1,n2&active=n2");
    expect(state().documentPanelCollapsed).toBe(false);
    act(() => dispatch().setDocumentPanelCollapsed(true));
    act(() => dispatch().selectByCanvasClick("n1", { reveal: false }));
    expect(state().documentPanelCollapsed).toBe(true);
    act(() => dispatch().selectByCanvasClick("n1"));
    expect(state().documentPanelCollapsed).toBe(false);
    act(() => dispatch().setView("report"));
    expect(state().documentPanelCollapsed).toBe(true);
    act(() => dispatch().openReportReview());
    expect(state().documentPanelCollapsed).toBe(false);
  });

  it.each([true, false])("keeps the details panel as it was left after Settings (folded: %s)", (folded) => {
    const press = renderLeavable("/?view=table&tabs=n1,n2&active=n2");
    act(() => dispatch().setDocumentPanelCollapsed(folded));
    press("Settings");
    press("Settings");
    expect(state().activeTabId).toBe("n2");
    expect(state().documentPanelCollapsed).toBe(folded);
  });

  it("still opens a link to another node after the workspace was away", () => {
    const press = renderLeavable("/?view=table&tabs=n1,n2&active=n2");
    act(() => dispatch().setDocumentPanelCollapsed(true));
    press("Settings");
    press("Other node");
    press("Settings");
    expect(state().activeTabId).toBe("n1");
    expect(state().documentPanelCollapsed).toBe(false);
  });

  it("preserves an explicitly selected node when leaving Report in the same action", () => {
    renderAt("/?tabs=n1,n2&active=n2&focus=n2");
    act(() => dispatch().setView("report"));
    act(() => {
      dispatch().selectByCanvasClick("dataset");
      dispatch().setView("graph");
    });
    expect(state().activeTabId).toBe("dataset");
    expect(state().selectedKey).toBe("dataset");
    expect(state().focusKey).toBe("dataset");
    expect(state().tabs.map((tab) => tab.id)).toEqual([
      "n1", "n2", REPORT_REVIEW_TAB_ID, "dataset",
    ]);
  });

  it("enters Report by activating the system tab without changing node selection", () => {
    renderAt("/?tabs=n1,n2&active=n2&focus=n2");

    act(() => dispatch().setView("report"));

    expect(state().view).toBe("report");
    expect(state().activeTabId).toBe(REPORT_REVIEW_TAB_ID);
    expect(state().tabs.map((tab) => tab.id)).toEqual([
      "n1",
      "n2",
      REPORT_REVIEW_TAB_ID,
    ]);
    expect(state().selectedKey).toBe("n2");
    expect(state().focusKey).toBe("n2");
    expect(new URLSearchParams(ref.current!.search).get("active")).toBe(
      REPORT_REVIEW_TAB_ID,
    );
  });

  it("leaving Report restores the last node tab while retaining Report review", () => {
    renderAt("/?tabs=n1,n2&active=n2");

    act(() => dispatch().setView("report"));
    act(() => dispatch().setView("table"));

    expect(state().view).toBe("table");
    expect(state().activeTabId).toBe("n2");
    expect(state().lastNodeTabId).toBe("n2");
    expect(state().selectedKey).toBe("n2");
    expect(state().focusKey).toBe("n2");
    expect(state().tabs.map((tab) => tab.id)).toEqual([
      "n1",
      "n2",
      REPORT_REVIEW_TAB_ID,
    ]);
  });

  it("leaving Report with nothing else open shows the map, not an empty review", () => {
    renderAt("/");
    act(() => dispatch().setView("report"));
    expect(state().activeTabId).toBe("report:review");
    act(() => dispatch().setView("graph"));
    expect(state().activeTabId).toBeNull();
    act(() => dispatch().setView("report"));
    expect(state().activeTabId).toBe("report:review");
  });

  it("activating Report review directly does not pass it into node focus", () => {
    renderAt("/?tabs=n1,n2&active=n2&focus=n2");

    act(() => dispatch().setView("report"));
    act(() => dispatch().setView("table"));
    act(() => dispatch().selectByTabSwitch(REPORT_REVIEW_TAB_ID));

    expect(state().activeTabId).toBe(REPORT_REVIEW_TAB_ID);
    expect(state().lastNodeTabId).toBe("n2");
    expect(state().selectedKey).toBe("n2");
    expect(state().focusKey).toBe("n2");
  });

  it("setView updates URL view param", () => {
    renderAt("/");
    act(() => dispatch().setView("table"));
    expect(state().view).toBe("table");
    expect(new URLSearchParams(ref.current!.search).get("view")).toBe("table");
  });

  it("does not expose the old togglePanel collapse action", () => {
    renderAt("/");
    expect("togglePanel" in dispatch()).toBe(false);
  });

  it("setBottomPanel switches active panel id", () => {
    renderAt("/");
    act(() => dispatch().setBottomPanel("ai"));
    expect(state().bottomPanel).toBe("ai");
    const params = new URLSearchParams(ref.current!.search);
    expect(params.get("panel")).toBe("ai");
    expect(params.get("panelOpen")).toBeNull();
  });

  it("clearSearch removes q and resets searchCursor + searchCursorKey", () => {
    renderAt("/?q=income");
    act(() => dispatch().setSearchCursor(3));
    act(() => dispatch().setSearchCursorKey("model:ols"));
    expect(state().searchCursor).toBe(3);
    expect(state().searchCursorKey).toBe("model:ols");
    act(() => dispatch().clearSearch());
    expect(state().searchQuery).toBe("");
    expect(state().searchCursor).toBeNull();
    expect(state().searchCursorKey).toBeNull();
    expect(new URLSearchParams(ref.current!.search).get("q")).toBeNull();
  });

  it("F5: setSearchCursorKey stores/clears the cursor nodeKey (Tier 3, no URL)", () => {
    renderAt("/");
    expect(state().searchCursorKey).toBeNull();
    const before = ref.current!.search;
    act(() => dispatch().setSearchCursorKey("model:ols"));
    expect(state().searchCursorKey).toBe("model:ols");
    // Tier 3 — never touches the URL.
    expect(ref.current!.search).toBe(before);
    act(() => dispatch().setSearchCursorKey(null));
    expect(state().searchCursorKey).toBeNull();
  });
});

describe("selectedKey single-source invariant (F3 lock-in)", () => {
  it("selectedKey equals active tab's nodeKey", () => {
    renderAt("/?tabs=n1,n2&active=n2");
    expect(state().selectedKey).toBe("n2");
    const active = state().tabs.find((t) => t.id === state().activeTabId);
    expect(active?.kind === "node" ? active.nodeKey : undefined).toBe(
      state().selectedKey,
    );
  });

  it("selectedKey is null when no active tab", () => {
    renderAt("/");
    expect(state().activeTabId).toBeNull();
    expect(state().selectedKey).toBeNull();
  });

  it("selectedKey stays in sync after tab switch", () => {
    renderAt("/?tabs=n1,n2&active=n1");
    act(() => dispatch().selectByTabSwitch("n2"));
    expect(state().activeTabId).toBe("n2");
    expect(state().selectedKey).toBe("n2");
    const active = state().tabs.find((t) => t.id === "n2");
    expect(active?.kind === "node" ? active.nodeKey : undefined).toBe(
      state().selectedKey,
    );
  });

  it("selectedKey stays in sync after closeTab promotes new active", () => {
    renderAt("/?tabs=n1,n2,n3&active=n2");
    act(() => dispatch().closeTab("n2"));
    // n3 should be promoted (right neighbour takes slot)
    expect(state().activeTabId).toBe("n3");
    expect(state().selectedKey).toBe("n3");
  });

  it("selectedKey unchanged by pinFocus (focus ≠ selection)", () => {
    renderAt("/?tabs=nA&active=nA");
    const before = state().selectedKey;
    act(() => dispatch().pinFocus("nB"));
    expect(state().selectedKey).toBe(before);
    expect(state().focusKey).toBe("nB"); // focus moved, selection didn't
  });

  it("selectedKey unchanged by setFocusOnly (focus ≠ selection)", () => {
    renderAt("/?tabs=nA&active=nA");
    const before = state().selectedKey;
    act(() => dispatch().setFocusOnly("nB"));
    expect(state().selectedKey).toBe(before);
    expect(state().focusKey).toBe("nB"); // focus moved, selection didn't
  });

  it("selectedKey tracks first tab after canvas click from empty state", () => {
    renderAt("/");
    act(() => dispatch().selectByCanvasClick("nA"));
    expect(state().tabs.map((t) => t.id)).toEqual(["nA"]);
    expect(state().activeTabId).toBe("nA");
    expect(state().selectedKey).toBe("nA");
  });

  it("selectedKey survives LRU eviction correctly", () => {
    // Open 8 tabs (max), then open 9th — oldest evicted
    renderAt("/");
    for (const key of ["a", "b", "c", "d", "e", "f", "g", "h"]) {
      act(() => dispatch().selectByCanvasClick(key));
    }
    expect(state().tabs.length).toBe(8);
    expect(state().activeTabId).toBe("h");
    // Open 9th — "a" evicted
    act(() => dispatch().selectByCanvasClick("i"));
    expect(state().tabs.length).toBe(8);
    expect(state().tabs.find((t) => t.id === "a")).toBeUndefined();
    expect(state().activeTabId).toBe("i");
    expect(state().selectedKey).toBe("i");
  });
});

describe("contextMenu (Tier 3)", () => {
  it("does not expose Report review as a node context target", () => {
    renderAt("/");

    act(() =>
      dispatch().openContextMenu({
        nodeKey: REPORT_REVIEW_TAB_ID,
        x: 10,
        y: 20,
      }),
    );

    expect(state().contextMenu).toBeNull();
  });

  it("open + close are memory-only", () => {
    renderAt("/");
    const before = ref.current!.search;
    act(() =>
      dispatch().openContextMenu({ nodeKey: "n1", x: 10, y: 20 }),
    );
    expect(state().contextMenu).toEqual({ nodeKey: "n1", x: 10, y: 20 });
    expect(ref.current!.search).toBe(before);
    act(() => dispatch().closeContextMenu());
    expect(state().contextMenu).toBeNull();
  });
});
