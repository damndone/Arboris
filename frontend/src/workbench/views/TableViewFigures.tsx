import { useAgentEnabled, isAskAIEnabled } from "../featureFlags";
import { useEffect, useRef, useState } from "react";
import { artifactDownloadUrl } from "../../api";
import type { ArtifactItem } from "../../api";
import { useAskAgent } from "../../workspace/agent/askAgent";
import { figureQuestion } from "../../workspace/agent/figureQuestion";
import { fetchFigureImage } from "./figureAi";
import { humanize } from "./tableViewData";

export function FigureCard({
  item,
  projectRoot,
  runId,
}: {
  item: ArtifactItem;
  projectRoot: string;
  runId: string;
}) {
  const label = humanize(item.artifact_id);
  const imageUrl = artifactDownloadUrl(projectRoot, runId, item.artifact_id);
  const [menuOpen, setMenuOpen] = useState(false);
  const [copyMessage, setCopyMessage] = useState<string | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!menuOpen) return undefined;
    const closeWhenOutside = (event: PointerEvent) => {
      const target = event.target;
      if (target instanceof Node && menuRef.current?.contains(target)) return;
      setMenuOpen(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMenuOpen(false);
    };
    document.addEventListener("pointerdown", closeWhenOutside, true);
    document.addEventListener("keydown", closeOnEscape, true);
    return () => {
      document.removeEventListener("pointerdown", closeWhenOutside, true);
      document.removeEventListener("keydown", closeOnEscape, true);
    };
  }, [menuOpen]);

  async function copyChart() {
    setMenuOpen(false);
    try {
      const response = await fetch(imageUrl);
      if (!response.ok) throw new Error("chart download failed");
      const blob = await response.blob();
      if (!("clipboard" in navigator) || !("ClipboardItem" in window)) {
        throw new Error("clipboard is unavailable");
      }
      await navigator.clipboard.write([new ClipboardItem({ [blob.type || "image/png"]: blob })]);
      setCopyMessage("Chart copied");
    } catch {
      setCopyMessage("Copy is unavailable here — download the chart instead.");
    }
  }

  return (
    <figure style={{ margin: 0, position: "relative" }}>
      <img
        src={imageUrl}
        alt={`${item.artifact_id} figure`}
        loading="lazy"
        style={{
          width: "100%",
          height: "auto",
          borderRadius: 6,
          border: "1px solid var(--separator)",
          background: "var(--bg-card)",
        }}
        onContextMenu={(event) => {
          event.preventDefault();
          setCopyMessage(null);
          setMenuOpen(true);
        }}
      />
      {menuOpen && (
        <div ref={menuRef} className="wb-chart-context-menu" role="menu" aria-label="Chart actions">
          <button type="button" role="menuitem" onClick={() => void copyChart()}>Copy chart</button>
          <a role="menuitem" href={imageUrl} download={`${item.artifact_id}.png`} onClick={() => setMenuOpen(false)}>Download chart</a>
        </div>
      )}
      {copyMessage && <div role="status" style={{ fontSize: "var(--text-caption)", marginTop: 4 }}>{copyMessage}</div>}
      <FigureAskAi item={item} projectRoot={projectRoot} runId={runId} label={label} />
    </figure>
  );
}

/** Ask the Agent about a figure. The answer belongs to the conversation, where
 * it can be followed up; the image itself is sent only when that is chosen. */
export function FigureAskAi({
  item,
  projectRoot,
  runId,
  label,
}: {
  item: ArtifactItem;
  projectRoot: string;
  runId: string;
  label: string;
}) {
  const ask = useAskAgent();
  const enabled = useAgentEnabled() && isAskAIEnabled() && Boolean(projectRoot);
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sendImage, setSendImage] = useState(false);
  const withImage = sendImage && ask?.readsImages === true;

  async function handleAsk() {
    if (!ask) return;
    setAsking(true);
    setError(null);
    try {
      const files = withImage
        ? [new File([await fetchFigureImage(artifactDownloadUrl(projectRoot, runId, item.artifact_id))], `${item.artifact_id}.png`, { type: "image/png" })]
        : [];
      await ask.send(figureQuestion(label, { artifactId: item.artifact_id, runId }, withImage), files);
    } catch (reason: unknown) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setAsking(false);
    }
  }

  const imageDestination = `Also send the image to ${ask?.model ?? "the model"} — leaves your machine`;
  const title = ask?.busy ? "The Agent is still answering" : "Ask the Agent about this figure";
  return (
    <>
      <figcaption className="wb-figure-caption">
        <span>{label}</span>
        {enabled && ask && <span className="wb-figure-caption__actions">
          {ask.readsImages && (
            <label
              data-testid={`figure-send-image-${item.artifact_id}`}
              className="wb-figure-icon"
              data-on={sendImage || undefined}
              title={imageDestination}
            >
              <input
                type="checkbox"
                className="wb-figure-icon__check"
                aria-label={`Also send the ${label} image to the model`}
                checked={sendImage}
                disabled={asking}
                onChange={(event) => setSendImage(event.target.checked)}
              />
              <svg viewBox="0 0 16 16" aria-hidden="true"><rect x="2" y="3" width="12" height="10" rx="2" /><circle cx="6" cy="7" r="1.3" /><path d="m3.5 12 3.5-3.5 2.5 2.5 1.5-1.5 2 2" /></svg>
              <span className="visually-hidden">{imageDestination}</span>
            </label>
          )}
          <button
            type="button"
            className="wb-figure-icon"
            data-testid={`figure-ask-ai-button-${item.artifact_id}`}
            disabled={asking || ask.busy}
            onClick={() => void handleAsk()}
            aria-label="Ask the Agent about this figure"
            title={title}
            aria-busy={asking || undefined}
          >
            <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 1.8 9.4 6.6 14.2 8 9.4 9.4 8 14.2 6.6 9.4 1.8 8 6.6 6.6Z" /></svg>
          </button>
        </span>}
      </figcaption>
      {withImage && !asking && <div className="wb-figure-note">{imageDestination}</div>}
      {error && <div className="wb-figure-note wb-figure-note--error" role="alert">{error}</div>}
    </>
  );
}
