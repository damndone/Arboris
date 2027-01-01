// v1.9.0 — saved estimates from several runs in one regression table. It reads
// what each run stored; nothing is re-estimated and the active run does not
// change. Columns are descriptive, not a test of coefficient differences.

import { useEffect, useState } from "react";
import { InfoHint } from "../../theme/InfoHint";
import "../../workbench/views/tables.css";
import "./modelResult.css";
import { sampleCounts } from "../../format/inference";
import { fittedLabel } from "../../format/terms";
import { shortRunId } from "../../lineage/runRail/runFormat";
import { fetchRunDetail, type ModelResult } from "../../api";
import { MethodNotices } from "../../runResult/EngineProvenanceNotice";
import { buildRegressionTablePacket, RegressionTable } from "../../report/RegressionTable";

type GroupNotes = { runId: string; notes: string[] };

/** A run's models, with ids and evidence sources prefixed by the run so columns from different runs never collide. */
function fromRun(runId: string, models: ModelResult[]): ModelResult[] {
  return models.map((model) => ({
    ...model,
    model_id: `${runId}:${model.model_id}`,
    model_label: `${fittedLabel(model) || model.model_type || model.model_id} · ${shortRunId(runId)}`,
    coefficients: Object.fromEntries(
      Object.entries(model.coefficients ?? {}).map(([term, coefficient]) => [
        term,
        { ...coefficient, source_id: `${runId}:${coefficient.source_id || `${model.model_id}.${term}`}` },
      ]),
    ),
  }));
}

export function CrossRunTable({ projectRoot, runIds, compareFirstPair = false, nameOf, id }: {
  projectRoot: string; runIds: string[]; compareFirstPair?: boolean; nameOf?: (runId: string) => string | null; id?: string;
}) {
  const [opened, setOpened] = useState(!compareFirstPair);
  const [selected, setSelected] = useState<string[]>(() => compareFirstPair ? runIds.slice(0, 2) : []);
  const [models, setModels] = useState<ModelResult[]>([]);
  const [notes, setNotes] = useState<GroupNotes[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const selectedKey = JSON.stringify(opened ? selected.filter((id) => runIds.includes(id)) : []);

  useEffect(() => {
    const ids = JSON.parse(selectedKey) as string[];
    setModels([]);
    setNotes([]);
    setError("");
    if (!ids.length) {
      setLoading(false);
      return undefined;
    }
    let live = true;
    setLoading(true);
    Promise.all(ids.map(async (runId) => fromRun(runId, (await fetchRunDetail(projectRoot, runId)).model_results ?? [])))
      .then((perRun) => {
        if (!live) return;
        setModels(perRun.flat());
        setNotes(
          perRun.flatMap((runModels, index) => {
            const byGroup = buildRegressionTablePacket(runModels).byGroup;
            return byGroup ? [{ runId: ids[index], notes: byGroup }] : [];
          }),
        );
      })
      .catch((reason) => live && setError(String(reason)))
      .finally(() => live && setLoading(false));
    return () => {
      live = false;
    };
  }, [projectRoot, selectedKey]);

  if (runIds.length < 2) return null;
  const counts = models.map(sampleCounts);
  const samplesDiffer = (["units", "rows"] as const).some(key =>
    new Set(counts.map(item => item[key]).filter(value => value !== null)).size > 1);
  const toggle = (id: string, on: boolean) => setSelected((old) => (on ? [...old, id] : old.filter((value) => value !== id)));

  return (
    <section id={id} className="rs-card rs-comparison" aria-label="Compare saved models">
      <details onToggle={event => { if (event.currentTarget.open) setOpened(true); }}>
        <summary>
          <span>Compare saved models side by side</span>
          <InfoHint label="About comparing models">Puts saved estimates of the chosen runs in one table. This describes them; it does not test whether coefficients differ.</InfoHint>
        </summary>
        <div className="ws-run-choices" role="group" aria-label="Runs to compare">
          {runIds.map((id) => (
            <label key={id} className="ws-run-choice" title={id}>
              <input type="checkbox" aria-label={`Include run ${id}`} checked={selected.includes(id)} onChange={(event) => toggle(id, event.target.checked)} />
              {nameOf?.(id) && <span>{nameOf(id)}</span>}
              <small>{shortRunId(id)}</small>
            </label>
          ))}
        </div>
        {loading && <p role="status" className="rs-empty">Loading saved estimates…</p>}
        {error && <p role="alert" className="rs-empty">{error}</p>}
        {models.length > 0 && (
          <div className="wb-result-table-scroll" role="region" aria-label="Saved estimates" tabIndex={0}>
            <RegressionTable showModelIds={false} packet={{ ...buildRegressionTablePacket(models), byGroup: undefined }} />
          </div>
        )}
        {samplesDiffer && !notes.length && (
          <p role="note" className="regression__note">These models were estimated on different samples.</p>
        )}
        <MethodNotices models={models} />
        {notes.map((group) => (
          <div key={group.runId} className="regression__note" role="note" aria-label={`Group evidence for ${group.runId}`}>
            <strong>Run {shortRunId(group.runId)}</strong>
            {group.notes.map((note) => <p key={note}>{note}</p>)}
          </div>
        ))}
      </details>
    </section>
  );
}
