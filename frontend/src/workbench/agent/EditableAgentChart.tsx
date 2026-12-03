import { useState } from "react";
import { AgentChart, type ChartSpec } from "./AgentChart";
import { reviseChartAppearance } from "./agentApi";

type Props = {
  chart: ChartSpec;
  revision: string;
  projectRoot: string;
  sessionId: string | null;
  entryId: string;
  disabled: boolean;
  pinned: boolean;
  onPin?: (id: string, title: string) => Promise<void>;
  onUnpin?: (id: string) => Promise<void>;
};

export function EditableAgentChart({ chart, revision, projectRoot, sessionId, entryId, disabled, pinned, onPin, onUnpin }: Props) {
  const [saved, setSaved] = useState({ chart_revision: revision, appearance: chart.appearance });
  const [instruction, setInstruction] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function apply() {
    if (!sessionId || disabled || busy || !instruction.trim()) return;
    setBusy(true);
    setError("");
    try {
      const response = await reviseChartAppearance(projectRoot, sessionId, entryId, saved.chart_revision, instruction.trim());
      if (response.chart_id !== entryId) throw new Error("The response refers to a different chart.");
      setSaved(response);
      setInstruction("");
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : "Could not update this chart.");
    } finally {
      setBusy(false);
    }
  }
  return <div data-chart-entry={entryId}>
    <AgentChart chart={{ ...chart, appearance: saved.appearance }} />
    {sessionId && <details>
      <summary>Edit chart appearance</summary>
      <form onSubmit={(event) => { event.preventDefault(); void apply(); }}>
        <label>Palette or size <input value={instruction} maxLength={150} placeholder="e.g. use monochrome palette"
          disabled={disabled || busy} onChange={(event) => setInstruction(event.target.value)} /></label>
        <button type="submit" disabled={disabled || busy || !instruction.trim()}>Apply to this chart</button>
      </form>
      {error && <div role="alert">{error}</div>}
    </details>}
    {(pinned ? onUnpin : onPin) && <button type="button" disabled={disabled || busy} onClick={() => {
      if (pinned) void onUnpin?.(entryId);
      else void onPin?.(entryId, chart.title.trim().slice(0, 120) || "Chart");
    }}>{pinned ? "Unpin chart" : "Pin chart"}</button>}
  </div>;
}
