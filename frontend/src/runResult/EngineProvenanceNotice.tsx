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
  return <aside aria-label={`Estimation engine for ${modelId}`} style={{display: "flex", flexDirection: "column", gap: 4, minWidth: 0, fontSize: 12, color: "var(--label-secondary)", overflowWrap: "anywhere"}}>
    <div style={{display: "flex", flexWrap: "wrap", alignItems: "baseline", gap: "2px 12px", minWidth: 0}}>
      <strong>Model: {modelId}</strong>
      <p style={{margin: 0}}>Requested engine: {provenance.requested}</p>
      <p style={{margin: 0}}>Actual engine: {provenance.used}</p>
    </div>
    <div style={{display: "flex", flexWrap: "wrap", alignItems: "baseline", gap: "2px 12px", minWidth: 0}}>
      {provenance.reason && <p style={{margin: 0}}>{provenance.reason}</p>}
      {provenance.bit_identical_to_reference !== undefined && <p style={{margin: 0}}>Bit-identical to reference: {provenance.bit_identical_to_reference ? "yes" : "no"}</p>}
      {provenance.build_identity_sha256 && <details style={{minWidth: 0, maxWidth: "100%"}}><summary>Build identity SHA256</summary><code>{provenance.build_identity_sha256}</code></details>}
      {provenance.requested === "fast" && <p style={{margin: 0}}>Experimental fast IV; resource acceptance pending.</p>}
    </div>
  </aside>;
}
