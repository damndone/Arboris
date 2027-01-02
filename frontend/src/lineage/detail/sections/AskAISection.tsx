// frontend/src/lineage/detail/sections/AskAISection.tsx
//
import { FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { LlmContextSummary } from "../../../llm/LlmContextSummary";
import { isAskAIEnabled, useAgentEnabled } from "../../../workbench/featureFlags";
import { useProjectRootOptional } from "../../../workbench/ProjectRootContext";
import {
  appendAiActivity,
  askAiHistoryForNode,
  makeActivityId,
  type AskAiActivityRecord,
} from "../../../aiActivity/aiActivityLog";
import { renderMarkdown } from "../../../report/markdown";
import type { ArtifactRef, GraphViewNode } from "../../api/graphViewTypes";
import {
  fetchAnalysisLoopPackets,
  type AnalysisLoopPacketsResponse,
} from "../../api/analysisLoop";
import { ResolverFailureState } from "../ResolverFailureState";
import { useResolvedNodeOperationContext } from "../NodeOperationContextProvider";
import { askAiForNode, fetchLlmConfig, type LlmConfigInfo } from "./askAiClient";
import { buildAskAIContextPacket } from "./askAiContextPacket";

const DEFAULT_QUESTION = "Explain this node and its risks.";

type ArtifactCategory = "data" | "tables" | "analysis";

const ARTIFACT_CATEGORY_LABELS: Record<ArtifactCategory, string> = {
  data: "data",
  tables: "tables",
  analysis: "analysis",
};

function classifyArtifact(artifact: ArtifactRef): ArtifactCategory {
  const haystack = `${artifact.name} ${artifact.mime}`.toLowerCase();
  if (
    /(?:data|raw|clean|dataset|profile)/.test(haystack) ||
    /(?:text\/csv|application\/csv|parquet|stata|\.dta\b)/.test(haystack)
  ) {
    return "data";
  }
  if (
    /(?:spreadsheet|excel|xlsx|xls|table|tabular)/.test(haystack)
  ) {
    return "tables";
  }
  return "analysis";
}

function countArtifactsByCategory(artifacts: readonly ArtifactRef[]) {
  return artifacts.reduce<Record<ArtifactCategory, number>>(
    (counts, artifact) => {
      counts[classifyArtifact(artifact)] += 1;
      return counts;
    },
    { data: 0, tables: 0, analysis: 0 },
  );
}

function artifactCategoryLabel(category: ArtifactCategory, count: number) {
  const label = ARTIFACT_CATEGORY_LABELS[category];
  return `${count} ${category === "tables" && count === 1 ? "table" : label}`;
}

export function AskAISection({ node }: { node: GraphViewNode }) {
  const askAIEnabled = useAgentEnabled() && isAskAIEnabled();
  const resolvedContext = useResolvedNodeOperationContext();
  const projectRoot = useProjectRootOptional();
  const resolvedNodeContext =
    resolvedContext?.ok === true ? resolvedContext.context : null;
  const analysisLoopRunId = resolvedNodeContext?.run_rerun_from
    ? resolvedNodeContext.ownership.owner_run_id
    : null;
  const analysisLoopRequestKey = resolvedNodeContext && analysisLoopRunId
    ? `${resolvedNodeContext.context_fingerprint}:${analysisLoopRunId}`
    : null;
  const [analysisLoopState, setAnalysisLoopState] = useState<{
    key: string;
    response: AnalysisLoopPacketsResponse;
  } | null>(null);
  const [analysisLoopSettledKey, setAnalysisLoopSettledKey] = useState<string | null>(null);
  useEffect(() => {
    let cancelled = false;
    if (
      !askAIEnabled ||
      !projectRoot ||
      !analysisLoopRunId ||
      !analysisLoopRequestKey
    ) {
      setAnalysisLoopState(null);
      setAnalysisLoopSettledKey(null);
      return () => {
        cancelled = true;
      };
    }
    setAnalysisLoopState(null);
    setAnalysisLoopSettledKey(null);
    fetchAnalysisLoopPackets(projectRoot, analysisLoopRunId)
      .then((response) => {
        if (!cancelled) {
          setAnalysisLoopState({
            key: analysisLoopRequestKey,
            response,
          });
          setAnalysisLoopSettledKey(analysisLoopRequestKey);
        }
      })
      .catch(() => {
        // Analysis Loop evidence is additive.  A missing or unavailable
        // packet must not make the ordinary read-only Ask AI surface fail.
        if (!cancelled) {
          setAnalysisLoopState(null);
          setAnalysisLoopSettledKey(analysisLoopRequestKey);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [askAIEnabled, analysisLoopRequestKey, analysisLoopRunId, projectRoot]);
  const packet = useMemo(
    () =>
      askAIEnabled && resolvedContext?.ok === true
        ? buildAskAIContextPacket(
            resolvedContext.context,
            analysisLoopState?.key === analysisLoopRequestKey
              ? analysisLoopState.response
              : null,
          )
        : null,
    [
      askAIEnabled,
      resolvedContext?.ok,
      resolvedContext?.ok === true
        ? resolvedContext.context.context_fingerprint
        : null,
      resolvedContext?.ok === true
        ? resolvedContext.context.selection.forest_node_key
        : null,
      analysisLoopRequestKey,
      analysisLoopState,
    ],
  );
  const analysisLoopLoading = Boolean(
    analysisLoopRequestKey && analysisLoopSettledKey !== analysisLoopRequestKey,
  );
  const packetPreview = useMemo(
    () => (packet ? JSON.stringify(packet, null, 2) : null),
    [packet],
  );
  const contextIdentity =
    packet === null
      ? null
      : `${packet.context_fingerprint}:${packet.selection.forest_node_key}`;
  const latestContextIdentityRef = useRef<string | null>(contextIdentity);
  const requestVersionRef = useRef(0);
  latestContextIdentityRef.current = contextIdentity;
  const [question, setQuestion] = useState(DEFAULT_QUESTION);
  const [answer, setAnswer] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [requestStartedAt, setRequestStartedAt] = useState<number | null>(null);
  const [clock, setClock] = useState(() => Date.now());
  const [llmConfig, setLlmConfig] = useState<LlmConfigInfo | null>(null);
  const [showAllArtifacts, setShowAllArtifacts] = useState(false);
  // v1.6.12 (V6): per-node Q&A history — regenerating no longer erases the
  // previous answer; every exchange lands in the typed AI activity log.
  const nodeKey = packet?.selection.forest_node_key ?? null;
  const [history, setHistory] = useState<AskAiActivityRecord[]>([]);

  useEffect(() => {
    requestVersionRef.current += 1;
    setAnswer(null);
    setError(null);
    setIsSubmitting(false);
    setRequestStartedAt(null);
    setShowAllArtifacts(false);
    setHistory(
      projectRoot && nodeKey ? askAiHistoryForNode(projectRoot, nodeKey) : [],
    );
  }, [contextIdentity, projectRoot, nodeKey]);

  useEffect(() => {
    if (!isSubmitting || requestStartedAt === null) return undefined;
    setClock(Date.now());
    const timer = window.setInterval(() => setClock(Date.now()), 1_000);
    return () => window.clearInterval(timer);
  }, [isSubmitting, requestStartedAt]);

  const elapsedSeconds = requestStartedAt === null
    ? 0
    : Math.max(0, Math.floor((clock - requestStartedAt) / 1_000));

  const artifacts = node.artifacts ?? [];
  const artifactCategoryCounts = useMemo(
    () => countArtifactsByCategory(artifacts),
    [artifacts],
  );
  const visibleArtifacts = showAllArtifacts ? artifacts : artifacts.slice(0, 1);

  if (!askAIEnabled) return null;

  function logExchange(record: Omit<AskAiActivityRecord, "id" | "at" | "kind" | "node_key" | "node_label">) {
    if (!projectRoot || !nodeKey) return;
    appendAiActivity(projectRoot, {
      kind: "ask_ai",
      id: makeActivityId(),
      at: new Date().toISOString(),
      node_key: nodeKey,
      node_label: node.title,
      ...record,
    });
    setHistory(askAiHistoryForNode(projectRoot, nodeKey));
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await ask(question);
  }

  async function ask(questionText: string) {
    const question = questionText;
    const requestIdentity = contextIdentity;
    if (
      !packet ||
      analysisLoopLoading ||
      !requestIdentity ||
      question.trim() === ""
    ) return;
    const requestVersion = requestVersionRef.current + 1;
    requestVersionRef.current = requestVersion;

    setIsSubmitting(true);
    setRequestStartedAt(Date.now());
    setError(null);
    setAnswer(null);
    try {
      const response = await askAiForNode(packet, question, projectRoot);
      if (
        latestContextIdentityRef.current !== requestIdentity ||
        requestVersionRef.current !== requestVersion
      ) {
        return;
      }
      setAnswer(response.text);
      logExchange({
        question,
        status: "answered",
        model: response.model,
        context_fingerprint: packet.context_fingerprint,
        answer: response.text,
      });
    } catch (err) {
      if (
        latestContextIdentityRef.current !== requestIdentity ||
        requestVersionRef.current !== requestVersion
      ) {
        return;
      }
      const message = err instanceof Error ? err.message : "Ask AI failed";
      setError(message);
      logExchange({
        question,
        status: "error",
        context_fingerprint: packet.context_fingerprint,
        error: message,
      });
    } finally {
      if (
        latestContextIdentityRef.current === requestIdentity &&
        requestVersionRef.current === requestVersion
      ) {
        setIsSubmitting(false);
        setRequestStartedAt(null);
      }
    }
  }

  return (
    <section
      aria-label="Ask AI"
      data-testid="ask-ai-section"
      style={{ marginTop: 18 }}
    >
      <div
        className="ln-section-label"
        style={{
          marginBottom: 6,
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
        }}
      >
        <span>Ask AI</span>
        <span style={{ display: "inline-flex", gap: 7, alignItems: "center" }}>
          {isSubmitting ? <span data-testid="ask-ai-elapsed" aria-live="polite">{`Working · ${elapsedSeconds}s`}</span> : null}
          <LlmProviderBadge onConfig={packet ? setLlmConfig : undefined} />
        </span>
      </div>
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          gap: 6,
          padding: 10,
          background: "var(--bg-card-2)",
          borderRadius: 8,
          fontSize: "var(--text-small)",
          color: "var(--label-secondary)",
        }}
      >
        {resolvedContext?.ok === false ? (
          <ResolverFailureState result={resolvedContext} />
        ) : (
          <>
            <span>
              AI will use this node's context (kind: <code>{node.kind}</code>,
              stage: <code>{node.stage}</code>) as its scope.
            </span>
            {packet && (
              <>
                <LlmContextSummary
                  packet={packet}
                  contextWindowTokens={llmConfig?.context_window_tokens}
                  supports1m={llmConfig?.supports_1m}
                />
                <details>
                  <summary>Context preview</summary>
                  <pre
                    data-testid="ask-ai-context-preview"
                    style={{
                      margin: "8px 0 0",
                      maxHeight: 280,
                      overflow: "auto",
                      whiteSpace: "pre-wrap",
                      wordBreak: "break-word",
                    }}
                  >
                    {packetPreview}
                  </pre>
                </details>
              </>
            )}
          </>
        )}
        {packet && artifacts.length > 0 && (
          <div
            data-testid="ask-ai-artifacts"
            style={{
              display: "flex",
              flexDirection: "column",
              gap: 7,
              paddingTop: 2,
            }}
          >
            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 8,
              }}
            >
              <span style={{ color: "var(--label-tertiary)", fontSize: "var(--text-caption)" }}>
                Attached artifacts
              </span>
              <span
                data-testid="ask-ai-artifact-count"
                style={{ color: "var(--label-tertiary)", fontSize: "var(--text-caption)" }}
              >
                {artifacts.length} total
              </span>
            </div>
            <div
              aria-label="Artifact categories"
              style={{ display: "flex", flexWrap: "wrap", gap: 5 }}
            >
              {(Object.keys(ARTIFACT_CATEGORY_LABELS) as ArtifactCategory[]).map(
                (category) => (
                  <span
                    key={category}
                    data-testid={`ask-ai-artifact-category-${category}`}
                    style={{
                      padding: "3px 7px",
                      borderRadius: 999,
                      border: "1px solid var(--separator)",
                      background: "var(--bg-card)",
                      color: "var(--label-tertiary)",
                      fontSize: "var(--text-caption)",
                      lineHeight: 1.2,
                    }}
                  >
                    {artifactCategoryLabel(
                      category,
                      artifactCategoryCounts[category],
                    )}
                  </span>
                ),
              )}
            </div>
            <div
              style={{
                display: "flex",
                flexDirection: "column",
                gap: 0,
                borderTop: "1px solid var(--separator)",
              }}
            >
              {visibleArtifacts.map((artifact) => (
                <div
                  key={artifact.name}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 8,
                    padding: "6px 0",
                    borderBottom: "1px solid var(--separator)",
                  }}
                >
                  <code
                    title={artifact.name}
                    style={{
                      minWidth: 0,
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                      whiteSpace: "nowrap",
                      fontSize: "var(--text-caption)",
                    }}
                  >
                    {artifact.name}
                  </code>
                  {/* v1.6.12 T4 (A3) — one-click focused explanation. The
                   * artifact's preview already travels in the packet; the
                   * focused question makes the model explain THAT artifact. */}
                  <button
                    type="button"
                    data-testid={`ask-ai-explain-${artifact.name}`}
                    disabled={isSubmitting}
                    onClick={() => {
                      const q = `Explain the artifact "${artifact.name}" from this node's context: what does it contain, what does it tell us about the data, and what should I watch out for?`;
                      setQuestion(q);
                      void ask(q);
                    }}
                    style={{
                      flexShrink: 0,
                      padding: "1px 8px",
                      minHeight: 0,
                      borderRadius: 999,
                      border: "1px solid var(--separator)",
                      background: "var(--bg-card-2)",
                      color: "var(--label)",
                      fontSize: "var(--text-caption)",
                      cursor: isSubmitting ? "not-allowed" : "pointer",
                    }}
                  >
                    Explain
                  </button>
                </div>
              ))}
            </div>
            {artifacts.length > 1 && (
              <button
                type="button"
                data-testid="ask-ai-artifacts-toggle"
                aria-expanded={showAllArtifacts}
                onClick={() => setShowAllArtifacts((expanded) => !expanded)}
                style={{
                  alignSelf: "flex-start",
                  padding: "2px 0",
                  border: 0,
                  background: "transparent",
                  color: "var(--label-secondary)",
                  fontSize: "var(--text-caption)",
                  cursor: "pointer",
                }}
              >
                {showAllArtifacts
                  ? "Show fewer"
                  : `+ ${artifacts.length - visibleArtifacts.length} more artifacts`}
              </button>
            )}
          </div>
        )}
        <form
          onSubmit={handleSubmit}
          style={{
            display: "flex",
            flexDirection: "column",
            gap: 8,
            marginTop: 4,
          }}
        >
          <textarea
            aria-label="Ask AI question"
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            rows={3}
            style={{
              width: "100%",
              boxSizing: "border-box",
              resize: "vertical",
              borderRadius: 6,
              border: "1px solid var(--separator)",
              background: "var(--bg-card)",
              color: "var(--label)",
              font: "inherit",
              fontSize: "var(--text-small)",
              padding: "8px 10px",
            }}
          />
          <button
            type="submit"
            disabled={
              !packet ||
              analysisLoopLoading ||
              isSubmitting ||
              question.trim() === ""
            }
            data-testid="ask-ai-section-button"
            aria-busy={analysisLoopLoading}
            title={analysisLoopLoading ? "Loading deterministic analysis evidence" : undefined}
            style={{
              alignSelf: "flex-start",
              padding: "6px 12px",
              borderRadius: 6,
              border: "1px solid var(--separator)",
              background: packet && !analysisLoopLoading
                ? "var(--tint-fill)"
                : "transparent",
              color: packet && !analysisLoopLoading
                ? "var(--on-tint)"
                : "var(--label-tertiary)",
              cursor: packet && !analysisLoopLoading && !isSubmitting
                ? "pointer"
                : "not-allowed",
              fontSize: "var(--text-small)",
              opacity: !packet || analysisLoopLoading || isSubmitting ? 0.7 : 1,
            }}
          >
            Ask AI about this node
          </button>
        </form>
        {error && (
          <div role="alert" style={{ color: "var(--status-fails-fg)" }}>
            {error}
          </div>
        )}
        {answer && (
          <div
            data-testid="ask-ai-answer"
            role="status"
            style={{
              marginTop: 4,
              padding: "6px 12px",
              borderRadius: 6,
              border: "1px solid var(--separator)",
              wordBreak: "break-word",
              color: "var(--label)",
            }}
          >
            {renderMarkdown(answer)}
          </div>
        )}
        <AskAiHistory history={history} latestShownInline={answer !== null} />
      </div>
    </section>
  );
}

/** v1.6.12 T5 (A4) — read-only LLM provider badge: which model answers, or a
 *  pointer to the env file when unconfigured. Key changes stay outside the UI. */
function LlmProviderBadge({
  onConfig,
}: {
  onConfig?: (config: LlmConfigInfo) => void;
}) {
  const [config, setConfig] = useState<LlmConfigInfo | null>(null);
  const configRef = useRef<LlmConfigInfo | null>(null);
  const onConfigRef = useRef(onConfig);
  useEffect(() => {
    onConfigRef.current = onConfig;
    if (onConfig && configRef.current) onConfig(configRef.current);
  }, [onConfig]);
  useEffect(() => {
    let cancelled = false;
    fetchLlmConfig()
      .then((info) => {
        if (!cancelled) {
          configRef.current = info;
          setConfig(info);
          onConfigRef.current?.(info);
        }
      })
      .catch(() => {
        /* endpoint unreachable — badge simply stays hidden */
      });
    return () => {
      cancelled = true;
    };
  }, []);
  if (!config) return null;
  if (!config.configured) {
    return (
      <span
        data-testid="llm-provider-badge"
        title="Configure the language-model provider in Workbench Settings, then restart the backend."
        style={{ fontSize: "var(--text-caption)", color: "var(--diff-removed)", fontWeight: 500 }}
      >
        LLM not configured
      </span>
    );
  }
  return (
    <span
      data-testid="llm-provider-badge"
      title={`Provider ${config.base_url ?? ""} · key ${config.key_present ? "present" : "missing"} — configured via env file, read-only here`}
      style={{ fontSize: "var(--text-caption)", color: "var(--label-tertiary)", fontWeight: 400 }}
    >
      {config.model}
    </span>
  );
}

/** Per-node Q&A history (V6). Read-only audit view — newest first; the most
 *  recent exchange is skipped while it is already shown inline above. */
function AskAiHistory({
  history,
  latestShownInline,
}: {
  history: AskAiActivityRecord[];
  latestShownInline: boolean;
}) {
  const entries = latestShownInline ? history.slice(1) : history;
  if (history.length === 0) {
    return (
      <div style={{ color: "var(--label-tertiary)", fontSize: "var(--text-caption)" }}>
        Past questions on this node will be kept here.
      </div>
    );
  }
  if (entries.length === 0) return null;
  return (
    <details data-testid="ask-ai-history" style={{ marginTop: 4 }}>
      <summary style={{ cursor: "pointer", fontSize: "var(--text-caption)" }}>
        History ({entries.length})
      </summary>
      <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 6 }}>
        {entries.map((record) => (
          <div
            key={record.id}
            data-testid="ask-ai-history-entry"
            style={{
              border: "1px solid var(--separator)",
              borderRadius: 6,
              padding: "6px 10px",
            }}
          >
            <div style={{ color: "var(--label-tertiary)", fontSize: "var(--text-caption)" }}>
              {new Date(record.at).toLocaleString()}
              {record.model ? ` · ${record.model}` : ""}
              {record.status === "error" ? " · failed" : ""}
            </div>
            <div style={{ fontWeight: 600, margin: "3px 0" }}>{record.question}</div>
            {record.status === "answered" ? (
              <div style={{ color: "var(--label)" }}>
                {renderMarkdown(record.answer ?? "")}
              </div>
            ) : (
              <div style={{ color: "var(--status-fails-fg)" }}>{record.error}</div>
            )}
          </div>
        ))}
      </div>
    </details>
  );
}
