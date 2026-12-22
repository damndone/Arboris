import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { createPortal } from "react-dom";
import { ApiError, createProject } from "../api";
import { CloseIcon } from "../workspace/icons";
import "./launcher.css";

export const CREATE_PROJECT_TITLE_ID = "create-project-title";

interface CreateProjectModalProps {
  /** Controls visibility; modal renders null when false. */
  open: boolean;
  /** Called on Escape, close button, Cancel, or backdrop click. */
  onClose: () => void;
  /** Called with the backend's project_root after a successful create. */
  onCreated: (projectRoot: string) => void;
  /** Parent folder the form starts with, such as the latest project's. */
  defaultParent?: string;
}

/**
 * The New project dialog, shared by the start screen and the topbar project
 * switcher. A browser folder picker cannot report an absolute server path, so
 * Browse only fills the name; the parent folder is typed.
 */
export function CreateProjectModal({
  open,
  onClose,
  onCreated,
  defaultParent = "",
}: CreateProjectModalProps) {
  const [parent, setParent] = useState(defaultParent);
  const [name, setName] = useState("demo");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [browseWarning, setBrowseWarning] = useState<string | null>(null);
  const folderInputRef = useRef<HTMLInputElement | null>(null);
  const nameInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!open) return;
    setParent(defaultParent);
    setName("demo");
    setError(null);
    setBrowseWarning(null);
    setBusy(false);
    window.setTimeout(() => nameInputRef.current?.select(), 0);
  }, [open, defaultParent]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopImmediatePropagation();
        onClose();
      }
    };
    window.addEventListener("keydown", onKey, { capture: true });
    return () =>
      window.removeEventListener("keydown", onKey, { capture: true });
  }, [open, onClose]);

  if (!open) return null;

  const projectErrors: Record<string, string> = {};
  if (parent.trim() === "") projectErrors.parent = "Required";
  if (name.trim() === "") projectErrors.name = "Required";
  else if (name.includes("/") || name.includes("\\"))
    projectErrors.name = "No path separators";

  const canCreate = Object.keys(projectErrors).length === 0 && !busy;
  const targetParent = parent.trim().replace(/\/+$/, "");
  const showTarget = Boolean(parent.trim() && name.trim() && !projectErrors.name);

  async function onCreateProject(event?: FormEvent) {
    event?.preventDefault();
    if (!canCreate) return;
    setBusy(true);
    setError(null);
    try {
      const result = await createProject(parent.trim(), name.trim());
      onCreated(result.project_root);
    } catch (err) {
      const message =
        err instanceof ApiError
          ? `[HTTP ${err.status}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "Project creation failed";
      setError(message);
    } finally {
      setBusy(false);
    }
  }

  function onFolderFiles(files: FileList | null) {
    const first = files?.[0] as (File & { webkitRelativePath?: string }) | undefined;
    const relativePath = first?.webkitRelativePath;
    const folderName = relativePath?.split("/").filter(Boolean)[0];
    if (folderName && (name.trim() === "" || name === "demo")) {
      setName(folderName);
    }
    setBrowseWarning(
      "The browser shares only the folder name, not an absolute parent directory the backend can reach. Type the parent folder.",
    );
  }

  return createPortal(
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby={CREATE_PROJECT_TITLE_ID}
      data-testid="create-project-modal"
      className="launcher-dialog-backdrop"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <form className="launcher-dialog" onClick={(e) => e.stopPropagation()} onSubmit={onCreateProject}>
        <header className="launcher-dialog__head">
          <h2 id={CREATE_PROJECT_TITLE_ID}>New project</h2>
          <button type="button" className="launcher-icon-button" onClick={onClose} aria-label="Close">
            <CloseIcon />
          </button>
        </header>
        <label className="launcher-field">
          <span>Name</span>
          <input
            ref={nameInputRef}
            type="text"
            aria-label="project name"
            aria-invalid={Boolean(projectErrors.name)}
            value={name}
            spellCheck={false}
            onChange={(event) => setName(event.target.value)}
          />
          {projectErrors.name && name !== "" ? <span className="launcher-field__error">{projectErrors.name}</span> : null}
        </label>
        <div className="launcher-field">
          <label htmlFor="create-project-parent">Location</label>
          <div className="launcher-field__row">
            <input
              id="create-project-parent"
              type="text"
              aria-label="parent folder"
              placeholder="/path/to/workspace"
              value={parent}
              spellCheck={false}
              onChange={(event) => setParent(event.target.value)}
            />
            <button type="button" onClick={() => folderInputRef.current?.click()}>Browse</button>
            <input
              ref={folderInputRef}
              aria-label="folder picker"
              className="visually-hidden"
              type="file"
              multiple
              {...({ webkitdirectory: "true", directory: "true" } as Record<string, string>)}
              onChange={(event) => onFolderFiles(event.target.files)}
            />
          </div>
          {browseWarning ? <span className="launcher-field__hint" role="status">{browseWarning}</span> : null}
        </div>
        {showTarget ? (
          <p className="launcher-dialog__target" title={`${targetParent}/${name.trim()}`}>
            <span className="launcher-dialog__target-parent">{targetParent}</span>
            <span className="launcher-dialog__target-name">/{name.trim()}</span>
          </p>
        ) : null}
        {error ? <p className="launcher-notice" role="alert">{error}</p> : null}
        <footer className="launcher-dialog__actions">
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="submit" data-variant="primary" disabled={!canCreate}>
            {busy ? "Creating…" : "Create project"}
          </button>
        </footer>
      </form>
    </div>,
    document.body,
  );
}
