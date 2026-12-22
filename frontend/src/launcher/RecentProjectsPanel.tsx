import { useState } from "react";
import { formatRelativeTime } from "../lineage/runRail/runFormat";
import { ApiError, fetchRuns } from "../api";
import { CloseIcon, FolderIcon } from "../workspace/icons";
import { listRecents, removeRecent, touchRecent } from "./recents";
import type { RecentProject } from "./recents";
import "./launcher.css";

export interface RecentProjectsPanelProps {
  onOpenProject: (root: string) => void;
}

function projectName(root: string): string {
  return root.split("/").filter(Boolean).pop() ?? root;
}

export function RecentProjectsPanel({ onOpenProject }: RecentProjectsPanelProps) {
  const [recents, setRecents] = useState<RecentProject[]>(() => listRecents());
  const [staleRoots, setStaleRoots] = useState<Record<string, boolean>>({});
  const [probingRoot, setProbingRoot] = useState<string | null>(null);
  const [probeError, setProbeError] = useState<string | null>(null);

  async function openRecent(root: string) {
    if (probingRoot) return;
    setProbingRoot(root);
    setProbeError(null);
    let probeOk = false;
    try {
      await fetchRuns(root);
      probeOk = true;
    } catch (error) {
      if (error instanceof ApiError && error.code === "PROJECT_NOT_FOUND") {
        setStaleRoots((current) => ({ ...current, [root]: true }));
      } else {
        setProbeError(error instanceof Error ? error.message : "Could not open the project. Try again.");
      }
    } finally {
      setProbingRoot(null);
    }
    if (probeOk) {
      touchRecent(root);
      onOpenProject(root);
    }
  }

  function remove(root: string) {
    removeRecent(root);
    setRecents(listRecents());
    setStaleRoots((current) => {
      const next = { ...current };
      delete next[root];
      return next;
    });
  }

  return (
    <>
      {probeError && <p className="launcher-notice" role="alert">{probeError}</p>}
      {recents.length > 0 ? (
        <ul aria-label="recent projects" data-testid="recent-projects-panel" className="launcher-recents">
          {recents.map((recent) => {
            const stale = Boolean(staleRoots[recent.root]);
            const name = projectName(recent.root);
            return (
              <li key={recent.root} className="launcher-recent" data-stale={stale || undefined}>
                <button
                  type="button"
                  className="launcher-recent__open"
                  onClick={() => void openRecent(recent.root)}
                  disabled={stale || probingRoot === recent.root}
                >
                  <span className="launcher-recent__icon"><FolderIcon /></span>
                  <span className="launcher-recent__text">
                    <strong>{name}</strong>
                    <span className="launcher-recent__path">{recent.root}</span>
                  </span>
                  <span className="launcher-recent__meta">
                    {stale ? <span className="launcher-recent__missing">Missing</span>
                      : probingRoot === recent.root ? "Opening…" : formatRelativeTime(recent.lastOpened)}
                  </span>
                </button>
                <button
                  type="button"
                  className="launcher-recent__remove"
                  aria-label="Remove"
                  data-testid={`recent-remove-${recent.root}`}
                  onClick={() => remove(recent.root)}
                  title={`Remove ${name} from this list (the project files on disk are left alone)`}
                >
                  <CloseIcon />
                </button>
              </li>
            );
          })}
        </ul>
      ) : null}
    </>
  );
}
