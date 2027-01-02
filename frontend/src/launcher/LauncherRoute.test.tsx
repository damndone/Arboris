import {
  changeField, clickButton, expectButton, expectDisabledButton, expectFieldValue, expectNoTestId,
  expectNoText, expectText, findButton, findByTestId, getButton, queryByTestId,
} from "../fixtures/testControls";
import { jsonResponse, llmModelFixture, modelFields } from "../apiFixtures";
// v1.6.8 T10 — Launcher: recent projects (localStorage) + create-project
// modal. Mirrors App.test.tsx conventions: MemoryRouter + <App/>,
// vi.stubGlobal fetch, jsonResponse helper. The launcher renders under
// AppShell's Outlet, so we exercise it through <App/> at "/".
import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";

import App from "../App";
import { listRecents, touchRecent } from "./recents";
import { RecentProjectsPanel } from "./RecentProjectsPanel";
import { rootToSlug } from "../workbench/projectSlug";

type RouteFn = (url: string, init?: RequestInit) => Response | Promise<Response>;
function installFetchRouter(route: RouteFn) {
  (fetch as unknown as ReturnType<typeof vi.fn>).mockImplementation(
    (url: unknown, init?: RequestInit) => {
      const u = typeof url === "string" ? url : String(url);
      return Promise.resolve(route(u, init));
    }
  );
}

function renderAt(path = "/") {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>
  );
}

function RecentPanelHarness() {
  const navigate = useNavigate();
  const location = useLocation();
  return (
    <>
      <RecentProjectsPanel
        onOpenProject={(root) => navigate(`/p/${rootToSlug(root)}/graph`)}
      />
      {location.pathname.startsWith("/p/") && (
        <div data-testid="project-graph-route" />
      )}
    </>
  );
}

function renderPanel() {
  return render(
    <MemoryRouter initialEntries={["/"]}>
      <RecentPanelHarness />
    </MemoryRouter>,
  );
}

beforeAll(async () => {
  await import("../workbench/WorkbenchRouteContainer");
});

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn());
  try {
    localStorage.clear();
    // This suite retains the classic-shell compatibility contract.
    localStorage.setItem("workbench:workspace", "classic");
    localStorage.setItem("workbench.startOffline.v1", "1");
  } catch {
    // ignore
  }
  try {
    sessionStorage.clear();
  } catch {
    // ignore
  }
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("LauncherRoute", () => {
  // v1.6.12 (V10): bare `/` jumps straight into the last project; `?home=1`
  // aliases the Workbench Home view for that same project.
  it("V10: bare / with a recent redirects into its graph home", async () => {
    touchRecent("/tmp/alpha");
    installFetchRouter((url) => {
      if (url.includes("/runs")) return jsonResponse({ runs: [] });
      throw new Error(`unexpected fetch ${url}`);
    });
    renderAt("/");
    expect(await findByTestId("project-graph-route")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New project" })).not.toBeInTheDocument();
  });

  it("V10: bare / with NO recents still shows the launcher (no dead end)", async () => {
    renderAt("/");
    expect(await findButton("New project")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Projects" })).toBeInTheDocument();
    expect(screen.queryByText(/Econometrics/i)).toBeNull();
  });

  it("?launcher=1 stays on the launcher, the way out of a project that no longer opens", async () => {
    touchRecent("/tmp/deleted-project");
    installFetchRouter((url) => {
      if (url.includes("/runs")) return jsonResponse({ detail: "Project not found" }, { status: 404 });
      throw new Error(`unexpected fetch ${url}`);
    });
    renderAt("/?launcher=1");
    expectButton("New project");
    expectNoTestId("project-graph-route");
  });

  it("V10: ?home=1 aliases the latest project Workbench Home", async () => {
    touchRecent("/tmp/alpha");
    installFetchRouter((url) => {
      if (url.includes("/runs")) return jsonResponse({ runs: [] });
      throw new Error(`unexpected fetch ${url}`);
    });
    renderAt("/?home=1");
    expect(await findByTestId("project-graph-route")).toBeInTheDocument();
  });

  it("renders recent projects as cards (name + full root)", () => {
    touchRecent("/Users/me/项目规划/示例");
    touchRecent("/tmp/alpha");
    renderPanel();

    // Most-recent first; project name = last path segment, full root visible.
    expectText("alpha");
    expectText("/tmp/alpha");
    expectText("示例");
    expectText("/Users/me/项目规划/示例");
  });

  it("clicking a recent card probes the project then navigates to /p/<slug>/graph", async () => {
    touchRecent("/tmp/alpha");
    installFetchRouter((url) => {
      if (url.includes("/runs")) return jsonResponse({ runs: [] });
      throw new Error(`unexpected fetch ${url}`);
    });
    renderPanel();

    clickButton(/alpha/);

    expect(await findByTestId("project-graph-route")).toBeInTheDocument();
    // A successful open re-touches the recent.
    expect(listRecents()[0].root).toBe("/tmp/alpha");
  });

  it("create modal: opens, creates the project, navigates, and records the recent", async () => {
    installFetchRouter((url, init) => {
      if (url.includes("/projects") && init?.method === "POST") {
        return jsonResponse({ project_root: "/tmp/demo" });
      }
      if (url.includes("/runs")) return jsonResponse({ runs: [] });
      throw new Error(`unexpected fetch ${url}`);
    });
    renderAt("/");

    fireEvent.click(await findButton("New project"));
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    changeField("parent folder", "/tmp");
    changeField("project name", "demo");
    clickButton("Create project");

    expect(await findByTestId("project-graph-route")).toBeInTheDocument();

    const fetchMock = fetch as unknown as ReturnType<typeof vi.fn>;
    const postCall = fetchMock.mock.calls.find(
      ([, init]) => (init as RequestInit | undefined)?.method === "POST"
    );
    expect(postCall).toBeTruthy();
    expect(String(postCall?.[0])).toContain("/projects");
    expect(listRecents()[0].root).toBe("/tmp/demo");
  });

  it("create modal starts in the latest project's folder and shows where the project will go", () => {
    touchRecent("/Users/me/work/alpha");
    renderAt("/?launcher=1");
    clickButton("New project");
    expectFieldValue("parent folder", "/Users/me/work");
    changeField("project name", "beta");
    expect(screen.getByTitle("/Users/me/work/beta")).toHaveTextContent("/Users/me/work/beta");
    clickButton("Cancel");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("create modal validation: empty parent or bad name disables Create", async () => {
    renderAt("/");
    fireEvent.click(await findButton("New project"));

    // Empty parent → disabled.
    const create = getButton("Create project");
    expect(create).toBeDisabled();

    // Valid parent + name → enabled.
    changeField("parent folder", "/tmp");
    expect(create).toBeEnabled();

    // Path separator in name → disabled again.
    changeField("project name", "a/b");
    expect(create).toBeDisabled();

    // Empty name → disabled.
    changeField("project name", "");
    expect(create).toBeDisabled();
  });

  it("create modal keeps Browse as a guarded helper without synthesizing fake absolute paths", async () => {
    renderAt("/");
    fireEvent.click(await findButton("New project"));

    expectButton("Browse");
    const folder = screen.getByLabelText("folder picker");
    const picked = new File(["x"], "data.csv", { type: "text/csv" }) as File & {
      webkitRelativePath?: string;
    };
    Object.defineProperty(picked, "webkitRelativePath", {
      value: "picked-project/data.csv",
    });
    fireEvent.change(folder, { target: { files: [picked] } });

    expectFieldValue("parent folder", "");
    expectFieldValue("project name", "picked-project");
    expect(
      await screen.findByText(/not an absolute parent directory the backend can reach/),
    ).toBeInTheDocument();
    expectDisabledButton("Create project");
  });

  it("stale recent: PROJECT_NOT_FOUND marks the row Missing with a remove action, no navigation", async () => {
    touchRecent("/gone/project");
    installFetchRouter((url) => {
      if (url.includes("/runs")) {
        return jsonResponse(
          { error: { code: "PROJECT_NOT_FOUND", message: "Project not found", details: {} } },
          { status: 404 }
        );
      }
      throw new Error(`unexpected fetch ${url}`);
    });
    renderPanel();

    clickButton(/project/);

    expect(await screen.findByText("Missing")).toBeInTheDocument();
    expect(queryByTestId("project-graph-route")).not.toBeInTheDocument();

    clickButton("Remove");
    await waitFor(() => {
      expectNoText("/gone/project");
    });
    expect(listRecents()).toEqual([]);
  });

  it("corrupt localStorage → no list, New project still offered", async () => {
    localStorage.setItem("workbench.recentProjects.v1", "{not json");
    renderAt("/");
    expect(screen.queryByRole("list", { name: "recent projects" })).toBeNull();
    expect(await findButton("New project")).toBeInTheDocument();
  });

  // ── T11 ride-alongs (T10 review) ──

  it("R1: a second click while a probe is in flight is ignored (single probe)", async () => {
    touchRecent("/tmp/alpha");
    let resolveProbe: (r: Response) => void = () => {};
    const probe = new Promise<Response>((resolve) => {
      resolveProbe = resolve;
    });
    (fetch as unknown as ReturnType<typeof vi.fn>).mockImplementation(
      () => probe
    );
    renderPanel();

    const card = getButton(/alpha/);
    fireEvent.click(card);
    fireEvent.click(card); // double-click: guarded, no second fetch
    const fetchMock = fetch as unknown as ReturnType<typeof vi.fn>;
    expect(fetchMock).toHaveBeenCalledTimes(1);

    resolveProbe(jsonResponse({ runs: [] }));
    await findByTestId("project-graph-route");
  });

  it("R4: reopening the create modal resets parent/name/error state", async () => {
    installFetchRouter((url, init) => {
      if (url.includes("/projects") && init?.method === "POST") {
        return jsonResponse(
          { error: { code: "X", message: "boom", details: {} } },
          { status: 422 }
        );
      }
      return jsonResponse({});
    });
    renderAt("/");

    // First open: type a parent, trigger a failing create → inline error.
    fireEvent.click(await findButton("New project"));
    changeField("parent folder", "/tmp");
    changeField("project name", "boom");
    clickButton("Create project");
    expect(await screen.findByRole("alert")).toBeInTheDocument();

    // Close then reopen: fields and error are reset to pristine defaults.
    clickButton("Close");
    clickButton("New project");

    expectFieldValue("parent folder", "");
    expectFieldValue("project name", "demo");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

describe("Start-screen settings and Agent", () => {
  const configured = { configured: true, model: "nvidia/nemotron-3-ultra-550b-a55b", key_present: true };
  const proposal = {
    operation_id: "project.create",
    parent: "/Users/demo/Arboris",
    name: "工资分析",
    project_root: "/Users/demo/Arboris/工资分析",
  };

  const superVl = llmModelFixture({ ...modelFields("Nemotron 3.5 Super VL", "nvidia/super-vl", 262_144),
    reasoning_efforts: ["low", "high"], reasoning_effort: "high" });
  const glm = llmModelFixture(modelFields("GLM 5.3 Flash", "z-ai/glm-flash", 1_048_576));
  const provider = { id: "nvidia", name: "NVIDIA NIM", model: superVl.request_model, models: [superVl, glm] };

  function installProvider(save: (body: Record<string, unknown>) => Response) {
    installFetchRouter((url, init) => {
      if (url.includes("/llm/config")) return jsonResponse({ ...configured, model: provider.model, provider_id: provider.id });
      if (init?.method === "PUT") return save(JSON.parse(String(init.body)));
      if (url.includes("/llm/providers")) return jsonResponse({ active_provider_id: provider.id, providers: [provider] });
      return jsonResponse({});
    });
  }

  it("names the active model, and without text it cannot send", async () => {
    installFetchRouter((url) => jsonResponse(url.includes("/llm/config") ? configured : {}));
    renderAt("/");
    expect(await findButton("Model: nvidia/nemotron-3-ultra-550b-a55b")).toBeInTheDocument();
    expectDisabledButton("Send");
    changeField("Message the Agent", "你好");
    expect(getButton("Send")).toBeEnabled();
  });

  it("switches the saved model and its settings from the composer", async () => {
    const saved: Record<string, unknown>[] = [];
    installProvider((body) => {
      saved.push(body);
      return jsonResponse({ ...provider, model: glm.request_model, ...body });
    });
    renderAt("/");
    fireEvent.click(await findButton("Model: Nemotron 3.5 Super VL"));
    fireEvent.click(screen.getByRole("radio", { name: "Nemotron 3.5 Super VL" }));
    fireEvent.click(screen.getByRole("radio", { name: "GLM 5.3 Flash" }));
    expect(await findButton("Model: GLM 5.3 Flash")).toBeInTheDocument();
    expect(saved).toEqual([{ model: glm.request_model }]);
    fireEvent.keyDown(screen.getByRole("slider", { name: "Context" }), { key: "Home" });
    await waitFor(() => expect(saved).toHaveLength(2));
    expect(saved[1]).toEqual({ models: [superVl, { ...glm, context_limit_tokens: 64_000 }] });
    expect(await screen.findByRole("img", { name: /out of 64,000$/ })).toBeInTheDocument();
  });

  it("a refused switch keeps the model and shows why", async () => {
    installProvider(() => jsonResponse({ error: { code: "X", message: "Model not in this provider.", details: {} } }, { status: 422 }));
    renderAt("/");
    fireEvent.click(await findButton("Model: Nemotron 3.5 Super VL"));
    fireEvent.click(screen.getByRole("radio", { name: "GLM 5.3 Flash" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Model not in this provider.");
    expect(getButton("Model: Nemotron 3.5 Super VL")).toBeInTheDocument();
  });

  it("shows how much of the model's window the next message uses", async () => {
    installProvider(() => jsonResponse(provider));
    renderAt("/");
    expect(await screen.findByRole("img", { name: "Context usage: 0%, 262,144 tokens remaining out of 262,144" })).toBeInTheDocument();
    changeField("Message the Agent", "你好");
    expect(screen.getByRole("img", { name: "Context usage: 0%, 262,142 tokens remaining out of 262,144" })).toBeInTheDocument();
  });

  it("working offline locks the composer; the lock opens the provider settings", async () => {
    installFetchRouter((url) => {
      if (url.includes("/llm/config")) return jsonResponse({ configured: false, key_present: false });
      return jsonResponse({});
    });
    renderAt("/");
    expect(await findButton("Connect an API")).toBeInTheDocument();
    expect(screen.getByLabelText("Message the Agent")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Send" })).toBeNull();
    clickButton("Unlock the Agent");
    expect(await screen.findByRole("heading", { name: "LLM providers" })).toBeInTheDocument();
  });

  it.each([
    ["reported", { prompt_tokens: 101, completion_tokens: 6, total_tokens: 107 }, "101 in · 6 out · 107 tokens"],
    ["unavailable", null, "Token usage unavailable"],
    ["invalid", null, "Token usage invalid"],
  ] as const)("distinguishes %s usage from the estimated context window", async (usage_status, usage, expected) => {
    installFetchRouter((url) => {
      if (url.includes("/llm/config")) return jsonResponse(configured);
      if (url.includes("/agent/launcher/turns")) return jsonResponse({ scope: "launcher", reply: "Ready", proposal: null, usage, usage_status });
      return jsonResponse({});
    });
    renderAt("/");
    fireEvent.change(await screen.findByLabelText("Message the Agent"), { target: { value: "Hello" } });
    clickButton("Send");
    expect(await screen.findByText(expected)).toBeInTheDocument();
  });

  it("a declined proposal keeps its folder as text and offers no actions", async () => {
    installFetchRouter((url) => {
      if (url.includes("/llm/config")) return jsonResponse(configured);
      if (url.includes("/agent/launcher/turns")) return jsonResponse({ scope: "launcher", reply: "", proposal });
      return jsonResponse({});
    });
    renderAt("/");
    fireEvent.change(await screen.findByLabelText("Message the Agent"), { target: { value: "新建项目 工资分析" } });
    clickButton("Send");
    fireEvent.click(await findButton("Decline"));
    const card = screen.getByRole("group", { name: "New project" });
    expect(card).toHaveTextContent("/Users/demo/Arboris");
    expect(screen.queryByLabelText("project folder")).toBeNull();
    expect(screen.queryByRole("button", { name: "Create and open" })).toBeNull();
  });

  it("with no provider, the start screen opens provider settings without a project", async () => {
    installFetchRouter((url) => {
      if (url.includes("/llm/config")) return jsonResponse({ configured: false, key_present: false });
      if (url.includes("/llm/providers")) return jsonResponse({ active_provider_id: null, providers: [] });
      return jsonResponse({});
    });
    renderAt("/");
    fireEvent.click(await findButton("Connect an API"));
    expect(await screen.findByRole("heading", { name: "LLM providers" })).toBeInTheDocument();
    expectButton("Add provider");
    clickButton("Back");
    expect(await screen.findByRole("heading", { name: "Projects" })).toBeInTheDocument();
    clickButton("Settings");
    expect(await findButton(/^LLM providers/)).toBeInTheDocument();
    expectButton(/^Appearance/);
    expect(screen.queryByRole("button", { name: "Agent permissions" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Add provider" })).toBeNull();
    clickButton("Settings");
    expect(await screen.findByRole("heading", { name: "Projects" })).toBeInTheDocument();
  });

  it("a first start asks how to work; working offline is remembered and leads to New project", async () => {
    localStorage.removeItem("workbench.startOffline.v1");
    installFetchRouter((url) => jsonResponse(url.includes("/llm/config") ? { configured: false, key_present: false } : {}));
    const first = renderAt("/");
    expect(await screen.findByRole("heading", { name: "Welcome to Arboris" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Message the Agent")).toBeNull();
    expect(screen.queryByRole("button", { name: "New project" })).toBeNull();
    clickButton(/^Work offline/);
    expect(await findButton("Unlock the Agent")).toBeInTheDocument();
    expect(getButton("New project")).toHaveAttribute("data-variant", "primary");
    first.unmount();
    renderAt("/");
    expect(await findButton("New project")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Work offline/ })).toBeNull();
  });

  it("connecting from the first start opens the providers; leaving without one asks again", async () => {
    localStorage.removeItem("workbench.startOffline.v1");
    installFetchRouter((url) => {
      if (url.includes("/llm/config")) return jsonResponse({ configured: false, key_present: false });
      if (url.includes("/llm/providers")) return jsonResponse({ active_provider_id: null, providers: [] });
      return jsonResponse({});
    });
    renderAt("/");
    fireEvent.click(await findButton(/^Connect an API/));
    expect(await screen.findByRole("heading", { name: "LLM providers" })).toBeInTheDocument();
    clickButton("Back");
    expect(await findButton(/^Work offline/)).toBeInTheDocument();
  });

  it("a connected model skips the first-start question", async () => {
    localStorage.removeItem("workbench.startOffline.v1");
    installFetchRouter((url) => jsonResponse(url.includes("/llm/config") ? configured : {}));
    renderAt("/");
    expect(await screen.findByLabelText("Message the Agent")).toBeEnabled();
    expect(screen.queryByRole("button", { name: /^Work offline/ })).toBeNull();
  });

  it("an unreachable server keeps manual work open and shows the error", async () => {
    localStorage.removeItem("workbench.startOffline.v1");
    installFetchRouter((url) => {
      if (url.includes("/llm/config")) throw new Error("Failed to fetch");
      return jsonResponse({});
    });
    renderAt("/");
    expect(await screen.findByRole("alert")).toHaveTextContent("Failed to fetch");
    expectButton("New project");
  });

  it("asking the Agent for a project proposes it, and approval creates it through POST /projects and opens it", async () => {
    const posts: { url: string; body: unknown }[] = [];
    installFetchRouter((url, init) => {
      if (url.includes("/llm/config")) return jsonResponse(configured);
      if (init?.method === "POST") posts.push({ url, body: JSON.parse(String(init.body)) });
      if (url.includes("/agent/launcher/turns")) return jsonResponse({ scope: "launcher", reply: "好的。", proposal });
      if (url.includes("/projects") && init?.method === "POST") return jsonResponse({ project_root: proposal.project_root });
      if (url.includes("/runs")) return jsonResponse({ runs: [] });
      return jsonResponse({});
    });
    renderAt("/");
    fireEvent.change(await screen.findByLabelText("Message the Agent"), { target: { value: "帮我新建一个项目叫工资分析" } });
    clickButton("Send");
    const card = await screen.findByRole("group", { name: "New project" });
    expect(card).toHaveTextContent("工资分析");
    expectFieldValue("project folder", "/Users/demo/Arboris");
    expect(posts.filter((post) => post.url.includes("/projects"))).toEqual([]);
    expect(posts[0].body).toEqual({ messages: [{ role: "user", content: "帮我新建一个项目叫工资分析" }] });
    clickButton("Create and open");
    expect(await findByTestId("project-graph-route")).toBeInTheDocument();
    expect(posts.find((post) => post.url.includes("/projects"))?.body).toEqual({ parent: "/Users/demo/Arboris", name: "工资分析" });
    expect(listRecents()[0].root).toBe(proposal.project_root);
  });

  it("a refused create stays on the card with the shared validation message", async () => {
    installFetchRouter((url, init) => {
      if (url.includes("/llm/config")) return jsonResponse(configured);
      if (url.includes("/agent/launcher/turns")) return jsonResponse({ scope: "launcher", reply: "", proposal });
      if (url.includes("/projects") && init?.method === "POST") {
        return jsonResponse({ error: { code: "INVALID_PATH", message: "Project parent path must be absolute.", details: {} } }, { status: 422 });
      }
      return jsonResponse({});
    });
    renderAt("/");
    fireEvent.change(await screen.findByLabelText("Message the Agent"), { target: { value: "新建项目 工资分析" } });
    clickButton("Send");
    fireEvent.change(await screen.findByLabelText("project folder"), { target: { value: "relative" } });
    clickButton("Create and open");
    expect(await screen.findByRole("alert")).toHaveTextContent("Project parent path must be absolute.");
    expect(getButton("Create and open")).toBeEnabled();
    clickButton("Decline");
    expectText("Declined");
  });

  it("Stop ends a running turn and says so; provider errors stay visible", async () => {
    let turns = 0;
    installFetchRouter((url, init) => {
      if (url.includes("/llm/config")) return jsonResponse(configured);
      if (url.includes("/agent/launcher/turns")) {
        turns += 1;
        if (turns === 2) {
          return jsonResponse({ error: { code: "LLM_UPSTREAM_ERROR", message: "LLM provider returned an error: 429", details: {} } }, { status: 502 });
        }
        return new Promise<Response>((_, reject) => {
          init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
        });
      }
      return jsonResponse({});
    });
    renderAt("/");
    fireEvent.change(await screen.findByLabelText("Message the Agent"), { target: { value: "你好" } });
    clickButton("Send");
    expect(await screen.findByText("Working…")).toBeInTheDocument();
    clickButton("Stop");
    expect(await screen.findByText("Stopped")).toBeInTheDocument();
    expect(screen.queryByText("Working…")).toBeNull();
    changeField("Message the Agent", "再试一次");
    clickButton("Send");
    expect(await screen.findByRole("alert")).toHaveTextContent("[HTTP 502] LLM provider returned an error: 429");
  });
});
