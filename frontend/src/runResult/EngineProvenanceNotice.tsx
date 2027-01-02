import type { ModelResult } from "../api";
import "./EngineProvenanceNotice.css";

function reviewMessages(model: ModelResult): string[] {
  const review = (model as {fit_review?: unknown}).fit_review;
  if (!Array.isArray(review)) return [];
  return review.flatMap(item => typeof item?.code === "string" && typeof item.message === "string" && item.message.trim()
    ? [item.message] : []);
}

export function MethodNotice({model, name}: {model: ModelResult; name?: string}) {
  const policy = (model as {fit_policy_version?: number}).fit_policy_version;
  const messages = reviewMessages(model);
  if (model.method_version == null && !model.method_notice && policy == null && !messages.length) return null;
  const details = <>
    {model.method_version != null && <strong>Method version {model.method_version}</strong>}
    {policy != null && <>{model.method_version != null && " · "}<span>Fit policy {policy}</span></>}
    {model.always_treated_excluded != null && <div>Always-treated units excluded: {model.always_treated_excluded}</div>}
    {model.method_notice && <div>{model.method_notice}</div>}
    {messages.length > 0 && <section className="saved-fit-review" aria-label={`Review saved analysis for ${model.model_id}`}>
      <strong>Review before reuse</strong>
      <ul>{messages.map(message => <li key={message}>{message}</li>)}</ul>
      <div>Choose <b>New analysis</b> to refit. Rerun keeps the original method.</div>
    </section>}
  </>;
  return <aside className="method-notice" aria-label={"Method for " + model.model_id}>
    {name ? <>
      <strong className="method-notice__name">{name}{(model.method_version != null || policy != null) && <span>: </span>}</strong>
      <div className="method-notice__details">{details}</div>
    </> : details}
  </aside>;
}

/** Several models in one place: each notice names the model it belongs to. */
export function MethodNotices({models}: {models: readonly ModelResult[]}) {
  return <>{models.map(model => <MethodNotice key={model.model_id} model={model}
    name={models.length > 1 ? (model as {model_label?: string}).model_label || model.model_id : undefined}/>)}</>;
}

type EngineProvenance = {
  requested: string;
  used: string;
  reason?: string;
  bit_identical_to_reference?: boolean;
  build_identity_sha256?: string;
};

/** One unknown boundary shared by result views; never inspect the full build. */
export function parseEngineProvenance(value: unknown): EngineProvenance | null {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return null;
  const record = value as Record<string, unknown>;
  if (typeof record.requested !== "string" || !record.requested || typeof record.used !== "string" || !record.used) return null;
  const provenance: EngineProvenance = {requested: record.requested.slice(0, 128), used: record.used.slice(0, 128)};
  if (typeof record.reason === "string" && record.reason) {
    provenance.reason = record.reason.slice(0, 500) + (record.reason.length > 500 ? "…" : "");
  }
  if (typeof record.bit_identical_to_reference === "boolean") provenance.bit_identical_to_reference = record.bit_identical_to_reference;
  if (typeof record.build_identity_sha256 === "string" && /^[0-9a-f]{64}$/i.test(record.build_identity_sha256)) {
    provenance.build_identity_sha256 = record.build_identity_sha256;
  }
  return provenance;
}

export function EngineProvenanceNotice({modelId, value}: {modelId: string; value: unknown}) {
  const provenance = parseEngineProvenance(value);
  if (!provenance) return null;
  return <aside aria-label={`Estimation engine for ${modelId}`} style={{display: "flex", flexDirection: "column", gap: 4, minWidth: 0, fontSize: "var(--text-small)", color: "var(--label-secondary)", overflowWrap: "anywhere"}}>
    <div className="engine-provenance-notice__row">
      <strong>Model: {modelId}</strong>
      <p>Requested engine: {provenance.requested}</p>
      <p>Actual engine: {provenance.used}</p>
    </div>
    <div className="engine-provenance-notice__row">
      {provenance.reason && <p>{provenance.reason}</p>}
      {provenance.bit_identical_to_reference !== undefined && <p>Bit-identical to reference: {provenance.bit_identical_to_reference ? "yes" : "no"}</p>}
      {provenance.build_identity_sha256 && <details><summary>Build identity SHA256</summary><code>{provenance.build_identity_sha256}</code></details>}
      {provenance.requested === "fast" && <p>Experimental fast IV; resource acceptance pending.</p>}
    </div>
  </aside>;
}
