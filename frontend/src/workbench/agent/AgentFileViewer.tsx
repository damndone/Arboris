// A file or report opened from the Agent column, over the page: it closes with ×, Esc or a click outside,
// and the conversation stays where it was. Everything but an image shows as loaded text, so it also works
// where a browser would only download the file or refuses to frame the URL; Download gets the original.

import { useEffect, useRef, useState, type MouseEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { artifactDownloadUrl } from "../../api";
import type { FigureReference } from "../../workspace/agent/figureQuestion";
import type { AgentMessage } from "./agentTypes";

type Attachment = NonNullable<AgentMessage["attachments"]>[number];
type Content = "image" | "text" | "page";

type ViewerProps = {
  title: string;
  url: string;
  content: Content;
  downloadUrl?: string;
  downloadName?: string;
  expectedHash?: string;
  onClose: () => void;
};

function AgentFileViewer({ title, url, downloadUrl, downloadName = title, content, expectedHash, onClose }: ViewerProps) {
  const closeButton = useRef<HTMLButtonElement>(null);
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    closeButton.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopImmediatePropagation();
      onClose();
    };
    window.addEventListener("keydown", onKey, { capture: true });
    return () => {
      window.removeEventListener("keydown", onKey, { capture: true });
      opener?.focus?.();
    };
  }, [onClose]);

  useEffect(() => {
    if (content === "image") return undefined;
    const request = new AbortController();
    fetch(url, { signal: request.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error();
        if (!expectedHash) return response.text();
        const bytes = await response.arrayBuffer();
        const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
        if (Array.from(hash, byte => byte.toString(16).padStart(2, "0")).join("") !== expectedHash) {
          if (!request.signal.aborted) setError("This report no longer matches the saved version.");
          return null;
        }
        return new TextDecoder().decode(bytes);
      })
      .then(value => { if (!request.signal.aborted) setText(value); })
      .catch(() => {
        if (!request.signal.aborted) setError("This file could not be loaded.");
      });
    return () => request.abort();
  }, [content, url, expectedHash]);

  return createPortal(
    <div className="wb-file-viewer" role="dialog" aria-modal="true" aria-label={title} data-testid="agent-file-viewer"
      onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <div className="wb-file-viewer__card">
        <header className="wb-file-viewer__head">
          <span className="wb-file-viewer__title" title={title}>{title}</span>
          {downloadUrl && <a href={downloadUrl} download={downloadName}>Download</a>}
          <button ref={closeButton} type="button" aria-label="Close" onClick={onClose}>×</button>
        </header>
        {content === "image" && <div className="wb-file-viewer__image"><img src={url} alt={title} /></div>}
        {content === "page" && text !== null && !error && <iframe className="wb-file-viewer__frame" srcDoc={text} title={title} sandbox="" />}
        {(content === "text" || text === null || error) && content !== "image" && (
          <pre className="wb-file-viewer__text">{error || (text ?? "Loading…")}</pre>
        )}
      </div>
    </div>,
    document.body,
  );
}

/** A modified click still opens the plain link, the way any link does. */
function opensHere(event: MouseEvent): boolean {
  if (event.metaKey || event.ctrlKey || event.shiftKey) return false;
  event.preventDefault();
  return true;
}

export function AgentAttachmentLink({ attachment, url }: { attachment: Attachment; url?: string }) {
  const [open, setOpen] = useState(false);
  const isImage = attachment.kind === "image";
  const content: Content = isImage ? "image" : "text";
  return (
    <>
      <a href={url} target="_blank" rel="noreferrer" title={attachment.name}
        className={isImage && url ? "wb-agent-attachment-image" : "wb-agent-attachment-file"}
        onClick={(event) => { if (url && opensHere(event)) setOpen(true); }}>
        {isImage && url ? <img src={url} alt={attachment.name} /> : attachment.name}
      </a>
      {open && url && (
        <AgentFileViewer title={attachment.name} content={content} downloadUrl={url} onClose={() => setOpen(false)}
          url={content === "text" ? `${url}&view=text` : url} />
      )}
    </>
  );
}

/** The figure a question names, shown from this computer; nothing is sent to draw it. */
export function AgentFigurePreview({ figure, projectRoot }: { figure: FigureReference; projectRoot: string }) {
  const [open, setOpen] = useState(false);
  const [missing, setMissing] = useState(false);
  if (missing) return null;
  const url = artifactDownloadUrl(projectRoot, figure.runId, figure.artifactId);
  const name = `${figure.artifactId}.png`;
  return (
    <>
      <button type="button" className="wb-agent-attachment-image" aria-label={`Preview ${name}`} onClick={() => setOpen(true)}>
        <img src={url} alt="" onError={() => setMissing(true)} />
      </button>
      {open && <AgentFileViewer title={name} content="image" url={url} downloadUrl={url} onClose={() => setOpen(false)} />}
    </>
  );
}

export function AgentAuditLink({ url, title, className, children }: { url: string; title: string; className?: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <a href={url} target="_blank" rel="noreferrer" aria-label={title} title={title} className={className}
        onClick={(event) => { if (opensHere(event)) setOpen(true); }}>
        {children}
      </a>
      {open && <AgentFileViewer title="Agent audit" content="page" url={url} downloadUrl={url} downloadName="agent-audit.html" onClose={() => setOpen(false)} />}
    </>
  );
}

/** Use only the server-projected artifact identity. Older messages have no reference. */
export function AgentSavedReport({ message, projectRoot }: { message: AgentMessage; projectRoot: string }) {
  const [open, setOpen] = useState(false);
  if (!message.saved_report) return null;
  const { run_id, artifact_id, sha256, interim } = message.saved_report;
  const title = interim ? "Interim report" : "Saved report";
  const safeId = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,199}$/;
  if (typeof run_id !== "string" || !safeId.test(run_id) || typeof artifact_id !== "string" || !safeId.test(artifact_id)
    || typeof sha256 !== "string" || !/^[a-f0-9]{64}$/.test(sha256)) return null;
  const url = artifactDownloadUrl(projectRoot, run_id, artifact_id);
  return <>
    <button type="button" className="wb-agent-message-link" onClick={() => setOpen(true)}>Open {title.toLowerCase()}</button>
    {open && <AgentFileViewer key={url + sha256} title={title} content="page" url={url}
      expectedHash={sha256} onClose={() => setOpen(false)} />}
  </>;
}
