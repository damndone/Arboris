import { lazy, useState } from "react";
import { WorkspaceLauncherBar } from "../workspace/WorkspaceLauncherBar";
import { PlusIcon } from "../workspace/icons";
import { Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { rootToSlug } from "../workbench/projectSlug";
import { LlmProviderManager, OptionalAgent } from "../workbench/lazyViews";
import { useAgentEnabled } from "../workbench/featureFlags";
import { CreateProjectModal } from "./CreateProjectModal";
import { listRecents, touchRecent } from "./recents";
import { RecentProjectsPanel } from "./RecentProjectsPanel";
import "./launcher.css";

const LauncherAgent = lazy(() => import("./LauncherAgent").then(m => ({ default: m.LauncherAgent })));

function parentOf(root: string): string {
  const trimmed = root.replace(/\/+$/, "");
  const cut = trimmed.lastIndexOf("/");
  return cut > 0 ? trimmed.slice(0, cut) : "";
}

export function LauncherRoute() {
  const navigate = useNavigate();
  const agentEnabled = useAgentEnabled();
  const [searchParams] = useSearchParams();
  const [modalOpen, setModalOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const recents = listRecents();

  // v1.6.12 (V10): `/` jumps straight into the last project and `?home=1`
  // aliases the in-workbench Home view. Fresh users (no recents) still land
  // on the launcher so they can create their first project.
  // `?launcher=1` stays here: the way out of a project that no longer opens
  // (moved or deleted), which would otherwise be re-entered at once.
  const lastProject = recents[0];
  if (lastProject && searchParams.get("launcher") !== "1") {
    const view = searchParams.get("home") === "1" ? "?view=home" : "";
    return <Navigate replace to={`/p/${rootToSlug(lastProject.root)}/graph${view}`} />;
  }

  if (settingsOpen) {
    return <LlmProviderManager onBack={() => setSettingsOpen(false)} />;
  }

  function goToProject(root: string, opts: { openGenesis?: boolean } = {}) {
    touchRecent(root);
    const suffix = opts.openGenesis ? "?open_genesis=1" : "";
    navigate(`/p/${rootToSlug(root)}/graph${suffix}`, {
      state: opts.openGenesis ? { openGenesis: true } : undefined,
    });
  }

  return (
    <div className="ws-page" data-testid="workspace-launcher">
      <header className="ws-topbar" role="banner">
        <WorkspaceLauncherBar onOpenSettings={() => setSettingsOpen(true)} />
      </header>
      <main className="launcher">
        <div className="launcher__column">
          {agentEnabled && <OptionalAgent><LauncherAgent
            onOpenSettings={() => setSettingsOpen(true)}
            onProjectCreated={(projectRoot) => goToProject(projectRoot, { openGenesis: true })}
          /></OptionalAgent>}
          <section className="launcher__projects" aria-labelledby="launcher-heading">
            <div className="launcher__projects-head">
              <h1 id="launcher-heading" className="launcher__heading">Projects</h1>
              <button type="button" className="launcher__new" onClick={() => setModalOpen(true)}>
                <PlusIcon />
                <span>New project</span>
              </button>
            </div>
            <RecentProjectsPanel onOpenProject={goToProject} />
          </section>
        </div>
      </main>
      <CreateProjectModal
        open={modalOpen}
        defaultParent={lastProject ? parentOf(lastProject.root) : ""}
        onClose={() => setModalOpen(false)}
        onCreated={(projectRoot) => {
          setModalOpen(false);
          goToProject(projectRoot, { openGenesis: true });
        }}
      />
    </div>
  );
}
