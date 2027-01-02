import { useAgentEnabled } from "../featureFlags";
import { useEffect, useState } from "react";
import { formatRelativeTime } from "../../lineage/runRail/runFormat";
import { ApiError, fetchRuns, type RunSummary } from "../../api";
import { fetchLlmConfig } from "../../llm/llmApi";
import type { LlmConfigInfo } from "../../llm/llmTypes";
import { listRecents, removeRecent, touchRecent } from "../../launcher/recents";
import type { RecentProject } from "../../launcher/recents";
import { CreateProjectModal } from "../../launcher/CreateProjectModal";
import type { OpenSettings } from "../../settings/settingsSection";
import { useForest } from "../ForestContext";
import { ProjectOverview } from "./ProjectOverview";
import "./home.css";

export interface WorkbenchHomeViewProps {
  projectRoot?: string;
  onOpenSettings?: OpenSettings;
  onCreateProject?: () => void;
  onOpenProject?: (root: string) => void;
}

type LlmState =
  | { status: "loading"; config: null; error: null }
  | { status: "ready"; config: LlmConfigInfo; error: null }
  | { status: "error"; config: null; error: string };

function projectName(root: string): string {
  return root.split("/").filter(Boolean).pop() ?? root;
}

/** The folder a project sits in: its last two levels, enough to tell projects apart. */
function projectFolder(root: string): string {
  const parents = root.split("/").filter(Boolean).slice(0, -1);
  return parents.length > 2 ? `…/${parents.slice(-2).join("/")}` : `/${parents.join("/")}`;
}

function lastOpened(iso: string): string {
  return Date.now() - Date.parse(iso) < 60_000 ? "just now" : formatRelativeTime(iso);
}

function formatContextWindow(tokens: number | null): string | null {
  if (tokens === null) return null;
  if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(1)}M tokens`;
  return `${Math.round(tokens / 1_000)}K tokens`;
}

function connectionText(config: LlmConfigInfo): string {
  if (!config.configured) return "Not configured";
  return [config.provider_name, config.model, formatContextWindow(config.context_window_tokens), config.key_present ? null : "API key missing"]
    .filter(Boolean)
    .join(" · ");
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Unable to load LLM status";
}

/** What a project's run list says about it: "14 analyses · last run 2h ago". */
function activityText(runs: readonly RunSummary[] | undefined): string | null {
  if (!runs) return null;
  if (runs.length === 0) return "No analyses yet";
  const newest = runs.map((run) => run.started_at ?? "").sort().pop();
  return `${runs.length} ${runs.length === 1 ? "analysis" : "analyses"}${newest ? ` · last run ${formatRelativeTime(newest)}` : ""}`;
}

function RecentProjectCard({ recent, activity, probing, onOpen }: { recent: RecentProject; activity: string | null; probing: boolean; onOpen: (root: string) => void }) {
  return (
    <li>
      <button
        type="button"
        className="home-project"
        data-testid={`workbench-home-recent-${recent.root}`}
        title={recent.root}
        onClick={() => onOpen(recent.root)}
        disabled={probing}
      >
        <strong>{projectName(recent.root)}</strong>
        <span className="home-project__folder">{projectFolder(recent.root)}</span>
        <span className="home-project__folder">{activity}</span>
        <span className="home-project__time">{probing ? "Opening…" : `Opened ${lastOpened(recent.lastOpened)}`}</span>
      </button>
    </li>
  );
}

export function WorkbenchHomeView({
  projectRoot = "",
  onOpenSettings,
  onCreateProject,
  onOpenProject,
}: WorkbenchHomeViewProps) {
  const [recents, setRecents] = useState<RecentProject[]>(() => listRecents());
  const [probingRoot, setProbingRoot] = useState<string | null>(null);
  const [projectError, setProjectError] = useState<string | null>(null);
  const [createModalOpen, setCreateModalOpen] = useState(false);
  const [llm, setLlm] = useState<LlmState>({
    status: "loading",
    config: null,
    error: null,
  });

  const forest = useForest();
  const [activity, setActivity] = useState<ReadonlyMap<string, readonly RunSummary[]>>(new Map());
  const agentEnabled = useAgentEnabled();
  useEffect(() => {
    if (!agentEnabled) return;
    let cancelled = false;
    void fetchLlmConfig()
      .then((config) => {
        if (!cancelled) setLlm({ status: "ready", config, error: null });
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          setLlm({ status: "error", config: null, error: errorMessage(error) });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [agentEnabled]);

  useEffect(() => {
    let cancelled = false;

    async function reconcileRecentProjects() {
      const saved = listRecents();
      const read = new Map<string, readonly RunSummary[]>();
      await Promise.all(
        saved.map(async (recent) => {
          try {
            const { runs } = await fetchRuns(recent.root);
            if (Array.isArray(runs)) read.set(recent.root, runs);
          } catch (error: unknown) {
            if (error instanceof ApiError && error.code === "PROJECT_NOT_FOUND") {
              removeRecent(recent.root);
            }
          }
        }),
      );

      if (projectRoot) {
        try {
          await fetchRuns(projectRoot);
          touchRecent(projectRoot);
        } catch {
        }
      }

      if (cancelled) return;
      setRecents(listRecents());
      setActivity(read);
    }

    void reconcileRecentProjects();
    return () => {
      cancelled = true;
    };
  }, [projectRoot]);

  async function openProject(root: string) {
    if (probingRoot) return;
    setProbingRoot(root);
    setProjectError(null);
    try {
      await fetchRuns(root);
    } catch (error: unknown) {
      if (error instanceof ApiError && error.code === "PROJECT_NOT_FOUND") {
        removeProject(root);
        setProjectError(null);
      } else {
        setProjectError(error instanceof Error ? error.message : "Unable to open project");
      }
      return;
    } finally {
      setProbingRoot(null);
    }
    touchRecent(root);
    setRecents(listRecents());
    onOpenProject?.(root);
  }

  function removeProject(root: string) {
    removeRecent(root);
    setRecents(listRecents());
  }

  function createProject() {
    if (onCreateProject) onCreateProject();
    else setCreateModalOpen(true);
  }

  const currentProject = projectRoot
    ? recents.find((recent) => recent.root === projectRoot)
    : undefined;

  const others = recents.filter((recent) => recent.root !== projectRoot);

  const otherSections = (
    <>
      {(others.length > 0 || !currentProject) && (
        <section aria-labelledby="recent-projects-title" className="home__section">
          <h2 id="recent-projects-title">{currentProject ? "Other projects" : "Recent projects"}</h2>
          {others.length === 0 ? (
            <p data-testid="workbench-home-empty-recent" className="home__note">No recent projects</p>
          ) : (
            <ul data-testid="workbench-home-recents" className="home-projects">
              {others.map((recent) => (
                <RecentProjectCard key={recent.root} recent={recent} activity={activityText(activity.get(recent.root))} onOpen={openProject} probing={probingRoot === recent.root} />
              ))}
            </ul>
          )}
        </section>
      )}
      {projectError && <p role="alert" className="home__error">{projectError}</p>}

      {agentEnabled && (
        <section data-testid="workbench-home-llm-card" aria-labelledby="llm-status-title" className="home-model">
          <h2 id="llm-status-title">Agent model</h2>
          {llm.status === "loading" && <span data-testid="workbench-home-llm-loading" aria-live="polite">Checking…</span>}
          {llm.status === "error" && <span data-testid="workbench-home-llm-error" role="alert" className="home__error">{llm.error}</span>}
          {llm.status === "ready" && (
            <span data-testid="workbench-home-llm-ready" data-ready={llm.config.configured && llm.config.key_present}>
              {connectionText(llm.config)}
            </span>
          )}
          {onOpenSettings && (
            <button type="button" className="ws-button" onClick={() => onOpenSettings("providers")}>Configure</button>
          )}
        </section>
      )}
    </>
  );

  return (
    <section data-testid="workbench-home" className="home" aria-labelledby="workbench-home-title">
      <div className="home__column">
        <header className="home__head" data-testid={currentProject ? "workbench-home-current-project" : undefined} title={projectRoot || undefined}>
          <div>
            <h1 id="workbench-home-title">{currentProject ? projectName(projectRoot) : "Project home"}</h1>
            {currentProject && <span className="home-project__folder">{projectFolder(projectRoot)}</span>}
          </div>
          <button type="button" className="ws-button" data-testid="workbench-home-new-project" onClick={createProject}>
            New project
          </button>
          {currentProject && (
            <button type="button" data-testid="workbench-home-continue" className="ws-button ws-button--primary" onClick={() => openProject(projectRoot)}>
              Open analysis
            </button>
          )}
        </header>

        {projectRoot && forest?.forest
          ? <ProjectOverview projectRoot={projectRoot} forest={forest.forest}>{otherSections}</ProjectOverview>
          : otherSections}

        <CreateProjectModal
          open={createModalOpen}
          onClose={() => setCreateModalOpen(false)}
          onCreated={(root) => {
            setCreateModalOpen(false);
            openProject(root);
          }}
        />
      </div>
    </section>
  );
}
