import { lazy, useState } from "react";
import { WorkspaceLauncherBar } from "../workspace/WorkspaceLauncherBar";
import { PlusIcon } from "../workspace/icons";
import { Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { rootToSlug } from "../workbench/projectSlug";
import { LlmProviderManager, OptionalAgent } from "../workbench/lazyViews";
import { useAgentEnabled } from "../workbench/featureFlags";
import { SettingsFrame } from "../settings/SettingsFrame";
import { CreateProjectModal } from "./CreateProjectModal";
import { listRecents, touchRecent } from "./recents";
import { RecentProjectsPanel } from "./RecentProjectsPanel";
import { StartChoice } from "./StartChoice";
import { greetingFor, useStartState } from "./startScreen";
import "./launcher.css";

const LauncherAgent = lazy(() => import("./LauncherAgent").then(m => ({ default: m.LauncherAgent })));

function parentOf(root: string): string {
  const trimmed = root.replace(/\/+$/, "");
  const cut = trimmed.lastIndexOf("/");
  return cut > 0 ? trimmed.slice(0, cut) : "";
}

export function LauncherRoute() {
  const [searchParams] = useSearchParams();
  const [settings, setSettings] = useState<"index" | "providers" | null>(null);

  // v1.6.12 (V10): `/` jumps straight into the last project and `?home=1`
  // aliases the in-workbench Home view. Fresh users (no recents) still land
  // on the launcher so they can create their first project.
  // `?launcher=1` stays here: the way out of a project that no longer opens
  // (moved or deleted), which would otherwise be re-entered at once.
  const lastProject = listRecents()[0];
  if (lastProject && searchParams.get("launcher") !== "1") {
    const view = searchParams.get("home") === "1" ? "?view=home" : "";
    return <Navigate replace to={`/p/${rootToSlug(lastProject.root)}/graph${view}`} />;
  }

  if (settings) {
    const close = () => setSettings(null);
    return (
      <SettingsFrame bar={<WorkspaceLauncherBar settingsOpen onOpenSettings={close} />}>
        <LlmProviderManager openAt={settings === "providers" ? settings : undefined} onBack={close} />
      </SettingsFrame>
    );
  }
  return <StartScreen onOpenSettings={() => setSettings("index")} onConnect={() => setSettings("providers")} />;
}

function StartScreen({ onOpenSettings, onConnect }: { onOpenSettings: () => void; onConnect: () => void }) {
  const navigate = useNavigate();
  const agentEnabled = useAgentEnabled();
  const [modalOpen, setModalOpen] = useState(false);
  const [scene] = useState(() => {
    const recents = listRecents();
    return { now: new Date(), roll: Math.random(), returning: recents.length > 0, lastRoot: recents[0]?.root };
  });
  const { phase, config, configError, workOffline } = useStartState(agentEnabled, scene.returning);
  const settled = scene.returning || phase === "offline" || phase === "connected";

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
        <WorkspaceLauncherBar onOpenSettings={onOpenSettings} />
      </header>
      <main className="launcher">
        <div className="launcher__column" data-phase={phase}>
          <div className="launcher__hello">
            <h1 className="launcher__greeting">{greetingFor(phase, scene)}</h1>
            {phase === "choose" ? <StartChoice onOffline={workOffline} onConnect={onConnect} /> : null}
            {agentEnabled && (phase === "offline" || phase === "connected") ? (
              <OptionalAgent>
                <LauncherAgent
                  config={config}
                  configError={configError}
                  onConnect={onConnect}
                  onProjectCreated={(projectRoot) => goToProject(projectRoot, { openGenesis: true })}
                />
              </OptionalAgent>
            ) : null}
          </div>
          {settled ? (
            <section className="launcher__projects" aria-labelledby="launcher-heading">
              <div className="launcher__projects-head">
                <h2 id="launcher-heading" className="launcher__heading">Projects</h2>
                <button
                  type="button"
                  className="launcher__new"
                  data-variant={phase === "offline" && !scene.returning ? "primary" : undefined}
                  onClick={() => setModalOpen(true)}
                >
                  <PlusIcon />
                  <span>New project</span>
                </button>
              </div>
              <RecentProjectsPanel onOpenProject={goToProject} />
            </section>
          ) : null}
        </div>
      </main>
      <CreateProjectModal
        open={modalOpen}
        defaultParent={scene.lastRoot ? parentOf(scene.lastRoot) : ""}
        onClose={() => setModalOpen(false)}
        onCreated={(projectRoot) => {
          setModalOpen(false);
          goToProject(projectRoot, { openGenesis: true });
        }}
      />
    </div>
  );
}
