import {
  clickButton, clickByTestId, expectContent, expectFieldValue, expectNoTestId, expectNoText, expectTestId,
  expectText, findButton, findByTestId, getButton, getByTestId, queryByTestId,
} from "../fixtures/testControls";
import { AgentAvailability } from "../workbench/featureFlags";
import "@testing-library/jest-dom/vitest";
import { StrictMode } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ComparePlansView } from "./ComparePlansView";
import { draftReceiptFixture, readCanonicalFixture } from "./fixtures/canonicalMocks";
import { previewFile, uploadDataset, type FilePreview } from "../api";
import { loadAiActivity } from "../aiActivity/aiActivityLog";
import {
  AgentSurfaceContext,
  type AgentSurfaceContextValue,
} from "../workbench/agent/AgentSurfaceContext";
import {
  useWorkbenchOptional,
  WorkbenchStateProvider,
} from "../workbench/WorkbenchStateProvider";
import { ForestContext } from "../workbench/ForestContext";
import type { ForestViewModel } from "../lineage/api/graphViewTypes";
import {
  cancelNotebookPlanning,
  compileNotebookContext,
  confirmNotebookOption,
  confirmAndExecuteNotebookOption,
  ensureNotebookDatasetProjection,
  ensureNotebookProjection,
  getNotebook,
  getNotebookTrace,
  listNotebooks,
  listNotebookOptions,
  listNotebookNotes,
  saveNotebookNote,
  proposeNotebookOptions,
  revalidateStoredNotebookOption,
  recordNotebookDecision,
  updateNotebookFocus,
  type NotebookMaterializationResponse,
  type NotebookOptionsResponse,
} from "./notebookApi";
import {
  listDomainMemoryCandidates,
  reviewDomainMemoryCandidate,
} from "./domainMemoryApi";
import { lessonFixture, candidateRejectedFixture,
  notebookOptionsFixture,
  notebookProjectionFixture,
  notebookViewFixture,
  planningContextFixture, } from "../apiFixtures";

vi.mock("./notebookApi", () => ({
  cancelNotebookPlanning: vi.fn(),
  compileNotebookContext: vi.fn(),
  confirmNotebookOption: vi.fn(),
  confirmAndExecuteNotebookOption: vi.fn(),
  ensureNotebookDatasetProjection: vi.fn(),
  ensureNotebookProjection: vi.fn(),
  getNotebook: vi.fn(),
  getNotebookTrace: vi.fn(),
  listNotebooks: vi.fn(),
  listNotebookOptions: vi.fn(),
  listNotebookNotes: vi.fn(),
  saveNotebookNote: vi.fn(),
  proposeNotebookOptions: vi.fn(),
  recordNotebookDecision: vi.fn(),
  revalidateStoredNotebookOption: vi.fn(),
  updateNotebookFocus: vi.fn(),
}));

vi.mock("./domainMemoryApi", () => ({
  listDomainMemoryCandidates: vi.fn(),
  reviewDomainMemoryCandidate: vi.fn(),
}));

vi.mock("../api", () => ({
  previewFile: vi.fn(),
  uploadDataset: vi.fn(),
}));

function PanelProbe() {
  const workbench = useWorkbenchOptional();
  return <span data-testid="selected-bottom-panel">{workbench?.state.bottomPanel ?? "none"}</span>;
}

function LocationProbe() {
  const location = useLocation();
  return (
    <span data-testid="location-search">
      {JSON.stringify(Object.fromEntries(new URLSearchParams(location.search)))}
    </span>
  );
}

function genesisMaterializationResponse() {
  const draftHash = `sha256:${"d".repeat(64)}`;
  return {
    draft: {
      draft_id: "draft_genesis_01",
    } as unknown as NotebookMaterializationResponse["draft"],
    draft_hash: draftHash,
    materialization: draftReceiptFixture(),
    trace_id: "trace_materialize",
  };
}

const context = planningContextFixture({
  context_id: "ctx_1",
  context_profile: "notebook-plan/v1",
  generation_context_hash: "sha256:context",
  freshness_dependency_fingerprint: "fresh1:premises",
  artifact_type_counts: { time_series_json: 1 },
  omissions: [],
  budget_report: {
    sections: [],
    total_used_bytes: 100,
    total_budget_bytes: 1000,
  },
  source_manifest: [],
});

function optionsForRun(...options: NotebookOptionsResponse["options"]) {
  return notebookOptionsFixture({ context, options, trace_id: "trace_1" });
}

function listRunOptions(...options: NotebookOptionsResponse["options"]) {
  vi.mocked(listNotebookOptions).mockResolvedValue(optionsForRun(...options));
}

function listSelectedOption() {
  const selected = readCanonicalFixture("notebook_option_revision_v11");
  selected.lifecycle_status = "selected";
  listRunOptions(selected);
  return selected;
}

function notebookForActiveRun() {
  return (
    <MemoryRouter initialEntries={["/p/project/graph?view=notebook"]}>
      <ComparePlansView projectRoot="/tmp/project" activeRunId="run_head" />
    </MemoryRouter>
  );
}

function savedNotebook() {
  return (
    <MemoryRouter initialEntries={["/p/project/graph?view=notebook&notebook=nb_1"]}>
      <ComparePlansView projectRoot="/tmp/project" />
    </MemoryRouter>
  );
}

async function waitForEmptyNotebook() {
  await waitFor(() => expect(getByTestId("notebook-surface")).toHaveAttribute("data-state", "empty"));
}

async function executeSelectedOption() {
  await waitFor(() => expect(getByTestId("option-execute")).toBeEnabled());
  await act(async () => { clickByTestId("option-execute"); });
}

describe("ComparePlansView", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    window.localStorage.clear();
    vi.mocked(uploadDataset).mockResolvedValue({ sha256: "a".repeat(64), filename: "data.csv" });
    vi.mocked(ensureNotebookProjection).mockResolvedValue(notebookProjectionFixture({
      notebook_id: "nb_1",
      run_family_id: "family_1",
      title: "Analysis",
      created_by: "user",
      active_head_run_id: null,
      user_focus: { goal: "Compare the available analysis options." },
    }));
    vi.mocked(ensureNotebookDatasetProjection).mockResolvedValue(notebookProjectionFixture({
      notebook_id: "nb_dataset",
      run_family_id: "family_dataset",
      title: "New analysis from source data",
      created_by: "user",
      active_head_run_id: null,
      user_focus: {},
    }));
    vi.mocked(getNotebook).mockResolvedValue(notebookViewFixture({
      notebook_id: "nb_1",
      run_family_id: "family_1",
      title: "Analysis",
      created_by: "user",
      active_head_run_id: "run_head",
      user_focus: { goal: "Compare the available analysis options." },
    }));
    vi.mocked(compileNotebookContext).mockResolvedValue(context);
    listRunOptions();
    vi.mocked(listNotebookNotes).mockResolvedValue([]);
    vi.mocked(proposeNotebookOptions).mockResolvedValue(optionsForRun());
    vi.mocked(getNotebookTrace).mockResolvedValue({ trace_id: "trace_1", events: [] });
    vi.mocked(listNotebooks).mockResolvedValue([]);
    vi.mocked(recordNotebookDecision).mockResolvedValue(readCanonicalFixture("notebook_option_revision"));
    vi.mocked(updateNotebookFocus).mockResolvedValue(notebookViewFixture({
      notebook_id: "nb_1",
      run_family_id: "family_1",
      title: "Analysis",
      created_by: "user",
      active_head_run_id: "run_head",
      user_focus: { goal: "Compare the available analysis options." },
    }));
    vi.mocked(cancelNotebookPlanning).mockResolvedValue({
      attempt_id: "attempt-test",
      status: "cancelled",
    });
    vi.mocked(listDomainMemoryCandidates).mockResolvedValue({
      candidates: [],
      memory_authority: "server_owned",
    });
    vi.mocked(reviewDomainMemoryCandidate).mockResolvedValue(candidateRejectedFixture());
  });

  it("standalone notebooks save the goal without starting model planning", async () => {
    vi.mocked(listNotebookOptions).mockResolvedValue({ options: [], trace_id: null } as unknown as NotebookOptionsResponse);
    render(<MemoryRouter><AgentAvailability.Provider value={false}>
      <ComparePlansView projectRoot="/tmp/project" activeRunId="run_head" />
    </AgentAvailability.Provider></MemoryRouter>);
    expect(await findByTestId("notebook-empty")).toBeInTheDocument();
    expect(compileNotebookContext).toHaveBeenCalledOnce();
    fireEvent.change(getByTestId("notebook-user-intent-input"), { target: { value: "Estimate wages" } });
    clickButton("Save goal");
    await waitFor(() => expect(updateNotebookFocus).toHaveBeenCalledWith("/tmp/project", "nb_1", expect.objectContaining({ goal: "Estimate wages" })));
    expect(proposeNotebookOptions).not.toHaveBeenCalled();
  });

  it("opens a saved goal without silently requesting paid planning when there are no options", async () => {
    vi.mocked(listNotebookOptions).mockResolvedValue({ options: [], trace_id: null } as unknown as NotebookOptionsResponse);
    render(<MemoryRouter><ComparePlansView projectRoot="/tmp/project" activeRunId="run_head" /></MemoryRouter>);
    expect(await findByTestId("notebook-empty")).toBeInTheDocument();
    expect(proposeNotebookOptions).not.toHaveBeenCalled();
    clickByTestId("notebook-submit-intent");
    await waitFor(() => expect(proposeNotebookOptions).toHaveBeenCalledOnce());
  });

  it("links to Settings only while the project has memory suggestions to review", async () => {
    vi.mocked(listDomainMemoryCandidates).mockResolvedValue({
      candidates: [lessonFixture("candidate-notebook", 3, "Use the declared time index.")],
      memory_authority: "server_owned",
    });

    render(notebookForActiveRun());

    expect(await findByTestId("notebook-manage-memory")).toHaveTextContent("Review 1 memory suggestion");
    expect(listDomainMemoryCandidates).toHaveBeenCalledWith("/tmp/project");
    expectNoTestId("domain-memory-review-queue");
    expect(reviewDomainMemoryCandidate).not.toHaveBeenCalled();
  });

  it("shows no memory control when nothing waits for review", async () => {
    render(notebookForActiveRun());

    await waitFor(() => expect(listDomainMemoryCandidates).toHaveBeenCalled());
    expectNoTestId("notebook-manage-memory");
    expect(screen.queryByText(/Memory is managed per project/)).toBeNull();
  });

  it("keeps a candidate queue failure visible without inventing a local fallback", async () => {
    vi.mocked(listDomainMemoryCandidates).mockRejectedValue(
      Object.assign(new Error("candidate store unavailable"), {
        code: "DOMAIN_MEMORY_CANDIDATES_UNAVAILABLE",
      }),
    );

    render(notebookForActiveRun());

    expect(await findByTestId("domain-memory-candidate-error")).toHaveTextContent(
      "DOMAIN_MEMORY_CANDIDATES_UNAVAILABLE",
    );
    expectNoTestId("domain-memory-review-queue");
  });

  it("does not render a former project's queue after the project changes", async () => {
    vi.mocked(listDomainMemoryCandidates).mockImplementation(async (root) => {
      if (root === "/tmp/project-a") {
        await new Promise((resolve) => setTimeout(resolve, 30));
        return {
          candidates: [lessonFixture("candidate-old", 1, "Old project only.", "needs_review", [])],
          memory_authority: "server_owned",
        };
      }
      return { candidates: [], memory_authority: "server_owned" };
    });

    const view = render(
      <MemoryRouter initialEntries={["/p/project/graph?view=notebook"]}>
        <ComparePlansView projectRoot="/tmp/project-a" activeRunId="run_head" />
      </MemoryRouter>,
    );
    view.rerender(
      <MemoryRouter initialEntries={["/p/project/graph?view=notebook"]}>
        <ComparePlansView projectRoot="/tmp/project-b" activeRunId="run_head" />
      </MemoryRouter>,
    );

    await waitFor(() => expect(listDomainMemoryCandidates).toHaveBeenCalledWith("/tmp/project-b"));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(screen.queryByText("Old project only.")).toBeNull();
  });

  it("creates a notebook, compiles context, proposes options, and renders the real surface", async () => {
    vi.mocked(proposeNotebookOptions).mockResolvedValue(optionsForRun(readCanonicalFixture("notebook_option_revision")));

    render(
      <StrictMode>
        <MemoryRouter initialEntries={["/p/project/graph?view=notebook"]}>
          <ComparePlansView projectRoot="/tmp/project" activeRunId="run_head" />
        </MemoryRouter>
      </StrictMode>,
    );

    await waitFor(() => expectTestId("plan-comparison-view"));
    clickByTestId("notebook-submit-intent");
    await findByTestId("notebook-option-list");
    expectTestId("notebook-option-list");
    expect(ensureNotebookProjection).toHaveBeenCalledOnce();
    expect(ensureNotebookProjection).toHaveBeenCalledWith("/tmp/project", {
      from_run_id: "run_head",
      created_by: "user",
      title: "Analysis Notebook",
    });
    expect(listNotebookOptions).toHaveBeenCalledWith("/tmp/project", "nb_1");
    expect(compileNotebookContext).not.toHaveBeenCalled();
    expect(proposeNotebookOptions).toHaveBeenCalledWith(
      "/tmp/project",
      "nb_1",
      3,
      {
        attemptId: expect.stringMatching(/^attempt_/),
        signal: expect.any(AbortSignal),
      },
    );
  });

  it("accepts a valid v2 domain-memory projection when no memory is eligible", async () => {
    const memoryContext = {
      ...context,
      domain_memory_projection: {
        contract_version: "domain-memory-context-input/v3" as const,
        retrieval_ref: "retrieval-memory-empty",
        scope_ref: "scope-memory-private",
        outcome: "empty" as const,
        reason: "no_eligible_memory",
        entries: [],
        omissions: [{
          memory_id: "memory-unadjusted",
          revision: 1,
          reason: "predicate_mismatch",
        }],
        bounded: true,
        preference_ref: "preference-memory",
        memory_authority: "non_authoritative" as const,
      },
    };
    vi.mocked(compileNotebookContext).mockResolvedValue(memoryContext);
    vi.mocked(listNotebookOptions).mockResolvedValue(notebookOptionsFixture({
      context: memoryContext,
      options: [],
      trace_id: "trace_memory_empty",
    }));
    vi.mocked(proposeNotebookOptions).mockResolvedValue(notebookOptionsFixture({
      context: memoryContext,
      options: [],
      trace_id: "trace_memory_empty",
    }));

    render(notebookForActiveRun());

    await waitFor(() =>
      expect(getByTestId("notebook-surface")).toHaveAttribute("data-state", "empty"),
    );
    expectNoTestId("notebook-error");
  });

  it("opens shared Settings through a navigation intent instead of local memory switches", async () => {
    vi.mocked(listDomainMemoryCandidates).mockResolvedValue({
      candidates: [lessonFixture("c", 1, "Lesson.", "needs_review", [])],
      memory_authority: "server_owned",
    });
    render(
      <MemoryRouter initialEntries={["/p/project/graph?view=notebook"]}>
        <ComparePlansView projectRoot="/tmp/project" activeRunId="run_head" />
        <LocationProbe />
      </MemoryRouter>,
    );

    await findByTestId("notebook-manage-memory");
    clickByTestId("notebook-manage-memory");

    expectContent("location-search", '"memory_settings":"1"');
    expect(getByTestId("location-search")).not.toHaveTextContent("domain_memory_use");
  });

  it("opens shared Settings directly when the host provides the memory-settings action", async () => {
    vi.mocked(listDomainMemoryCandidates).mockResolvedValue({
      candidates: [lessonFixture("c", 1, "Lesson.", "needs_review", [])],
      memory_authority: "server_owned",
    });
    const onOpenMemorySettings = vi.fn();
    render(
      <MemoryRouter initialEntries={["/p/project/graph?view=notebook"]}>
        <ComparePlansView
          projectRoot="/tmp/project"
          activeRunId="run_head"
          onOpenMemorySettings={onOpenMemorySettings}
        />
      </MemoryRouter>,
    );

    await findByTestId("notebook-manage-memory");
    clickByTestId("notebook-manage-memory");

    expect(onOpenMemorySettings).toHaveBeenCalledOnce();
  });

  it("renders a typed API failure without pretending the notebook is empty", async () => {
    vi.mocked(ensureNotebookProjection).mockRejectedValue(
      Object.assign(new Error("project missing"), { code: "PROJECT_NOT_FOUND" }),
    );

    render(notebookForActiveRun());

    await waitFor(() => expect(getByTestId("notebook-surface")).toHaveAttribute("data-state", "error"));
    expectContent("notebook-error", "PROJECT_NOT_FOUND");
    expectNoTestId("notebook-empty");
  });

  it("does not ask the planner for options until the user has described the goal", async () => {
    vi.mocked(getNotebook).mockResolvedValue(notebookViewFixture({
      notebook_id: "nb_1",
      run_family_id: "family_1",
      title: "Analysis",
      created_by: "user",
      active_head_run_id: "run_head",
      user_focus: {},
    }));

    render(
      <MemoryRouter initialEntries={["/p/project/graph?view=notebook&notebook=nb_1"]}>
        <ComparePlansView projectRoot="/tmp/project" activeRunId="run_head" />
      </MemoryRouter>,
    );

    await waitForEmptyNotebook();
    expect(proposeNotebookOptions).not.toHaveBeenCalled();

    expect(getByTestId("notebook-submit-intent")).toBeDisabled();
    expect(proposeNotebookOptions).not.toHaveBeenCalled();
  });

  it("uploads a zero-run dataset and binds the Notebook to the verified upload", async () => {
    render(
      <MemoryRouter initialEntries={["/p/project/graph?view=notebook"]}>
        <ComparePlansView projectRoot="/tmp/project" />
      </MemoryRouter>,
    );

    expectTestId("notebook-dataset-start");
    expectContent("notebook-dataset-start", "same verified data store");
    expectContent("notebook-dataset-start", "does not call a model or create a Run");
    fireEvent.change(screen.getByLabelText("Dataset"), {
      target: { files: [new File(["outcome,predictor\n1,2"], "data.csv", { type: "text/csv" })] },
    });

    await waitFor(() => expect(ensureNotebookProjection).toHaveBeenCalledWith("/tmp/project", {
      dataset: {
        upload_sha256: "a".repeat(64),
        filename: "data.csv",
        sheet_names: [],
      },
      created_by: "user",
      title: "Analysis Notebook",
    }));
  });

  it("asks which table of a database to compare before storing the choice", async () => {
    vi.mocked(ensureNotebookProjection).mockClear();
    vi.mocked(previewFile).mockResolvedValue({ sheetNames: ["people", "visits"] } as FilePreview);
    render(
      <MemoryRouter initialEntries={["/p/project/graph?view=notebook"]}>
        <ComparePlansView projectRoot="/tmp/project" />
      </MemoryRouter>,
    );
    fireEvent.change(screen.getByLabelText("Dataset"), { target: { files: [new File(["bytes"], "study.sqlite")] } });
    const table = await screen.findByLabelText("Table");
    expect(ensureNotebookProjection).not.toHaveBeenCalled();
    fireEvent.change(table, { target: { value: "visits" } });
    await waitFor(() => expect(ensureNotebookProjection).toHaveBeenCalledWith("/tmp/project",
      expect.objectContaining({ dataset: expect.objectContaining({ sheet_names: ["visits"] }) })));
  });

  it("starts a fresh dataset-rooted Notebook from the header's New analysis menu", async () => {
    render(
      <MemoryRouter initialEntries={["/p/project/graph?view=notebook&notebook=nb_1"]}>
        <ComparePlansView projectRoot="/tmp/project" activeRunId="run_head" />
      </MemoryRouter>,
    );

    await waitFor(() => expectTestId("plan-comparison-view"));
    expectNoTestId("notebook-source-restart");
    clickByTestId("notebook-new-analysis-menu");
    clickByTestId("notebook-start-from-source");

    await waitFor(() =>
      expect(ensureNotebookDatasetProjection).toHaveBeenCalledWith("/tmp/project", {
        from_run_id: "run_head",
        created_by: "user",
        title: "New analysis from source data",
      }),
    );
  });

  it("deduplicates planning after a StrictMode runless upload binds the notebook URL", async () => {
    vi.mocked(proposeNotebookOptions).mockClear();
    let resolvePlanning: (value: NotebookOptionsResponse) => void = () => {};
    const planning = new Promise<NotebookOptionsResponse>((resolve) => {
      resolvePlanning = resolve;
    });
    vi.mocked(proposeNotebookOptions).mockImplementation(() => planning);

    render(
      <StrictMode>
        <MemoryRouter initialEntries={["/p/project/graph?view=notebook"]}>
          <ComparePlansView projectRoot="/tmp/project-dedupe" />
        </MemoryRouter>
      </StrictMode>,
    );

    fireEvent.change(screen.getByLabelText("Dataset"), {
      target: { files: [new File(["outcome,predictor\n1,2"], "data.csv", { type: "text/csv" })] },
    });

    await findByTestId("notebook-empty");
    expect(proposeNotebookOptions).not.toHaveBeenCalled();
    clickByTestId("notebook-submit-intent");
    await waitFor(() => expect(proposeNotebookOptions).toHaveBeenCalledTimes(1));
    const proposed = readCanonicalFixture("notebook_option_revision");
    listRunOptions(proposed);
    resolvePlanning(optionsForRun(proposed));
    await waitFor(() =>
      expectTestId("notebook-option-list"),
    );
    expect(proposeNotebookOptions).toHaveBeenCalledTimes(1);
  });

  it("reuses the sole persisted Notebook when Graph reload has no active Run", async () => {
    vi.mocked(listNotebooks).mockResolvedValue([
      notebookViewFixture({
        notebook_id: "nb_1",
        run_family_id: "family_1",
        title: "Analysis",
        created_by: "user",
        active_head_run_id: null,
      }),
    ]);
    listRunOptions();

    render(
      <MemoryRouter initialEntries={["/p/project/graph?view=notebook"]}>
        <ComparePlansView projectRoot="/tmp/project" />
      </MemoryRouter>,
    );

    await waitForEmptyNotebook();
    expect(listNotebooks).toHaveBeenCalledWith("/tmp/project");
    expectContent("notebook-surface", "Analysis");
  });

  it("lets the user choose among durable Notebooks when no active Run is available", async () => {
    const durableNotebooks = [
      notebookViewFixture({
        notebook_id: "nb_older",
        run_family_id: "family_older",
        title: "Earlier analysis",
        created_by: "user",
        active_head_run_id: "run_older",
      }),
      notebookViewFixture({
        notebook_id: "nb_current",
        run_family_id: "family_current",
        title: "Current analysis",
        created_by: "user",
        active_head_run_id: "run_current",
      }),
    ];
    vi.mocked(listNotebooks).mockResolvedValue(durableNotebooks);
    vi.mocked(getNotebook).mockImplementation(async (_projectRoot, requestedNotebookId) => {
      const notebook = durableNotebooks.find(
        (item) => item.notebook_id === requestedNotebookId,
      );
      if (!notebook) throw new Error(`missing notebook ${requestedNotebookId}`);
      return notebook;
    });

    render(
      <MemoryRouter initialEntries={["/p/project/graph?view=notebook"]}>
        <LocationProbe />
        <ComparePlansView projectRoot="/tmp/project" />
      </MemoryRouter>,
    );

    await waitFor(() => expectTestId("notebook-route-chooser"));
    expectNoTestId("notebook-error");
    clickByTestId("notebook-choice-nb_current");

    await waitFor(() =>
      expect(listNotebookOptions).toHaveBeenCalledWith("/tmp/project", "nb_current"),
    );
    expectContent("location-search", '"notebook":"nb_current"');
  });

  it("falls back to durable Notebook choices when automatic projection is rejected", async () => {
    vi.mocked(listNotebooks).mockResolvedValue([
      notebookViewFixture({
        notebook_id: "nb_a",
        run_family_id: "family_a",
        title: "Analysis A",
        created_by: "user",
        active_head_run_id: "run_a",
      }),
      notebookViewFixture({
        notebook_id: "nb_b",
        run_family_id: "family_b",
        title: "Analysis B",
        created_by: "user",
        active_head_run_id: "run_b",
      }),
    ]);
    vi.mocked(ensureNotebookProjection).mockRejectedValue(
      Object.assign(new Error("projection unavailable"), {
        code: "NOTEBOOK_REQUEST_INVALID",
      }),
    );

    render(
      <MemoryRouter initialEntries={["/p/project/graph?view=notebook"]}>
        <ComparePlansView projectRoot="/tmp/project" activeRunId="run_current" />
      </MemoryRouter>,
    );

    await waitFor(() => expectTestId("notebook-route-chooser"));
    expectNoTestId("notebook-error");
  });

  it("recovers a stale Notebook URL to the sole persisted project Notebook", async () => {
    vi.mocked(getNotebook).mockRejectedValue(
      Object.assign(new Error("Notebook no longer exists"), { code: "NOTEBOOK_NOT_FOUND" }),
    );
    vi.mocked(listNotebooks).mockResolvedValue([
      notebookViewFixture({
        notebook_id: "nb_current",
        run_family_id: "family_1",
        title: "Current analysis",
        created_by: "user",
        active_head_run_id: "run_head",
        user_focus: {},
      }),
    ]);

    render(
      <MemoryRouter initialEntries={["/p/project/graph?view=notebook&notebook=nb_stale"]}>
        <LocationProbe />
        <ComparePlansView projectRoot="/tmp/project" activeRunId="run_head" />
      </MemoryRouter>,
    );

    await waitForEmptyNotebook();
    expect(listNotebooks).toHaveBeenCalledWith("/tmp/project");
    expect(listNotebookOptions).toHaveBeenCalledWith("/tmp/project", "nb_current");
    expect(listNotebookOptions).toHaveBeenCalledTimes(1);
    expect(compileNotebookContext).not.toHaveBeenCalled();
    expectContent("location-search", '"notebook":"nb_current"');
    expectNoTestId("notebook-error");
  });

  it("reuses the sole persisted Notebook when a Workbench remount still has an active Run", async () => {
    vi.mocked(ensureNotebookProjection).mockClear();
    vi.mocked(listNotebooks).mockClear();
    vi.mocked(listNotebooks).mockResolvedValue([
      notebookViewFixture({
        notebook_id: "nb_1",
        run_family_id: "family_1",
        title: "Analysis",
        created_by: "user",
        active_head_run_id: "run_head",
      }),
    ]);
    listRunOptions();

    render(notebookForActiveRun());

    await waitForEmptyNotebook();
    expect(listNotebooks).toHaveBeenCalledWith("/tmp/project");
    expect(ensureNotebookProjection).not.toHaveBeenCalled();
    expect(screen.getByTitle(/^nb_1 · /)).toBeInTheDocument();
  });

  it("opens Draft confirmation for an already-selected materializable option without reselecting it", async () => {
    listSelectedOption();

    render(notebookForActiveRun());

    await executeSelectedOption();

    expect(await findByTestId("notebook-confirmation")).toBeInTheDocument();
    expect(recordNotebookDecision).not.toHaveBeenCalledWith(
      expect.anything(),
      expect.anything(),
      expect.objectContaining({ decision: "selected" }),
    );
  });

  it("keeps the selected option in local state after Review so a retry opens confirmation idempotently", async () => {
    const proposed = readCanonicalFixture("notebook_option_revision_v11");
    proposed.lifecycle_status = "proposed";
    const selected = { ...proposed, lifecycle_status: "selected" as const };
    listRunOptions(proposed);
    vi.mocked(recordNotebookDecision).mockResolvedValue(selected);

    render(notebookForActiveRun());

    await executeSelectedOption();
    await waitFor(() =>
      expect(getByTestId(`option-card-${proposed.option_id}`)).toHaveAttribute(
        "data-lifecycle",
        "selected",
      ),
    );

    vi.mocked(recordNotebookDecision).mockClear();
    await act(async () => { clickByTestId("option-execute"); });
    expect(await findByTestId("notebook-confirmation")).toBeInTheDocument();
    expect(recordNotebookDecision).not.toHaveBeenCalled();
  });

  it.each(["proposed", "selected", "materialized"] as const)("selects a %s experimental option before its explicit execution confirmation", async (lifecycle) => {
    const option = { ...readCanonicalFixture("notebook_option_revision_v11"),
      contract_version: "1.2" as const, lifecycle_status: lifecycle,
      risk_level: "high" as const, capability_resolution_binding_ref: "c".repeat(64),
      execution_modes: ["materialize_only", "experimental_confirm_and_execute"],
    };
    listRunOptions(option);
    vi.mocked(recordNotebookDecision).mockResolvedValue({ ...option, lifecycle_status: "selected" });
    vi.mocked(confirmAndExecuteNotebookOption).mockRejectedValue(new Error("Dispatch test endpoint"));
    render(notebookForActiveRun());
    fireEvent.click(await findByTestId("option-confirm-and-execute"));
    await findByTestId("notebook-confirmation");
    if (lifecycle === "proposed") {
      expect(recordNotebookDecision).toHaveBeenCalledWith("/tmp/project", option.notebook_id, option.option_id, { decision: "selected", actor: "user" });
    } else {
      expect(recordNotebookDecision).not.toHaveBeenCalled();
    }
    expect(confirmAndExecuteNotebookOption).not.toHaveBeenCalled();
    clickByTestId("confirmation-confirm");
    await waitFor(() => expect(confirmAndExecuteNotebookOption).toHaveBeenCalledWith("/tmp/project", option.notebook_id, option.option_id, {
      option_revision: option.option_revision, proposal_id: option.typed_proposal_id,
      proposal_revision: option.typed_proposal_revision,
    }));
    await screen.findByText("Dispatch test endpoint");
    expectTestId("notebook-confirmation");
    expect(queryByTestId("notebook-execution-summary")).not.toBeInTheDocument();
  });

  it("does not offer execution confirmation when selecting the experimental option fails", async () => {
    const option = { ...readCanonicalFixture("notebook_option_revision_v11"),
      contract_version: "1.2" as const, lifecycle_status: "proposed" as const,
      risk_level: "high" as const, capability_resolution_binding_ref: "c".repeat(64),
      execution_modes: ["materialize_only", "experimental_confirm_and_execute"],
    };
    listRunOptions(option);
    vi.mocked(recordNotebookDecision).mockRejectedValue(new Error("Selection rejected"));
    render(notebookForActiveRun());
    fireEvent.click(await findByTestId("option-confirm-and-execute"));
    await screen.findByText("Selection rejected");
    expect(confirmAndExecuteNotebookOption).not.toHaveBeenCalled();
    expect(queryByTestId("notebook-confirmation")).not.toBeInTheDocument();
    expect(queryByTestId("notebook-execution-summary")).not.toBeInTheDocument();
  });

  it("cancels Draft confirmation without silently deferring the selected option", async () => {
    listSelectedOption();

    render(notebookForActiveRun());

    await executeSelectedOption();
    fireEvent.click(await findByTestId("confirmation-cancel"));

    await waitFor(() => expectNoTestId("notebook-confirmation"));
    expect(recordNotebookDecision).not.toHaveBeenCalledWith(
      expect.anything(),
      expect.anything(),
      expect.objectContaining({ decision: "deferred" }),
    );
  });

  it("opens the prepared genesis Draft in Graph after materialization succeeds", async () => {
    const selected = listSelectedOption();
    vi.mocked(confirmNotebookOption).mockResolvedValue(
      genesisMaterializationResponse(),
    );
    const onMaterializedDraft = vi.fn();

    render(
      <MemoryRouter
        initialEntries={["/p/project/graph?view=notebook&notebook=nb_1"]}
      >
        <LocationProbe />
        <ComparePlansView
          projectRoot="/tmp/project"
          onMaterializedDraft={onMaterializedDraft}
        />
      </MemoryRouter>,
    );

    await waitFor(() =>
      expectContent("option-execute", "Review plan"),
    );
    clickByTestId("option-execute");
    fireEvent.click(await findByTestId("confirmation-confirm"));

    await waitFor(() =>
      expectContent("location-search", '"view":"graph"'),
    );
    expect(getByTestId("location-search")).toHaveTextContent(
      `"notebook":"${selected.notebook_id}"`,
    );
    expectContent("location-search", '"panel":"agent"');
    expectContent("location-search", '"tabs":"draft:draft_genesis_01:model_1"');
    expectContent("location-search", '"active":"draft:draft_genesis_01:model_1"');
    expectContent("location-search", '"focus":"draft:draft_genesis_01:model_1"');
    expect(confirmNotebookOption).toHaveBeenCalledWith(
      "/tmp/project",
      selected.notebook_id,
      selected.option_id,
      {
        option_revision: selected.option_revision,
        proposal_id: selected.typed_proposal_id,
        proposal_revision: selected.typed_proposal_revision,
      },
    );
    expect(onMaterializedDraft).toHaveBeenCalledOnce();
  });

  it("submits a normal confirmation to the server-owned confirmation endpoint", async () => {
    const selected = listSelectedOption();
    vi.mocked(confirmNotebookOption).mockResolvedValue({
      execution: {
        ...readCanonicalFixture("option_execution"),
        option_id: selected.option_id,
        option_revision: selected.option_revision,
        proposal_id: selected.typed_proposal_id,
        proposal_revision: selected.typed_proposal_revision,
      },
      outcome: {
        option_id: selected.option_id,
        option_revision: selected.option_revision,
        run_id: null,
        execution_status: "succeeded",
        artifact_validation: {
          contract_profile: "workflow",
          validation_status: "passed",
          checked_dimensions: [],
          not_evaluated_dimensions: [],
          issues: [],
        },
        artifact_validation_scope: { mode: "workflow", ambient_artifact_ids: [], ambient_artifact_count: 0 },
        active_head_advanced: false,
        lifecycle_status: "executed",
      },
      workflow_execution: {
        workflow_id: "workflow_1",
        plan_fingerprint: "plan_1",
        status: "completed",
        branch_runs: [],
        post_estimation_artifact_ids: [],
      },
      trace_id: "trace_2",
    });

    const refetch = vi.fn();
    render(
      <ForestContext.Provider
        value={{
          forest: {} as ForestViewModel,
          activeRunId: "run_head",
          setActiveRunId: vi.fn(),
          refetch,
        }}
      >
        <MemoryRouter initialEntries={["/p/project/graph?view=notebook&notebook=nb_1"]}>
          <ComparePlansView projectRoot="/tmp/project" />
        </MemoryRouter>
      </ForestContext.Provider>,
    );

    await executeSelectedOption();
    fireEvent.click(await findByTestId("confirmation-confirm"));

    await waitFor(() =>
      expect(confirmNotebookOption).toHaveBeenCalledWith(
        "/tmp/project",
        selected.notebook_id,
        selected.option_id,
        {
          option_revision: selected.option_revision,
          proposal_id: selected.typed_proposal_id,
          proposal_revision: selected.typed_proposal_revision,
        },
      ),
    );
    await waitFor(() => expect(listNotebookOptions).toHaveBeenCalledTimes(2));
    expect(refetch).toHaveBeenCalledOnce();
    expect(proposeNotebookOptions).not.toHaveBeenCalled();
  });

  it("keeps the selected option and confirmation visible when Draft preparation fails", async () => {
    const selected = listSelectedOption();
    vi.mocked(confirmNotebookOption).mockRejectedValue(
      Object.assign(new Error("Draft validation rejected the proposal"), {
        code: "OPTION_MATERIALIZATION_FAILED",
      }),
    );

    const replan = vi.fn();
    render(
      <MemoryRouter initialEntries={["/p/project/graph?view=notebook&notebook=nb_1"]}>
        <ComparePlansView projectRoot="/tmp/project" onReplan={replan} />
      </MemoryRouter>,
    );

    await waitFor(() =>
      expectContent("option-execute", "Review plan"),
    );
    clickByTestId("option-execute");
    fireEvent.click(await findByTestId("confirmation-confirm"));

    await waitFor(() =>
      expectContent("notebook-action-error", "OPTION_MATERIALIZATION_FAILED"),
    );
    expectContent("notebook-action-error", "Draft validation rejected the proposal");
    expect(getByTestId("notebook-surface")).toHaveAttribute(
      "data-state",
      "confirmation",
    );
    expectTestId(`option-card-${selected.option_id}`);
    expectTestId("notebook-confirmation");
    clickByTestId("notebook-replan-after-action-error");
    expect(replan).toHaveBeenCalledOnce();
  });

  it("replans persisted options only after an explicit user action", async () => {
    const proposed = readCanonicalFixture("notebook_option_revision_v11");
    vi.mocked(proposeNotebookOptions).mockClear();
    listRunOptions(proposed);

    render(notebookForActiveRun());

    await waitFor(() => expectTestId("notebook-option-list"));
    expect(proposeNotebookOptions).toHaveBeenCalledTimes(0);

    clickByTestId("notebook-submit-intent");

    await waitFor(() => expect(proposeNotebookOptions).toHaveBeenCalledTimes(1));
  });

  it("cancels replanning, preserves current options, and ignores a late response", async () => {
    const current = readCanonicalFixture("notebook_option_revision_v11");
    const late = {
      ...readCanonicalFixture("notebook_option_revision_v11"),
      option_id: "option_late",
    };
    listRunOptions(current);
    let resolvePlanning: (value: NotebookOptionsResponse) => void = () => {};
    vi.mocked(proposeNotebookOptions).mockImplementation(
      () =>
        new Promise((resolve) => {
          resolvePlanning = resolve;
        }),
    );

    render(savedNotebook());

    await waitFor(() =>
      expectTestId(`option-card-${current.option_id}`),
    );
    clickByTestId("notebook-submit-intent");

    await waitFor(() =>
      expectTestId("notebook-planning-progress"),
    );
    expectTestId(`option-card-${current.option_id}`);
    clickByTestId("notebook-cancel-planning");

    await waitFor(() => expect(cancelNotebookPlanning).toHaveBeenCalledOnce());
    const attemptId = vi.mocked(cancelNotebookPlanning).mock.calls[0][2];
    expect(attemptId).toMatch(/^attempt_/);
    expectNoTestId("notebook-planning-progress");
    expectTestId(`option-card-${current.option_id}`);
    expect(loadAiActivity("/tmp/project")).toEqual([
      expect.objectContaining({
        kind: "notebook_plan",
        notebook_id: "nb_1",
        status: "cancelled",
        error: "NOTEBOOK_PLANNING_CANCELLED",
      }),
    ]);

    resolvePlanning(optionsForRun(late));
    await Promise.resolve();
    expectNoTestId("option-card-option_late");
    expectTestId(`option-card-${current.option_id}`);
  });

  it("reports when backend cancellation cannot be confirmed", async () => {
    const current = readCanonicalFixture("notebook_option_revision_v11");
    listRunOptions(current);
    vi.mocked(proposeNotebookOptions).mockImplementation(
      () => new Promise(() => {}),
    );
    vi.mocked(cancelNotebookPlanning).mockRejectedValue(
      Object.assign(new Error("cancel endpoint unavailable"), {
        code: "NETWORK_ERROR",
      }),
    );

    render(savedNotebook());

    await waitFor(() =>
      expectTestId(`option-card-${current.option_id}`),
    );
    clickByTestId("notebook-submit-intent");
    await waitFor(() =>
      expectTestId("notebook-planning-progress"),
    );
    clickByTestId("notebook-cancel-planning");

    await waitFor(() =>
      expectContent("notebook-planning-error", "NOTEBOOK_PLANNING_CANCEL_FAILED"),
    );
    expectContent("notebook-planning-error", "backend cancellation was not confirmed");
    expectTestId(`option-card-${current.option_id}`);
  });

  it("keeps current options usable when a replan times out", async () => {
    const current = readCanonicalFixture("notebook_option_revision_v11");
    listRunOptions(current);
    vi.mocked(proposeNotebookOptions).mockRejectedValue(
      Object.assign(new Error("Notebook planning provider exceeded 120s"), {
        code: "NOTEBOOK_PLANNING_TIMEOUT",
      }),
    );

    render(savedNotebook());

    await waitFor(() =>
      expectTestId(`option-card-${current.option_id}`),
    );
    clickByTestId("notebook-submit-intent");

    await waitFor(() =>
      expectContent("notebook-planning-error", "NOTEBOOK_PLANNING_TIMEOUT"),
    );
    expect(loadAiActivity("/tmp/project")).toEqual([
      expect.objectContaining({
        kind: "notebook_plan",
        notebook_id: "nb_1",
        interaction_mode: "plan",
        status: "error",
        error: "NOTEBOOK_PLANNING_TIMEOUT",
      }),
    ]);
    expectTestId(`option-card-${current.option_id}`);
    expectContent("notebook-retry-planning", "Retry");
  });

  it("exits an initial provider failure without deleting the Notebook or retrying", async () => {
    const focused = notebookViewFixture({
      notebook_id: "nb_1",
      run_family_id: "family_1",
      title: "Analysis",
      created_by: "user",
      active_head_run_id: null,
      user_focus: { goal: "Estimate the intervention effect." },
    });
    const idle = { ...focused, user_focus: {} };
    vi.mocked(getNotebook)
      .mockResolvedValue(focused);
    vi.mocked(updateNotebookFocus).mockResolvedValue(idle);
    vi.mocked(proposeNotebookOptions).mockRejectedValue(
      Object.assign(new Error("LLMUpstreamError"), {
        code: "NOTEBOOK_PLANNING_UNAVAILABLE",
      }),
    );

    render(savedNotebook());

    await findByTestId("notebook-empty");
    clickByTestId("notebook-submit-intent");
    await waitFor(() =>
      expectContent("notebook-planning-error", "NOTEBOOK_PLANNING_UNAVAILABLE"),
    );
    expect(
      getByTestId("notebook-planning-recovery-actions"),
    ).toBeVisible();
    expect(getButton("Retry planning")).toBeVisible();
    expect(getButton("Exit planning")).toBeVisible();
    vi.mocked(getNotebook).mockResolvedValue(idle);
    clickButton("Exit planning");

    await waitFor(() =>
      expect(updateNotebookFocus).toHaveBeenCalledWith("/tmp/project", "nb_1", {
        goal: null,
      }),
    );
    await waitFor(() =>
      expect(getByTestId("notebook-surface")).toHaveAttribute("data-state", "empty"),
    );
    expect(proposeNotebookOptions).toHaveBeenCalledTimes(1);
    expect(screen.getByTitle("nb_1 · family_1")).toBeInTheDocument();
  });

  it("preserves a locally rejected option when a later replan fails", async () => {
    const proposed = readCanonicalFixture("notebook_option_revision_v11");
    proposed.lifecycle_status = "proposed";
    const rejected = { ...proposed, lifecycle_status: "rejected" as const };
    listRunOptions(proposed);
    vi.mocked(recordNotebookDecision).mockResolvedValue(rejected);
    vi.mocked(proposeNotebookOptions).mockRejectedValue(
      Object.assign(new Error("Notebook planning provider rejected the payload"), {
        code: "NOTEBOOK_PLANNING_CONTRACT_INVALID",
      }),
    );

    render(savedNotebook());

    await waitFor(() => expect(getByTestId("option-reject")).toBeEnabled());
    clickByTestId("option-reject");
    await waitFor(() =>
      expect(getByTestId(`option-card-${proposed.option_id}`)).toHaveAttribute(
        "data-lifecycle",
        "rejected",
      ),
    );

    clickByTestId("notebook-submit-intent");
    await waitFor(() =>
      expectContent("notebook-planning-error", "NOTEBOOK_PLANNING_CONTRACT_INVALID"),
    );
    expect(getByTestId(`option-card-${proposed.option_id}`)).toHaveAttribute(
      "data-lifecycle",
      "rejected",
    );
  });

  it.each([true, false])("revalidates a stale option without the Agent on a direct link or automatic selection (linked %s)", async (linked) => {
    const stale = readCanonicalFixture("notebook_option_revision_v11");
    stale.freshness_status = "stale";
    vi.mocked(listNotebookOptions).mockResolvedValue(notebookOptionsFixture({
      context,
      options: [stale],
      stale_dependencies: { [stale.option_id]: ["dataset_profile"] },
      trace_id: "trace_1",
    }));
    vi.mocked(proposeNotebookOptions).mockClear();
    vi.mocked(revalidateStoredNotebookOption).mockReset();
    vi.mocked(revalidateStoredNotebookOption).mockImplementation(async () => {
      listRunOptions({ ...stale, freshness_status: "fresh", option_revision: stale.option_revision + 1 });
      return { context, option: { ...stale, freshness_status: "fresh" }, trace_id: "trace_1" } as never;
    });

    render(linked ? savedNotebook() : <MemoryRouter><AgentAvailability.Provider value={false}>
      <ComparePlansView projectRoot="/tmp/project" activeRunId="run_head" />
    </AgentAvailability.Provider></MemoryRouter>);

    await waitFor(() => expect(getByTestId("option-revalidate")).toBeEnabled());
    expectContent("option-changed-dependencies", "Changed: data");
    clickByTestId("option-revalidate");

    await waitFor(() =>
      expect(revalidateStoredNotebookOption).toHaveBeenCalledWith("/tmp/project", "nb_1", stale.option_id, {
        option_revision: stale.option_revision,
        actor: "user",
      }),
    );
    await waitFor(() =>
      expect(getByTestId(`option-card-${stale.option_id}`)).toHaveAttribute("data-freshness", "fresh"),
    );
    expect(proposeNotebookOptions).not.toHaveBeenCalled();
  });

  it("shows as current the batch the server names", async () => {
    const base = readCanonicalFixture("notebook_option_revision_v11");
    const named = { ...base, option_id: "opt_named", batch_id: "batch_named", created_at: "2026-07-22T10:00:00+00:00" };
    const later = { ...base, option_id: "opt_later", batch_id: "batch_later", created_at: "2026-07-22T12:00:00+00:00" };
    vi.mocked(listNotebookOptions).mockResolvedValue(notebookOptionsFixture({
      context,
      options: [named, later],
      current_batch_id: "batch_named",
      trace_id: "trace_1",
    }));
    vi.mocked(proposeNotebookOptions).mockClear();

    render(savedNotebook());

    await waitFor(() =>
      expectContent("notebook-option-batch-batch_named", "Current plans"),
    );
    expectContent("notebook-option-batch-batch_later", "Earlier plans");
  });

  it("shows a refused revalidation and keeps the option stale", async () => {
    const stale = readCanonicalFixture("notebook_option_revision_v11");
    stale.freshness_status = "stale";
    listRunOptions(stale);
    vi.mocked(revalidateStoredNotebookOption).mockReset();
    vi.mocked(revalidateStoredNotebookOption).mockRejectedValue(
      Object.assign(new Error("the proposal no longer validates"), { code: "OPTION_VALIDATION_FAILED" }),
    );

    render(savedNotebook());

    await waitFor(() => expect(getByTestId("option-revalidate")).toBeEnabled());
    clickByTestId("option-revalidate");

    expect(await findByTestId("notebook-action-error")).toHaveTextContent("the proposal no longer validates");
    expect(getByTestId(`option-card-${stale.option_id}`)).toHaveAttribute("data-freshness", "stale");
  });

  it("hydrates the persisted Draft handoff after the route reloads", async () => {
    const materialized = readCanonicalFixture("notebook_option_revision_v11");
    materialized.lifecycle_status = "materialized";
    const materialization = draftReceiptFixture({
      option_id: materialized.option_id,
      option_revision: materialized.option_revision,
      proposal_id: materialized.typed_proposal_id,
      proposal_revision: materialized.typed_proposal_revision,
      freshness_dependency_fingerprint: materialized.freshness_dependency_fingerprint,
      generation_context_id: materialized.generation_context_hash,
    });
    vi.mocked(listNotebookOptions).mockResolvedValue(notebookOptionsFixture({
      context,
      options: [materialized],
      materializations: { [materialized.option_id as string]: materialization },
      trace_id: "trace_1",
    }));

    render(savedNotebook());

    await waitFor(() => expectTestId("notebook-draft-handoff"));
    expectContent("notebook-draft-handoff", "draft_genesis_01");
    expectContent("notebook-draft-handoff", "Draft prepared");
  });

  it("hydrates the newest materialized sibling rather than the first option by id", async () => {
    const older = readCanonicalFixture("notebook_option_revision_v11");
    const newer = {
      ...older,
      option_id: "opt_newer",
      created_at: "2026-07-24T02:00:00+00:00",
      lifecycle_status: "materialized",
    };
    older.option_id = "opt_older";
    older.created_at = "2026-07-23T02:00:00+00:00";
    older.lifecycle_status = "materialized";
    const materialization = (optionId: string, draftId: string) => draftReceiptFixture({
      materialization_id: `mat_${draftId}`,
      option_id: optionId,
      option_revision: 1,
      freshness_dependency_fingerprint: "fresh1:x",
      draft_id: draftId,
    });
    vi.mocked(listNotebookOptions).mockResolvedValue(notebookOptionsFixture({
      context,
      options: [older, newer],
      materializations: {
        opt_older: materialization("opt_older", "draft_old"),
        opt_newer: materialization("opt_newer", "draft_new"),
      },
      trace_id: "trace_1",
    }));

    render(savedNotebook());

    await waitFor(() => expectTestId("notebook-draft-handoff"));
    expectContent("notebook-draft-handoff", "draft_new");
    expect(getByTestId("notebook-draft-handoff")).not.toHaveTextContent("draft_old");
  });

  it("hydrates a generic execution result after a reload without requiring an ETS result parser", async () => {
    const executed = readCanonicalFixture("notebook_option_revision_v11");
    executed.lifecycle_status = "executed";
    vi.mocked(listNotebookOptions).mockResolvedValue(notebookOptionsFixture({
      context,
      options: [executed],
      execution_results: {
        [executed.option_id as string]: {
          option_id: executed.option_id,
          option_revision: executed.option_revision,
          run_id: "run_arma_001",
          execution_status: "succeeded",
          committed: true,
          artifact_validation: {
            contract_profile: "artifact-identity-type-count/v1",
            validation_status: "passed",
            checked_dimensions: ["artifact_id", "artifact_type", "count", "step"],
            not_evaluated_dimensions: ["payload_schema"],
            issues: [],
          },
        },
      },
      trace_id: "trace_1",
    }));

    render(savedNotebook());

    await waitFor(() => expectTestId("notebook-execution-summary"));
    expectContent("notebook-execution-summary", "run_arma_001");
    expectContent("notebook-execution-summary", "output contract passed");
  });

  it("turns selected narrative text into an editable next-question composer", async () => {
    render(notebookForActiveRun());

    await waitForEmptyNotebook();
    vi.spyOn(window, "getSelection").mockReturnValue({
      toString: () => "a selected claim",
    } as unknown as Selection);
    fireEvent.mouseUp(getByTestId("narrative-nb_1:title"));

    expectContent("notebook-selection-actions", "a selected claim");
    clickByTestId("selection-action-more-details");
    expectTestId("notebook-selection-composer");
    expectFieldValue("Selected text question", 'Explain the selected passage and cite the source:\n\n"a selected claim"\nSource: narrative:nb_1:title\n\n');
    vi.restoreAllMocks();
  });

  it("saves a selected passage explicitly and loads the saved note after reopening", async () => {
    const selection = { text: "a selected claim", source_ref: "narrative:nb_1:title", source_label: "user entry nb_1:title" };
    const saved = { ...selection, note_id: "note_1", notebook_id: "nb_1", created_at: "2026-11-13T12:00:00Z" };
    vi.mocked(saveNotebookNote).mockResolvedValue(saved);
    const ui = <MemoryRouter initialEntries={["/p/project/graph?view=notebook&notebook=nb_1"]}>
      <ComparePlansView projectRoot="/tmp/project" activeRunId="run_head" />
    </MemoryRouter>;
    const first = render(ui);
    await waitForEmptyNotebook();
    vi.spyOn(window, "getSelection").mockReturnValue({ toString: () => selection.text } as unknown as Selection);
    fireEvent.mouseUp(getByTestId("narrative-nb_1:title"));
    clickByTestId("selection-action-more");
    clickByTestId("selection-action-note");
    expect(saveNotebookNote).not.toHaveBeenCalled();
    expect(queryByTestId("notebook-selection-composer")).not.toBeInTheDocument();
    fireEvent.click(await findButton("Save note"));
    await waitFor(() => expect(saveNotebookNote).toHaveBeenCalledWith("/tmp/project", "nb_1", selection));
    await screen.findByText("Note saved in this Notebook.");
    expect(screen.getByTitle(selection.source_ref)).toBeInTheDocument();
    first.unmount();
    vi.mocked(listNotebookNotes).mockResolvedValue([saved]);
    render(ui);
    await waitFor(() => expect(getByTestId("notebook-notes")).toHaveTextContent(selection.text));
    expect(screen.getByTitle(selection.source_ref)).toBeInTheDocument();
    expect(saveNotebookNote).toHaveBeenCalledTimes(1);
    vi.restoreAllMocks();
  });

  it("keeps an unsaved selected note and shows a write failure without claiming success", async () => {
    vi.mocked(saveNotebookNote).mockRejectedValue(new Error("Note storage unavailable"));
    render(notebookForActiveRun());
    await waitForEmptyNotebook();
    vi.spyOn(window, "getSelection").mockReturnValue({ toString: () => "keep this selection" } as unknown as Selection);
    fireEvent.mouseUp(getByTestId("narrative-nb_1:title"));
    clickByTestId("selection-action-more");
    clickByTestId("selection-action-note");
    fireEvent.click(await findButton("Save note"));
    await screen.findByText("Note storage unavailable");
    expectContent("notebook-note-draft", "keep this selection");
    expectNoText("Note saved in this Notebook.");
    vi.restoreAllMocks();
  });

  it("opens the Agent side chat for the Codex-style side-chat action", async () => {
    const setPrompt = vi.fn();
    const agent = { setPrompt } as unknown as AgentSurfaceContextValue;
    render(
      <MemoryRouter initialEntries={["/p/project/graph?view=notebook"]}>
        <WorkbenchStateProvider runId="run_1">
          <AgentSurfaceContext.Provider value={agent}>
            <PanelProbe />
        <ComparePlansView projectRoot="/tmp/project" activeRunId="run_head" />
          </AgentSurfaceContext.Provider>
        </WorkbenchStateProvider>
      </MemoryRouter>,
    );

    await waitForEmptyNotebook();
    vi.spyOn(window, "getSelection").mockReturnValue({
      toString: () => "a selected claim",
    } as unknown as Selection);
    fireEvent.mouseUp(getByTestId("narrative-nb_1:title"));
    clickByTestId("selection-action-side-chat");

    expectContent("selected-bottom-panel", "agent");
    expect(setPrompt).toHaveBeenLastCalledWith(
      'Answer this targeted follow-up about the selected passage:\n\n"a selected claim"\nSource: narrative:nb_1:title\n\n',
    );
    vi.restoreAllMocks();
  });
});
