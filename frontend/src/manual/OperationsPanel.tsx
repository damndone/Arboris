import { useEffect, useRef, useState } from "react";
import { execute, type Operation, type Outcome, type Target } from "./manualApi";
import { ResearchIntent } from "./ResearchIntent";
import { reportForm } from "./schemaModel";
import { OperationPicker, whyNot } from "./operations/OperationPicker";
import { OutcomeView } from "./operations/OutcomeView";
import { StepCard } from "./operations/StepCard";
import { newStep, stepIssues, withMethod, type Step } from "./operations/steps";
import { targetKey, useLast, useOperationCatalog, useSelectedTarget, useTargetChoices, type AnalysisTarget, type ModelChoice } from "./operations/targets";
import "./manual.css";
import "../dataView/dataView.css";
import "./operations/operations.css";
import { Segmented } from "../theme/Segmented";

export type { ModelChoice, AnalysisTarget };
export type AnalysisReplay = {
  target: Extract<Target, { kind: "dataset_node" }>;
  operationId: string;
  spec: Step["spec"];
};

const uid = () => crypto.randomUUID();
const finished = (outcome: Outcome | null) => !!outcome && ["completed", "partial", "failed"].includes(outcome.status);

function OperationEditor({
  projectRoot,
  runId,
  models,
  initialSearch = "",
  initialOperation,
  initialTarget,
  replay,
  onClose,
  onRefresh,
  onOpenRun,
  onDedicated,
}: {
  projectRoot: string;
  runId: string;
  initialSearch?: string;
  initialOperation?: string;
  /** null means an explicit selection could not be resolved; never choose a substitute. */
  initialTarget?: AnalysisTarget | null;
  replay?: AnalysisReplay;
  models: ModelChoice[];
  onClose: () => void;
  onRefresh: (finished: Outcome) => void;
  onOpenRun: (runId: string, nodeId: string) => void;
  /** An operation with its own place in the workbench (its `execution.surface`). */
  onDedicated?: (op: Operation, target?: Target) => void | Promise<string | null>;
}) {
  const [sourceRunId] = useState(() => replay?.target.run_id
    ?? (initialTarget === null ? "" : initialTarget && "run_id" in initialTarget ? initialTarget.run_id : runId));
  const [revision, setRevision] = useState(0);
  const { choices, error: targetError } = useTargetChoices(projectRoot, sourceRunId, models, revision);
  const [selected, setSelected] = useState<AnalysisTarget | null | undefined>(replay?.target ?? initialTarget);
  const [steps, setSteps] = useState<Step[]>(() => replay ? [{
    step_id: "saved_analysis", operation_id: replay.operationId, spec: structuredClone(replay.spec),
  }] : []);
  const [research, setResearch] = useState(false);
  const [picking, setPicking] = useState(false);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(initialTarget === null ? "The selected analysis target is unavailable." : "");
  const [requestId, setRequestId] = useState(uid);
  const pending = useRef(false);
  const form = useRef<HTMLFormElement>(null);

  useEffect(() => () => { pending.current = false; }, []);

  const selectedKey = targetKey(selected);
  const selectedIndex = choices?.findIndex(c => targetKey(c.target) === selectedKey) ?? -1;
  const address = selectedIndex >= 0 ? selected : null;
  const { target, columns: dataColumns, loading, error: pageError } = useSelectedTarget(projectRoot, address, revision);
  const identity = JSON.stringify(target);
  const ready = Boolean(choices) && selected !== undefined && (!selected || selectedIndex >= 0) && !loading && !pageError;

  const { operations: listed, modelColumns, available, error: catalogError } = useOperationCatalog(projectRoot, target, ready);
  const operations = useLast(selectedKey, listed) ?? [];
  const columns = useLast(selectedKey, modelColumns ?? dataColumns);
  const problem = error || pageError || catalogError || targetError;

  const invalidate = () => {
    setOutcome(null);
    setError("");
    setRequestId(uid());
  };

  useEffect(() => {
    if (!choices) return;
    if (selected === undefined) {
      setSelected(targetError ? null : choices[0]?.target ?? null);
    } else if (selected && selectedIndex < 0) {
      setOutcome(last => finished(last) ? last : null);
      setRequestId(uid());
      setSelected(null);
      setResearch(false);
      setError(targetError || (replay
        ? "Saved analysis source is unavailable. Select data before starting a new analysis."
        : "The selected analysis target is unavailable. Select data or a model before starting an analysis."));
    }
  }, [choices, selected, selectedIndex, targetError, replay]);

  const pendingOperation = useRef(initialOperation);
  useEffect(() => {
    if (!pendingOperation.current || !available || !target || replay) return;
    const op = operations.find(item => item.id === pendingOperation.current);
    pendingOperation.current = undefined;
    const reason = op && whyNot(op, target);
    if (!op || op.execution.kind !== "workflow" || reason) {
      setError(reason || "This operation is not available on the selected dataset.");
      return;
    }
    setSteps([newStep(op, 0, target, uid().slice(0, 4))]);
  }, [available, operations, replay, target]);

  const chooseTarget = (value: string) => {
    invalidate();
    pendingOperation.current = initialOperation;
    setSteps([]);
    setPicking(false);
    setResearch(false);
    setSelected(value === "" ? null : choices?.[Number(value)]?.target ?? null);
  };
  const chooseMode = (next: boolean) => {
    if (next === research) return;
    invalidate();
    setResearch(next);
  };
  const changeStep = (index: number, step: Step) => {
    invalidate();
    setSteps((old) => old.map((s, i) => (i === index ? step : s)));
  };
  const switchMethod = (stepId: string, operationId: string) => {
    const op = operations.find((item) => item.id === operationId);
    if (!op) return;
    invalidate();
    setSteps((old) => old.map((step, index) => step.step_id === stepId ? withMethod(step, op, index, target, uid().slice(0, 4)) : step));
  };
  const retry = () => {
    if (!target) return;
    const request_id = uid();
    setRequestId(request_id);
    void run(() => execute(projectRoot, { mode: "preview", request_id, target, steps }));
  };
  const removeStep = (index: number) => {
    invalidate();
    setSteps((old) => old.filter((_, i) => i !== index));
  };
  const pick = (op: Operation) => {
    if (op.execution.kind !== "workflow") return void run(async () => {
      if (!onDedicated) throw new Error("Open the project workspace to use this operation.");
      const problem = await onDedicated(op, target);
      if (problem) throw new Error(problem);
    });
    invalidate();
    setSteps((old) => [...old, newStep(op, old.length, target, uid().slice(0, 4))]);
    setPicking(false);
  };

  function submit(confirm = false) {
    if (!target || !available) return;
    if (!research) {
      if (!form.current || !reportForm(form.current)) return;
      const issues = stepIssues(steps, operations);
      if (issues.length) return setError(issues.join("\n"));
    }
    if (confirm && outcome) {
      const { request_id, preview_id, fingerprint } = outcome;
      return run(() => execute(projectRoot, { mode: "confirm", request_id, preview_id, fingerprint }));
    }
    if (!research) {
      return run(() => execute(projectRoot, { mode: "preview", request_id: requestId, target, steps }));
    }
  }

  async function run(action: () => Promise<Outcome | void>) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      const result = await action();
      if (!pending.current || !result) return;
      setOutcome(result);
      if (finished(result)) {
        setRevision((n) => n + 1);
        onRefresh(result);
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  const canResearch = steps.length === 0 && target?.kind === "dataset_node";
  const showPicker = !(canResearch && research) && (steps.length === 0 || picking);
  const groups = (["Data", "Model"] as const).map((kind) => ({
    kind,
    items: (choices ?? []).map((c, index) => ({ c, index })).filter(({ c }) => c.kind === kind),
  }));

  return (
    <section className="manual-panel op-editor" aria-label="Add step operations">
      <header className="op-head">
        <h2>Add step</h2>
        <label className="op-target">
          <span>On</span>
          <select
            aria-label="Analysis target"
            disabled={busy}
            value={selectedIndex >= 0 ? String(selectedIndex) : ""}
            onChange={event => chooseTarget(event.target.value)}
          >
            <option value="">Nothing selected</option>
            {groups.map(({ kind, items }) =>
              items.length ? (
                <optgroup key={kind} label={kind === "Data" ? "Data" : "Models"}>
                  {items.map(({ c, index }) => (
                    <option key={targetKey(c.target)} value={index}>{c.label}</option>
                  ))}
                </optgroup>
              ) : null,
            )}
          </select>
        </label>
        {address && (
          <details className="op-source">
            <summary>Source details</summary>
            <dl>
              {Object.entries(target ?? address).map(([key, value]) => (
                <div key={key}>
                  <dt>{key.replace(/_/g, " ")}</dt>
                  <dd>{String(value)}</dd>
                </div>
              ))}
            </dl>
          </details>
        )}
        <button type="button" className="ws-icon-button op-close" aria-label="Close Add step" title="Close" onClick={onClose} disabled={busy}>
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" aria-hidden="true">
            <path d="M4 4l8 8M12 4l-8 8" />
          </svg>
        </button>
      </header>
      {problem && <p role="alert">{problem}</p>}
      {choices?.length === 0 && <p className="op-note">Import data with New analysis first.</p>}

      {canResearch && (
        <Segmented className="op-mode" role="group" aria-label="Analysis mode">
          <button type="button" disabled={busy} aria-pressed={!research} onClick={() => chooseMode(false)}>Operations</button>
          <button type="button" disabled={busy} aria-pressed={research} onClick={() => chooseMode(true)}>Research</button>
        </Segmented>
      )}
      {canResearch && research && (
        <ResearchIntent key={identity} projectRoot={projectRoot} target={target}
          columns={columns ?? []} models={models} busy={busy} summary={outcome?.research}
          onEdit={invalidate} onPreview={(preview) => {
            setOutcome(null);
            void run(() => preview(requestId));
          }} />
      )}

      {steps.length > 0 && (
        <form
          ref={form}
          className="op-steps"
          noValidate
          onChange={invalidate}
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <fieldset disabled={busy}>
            <legend className="ws-visually-hidden">Steps</legend>
            {steps.map((step, index) => (
              <StepCard
                key={step.step_id}
                step={step}
                index={index}
                steps={steps}
                operations={operations}
                target={target}
                columns={columns}
                onChange={(next) => changeStep(index, next)}
                onRemove={() => removeStep(index)}
              />
            ))}
            <div className="op-bar">
              <button type="button" className="op-secondary" aria-expanded={picking} onClick={() => setPicking(!picking)}>
                {picking ? "Done adding" : "Add a step"}
              </button>
              <span className="op-bar__spacer" />
              <button type="submit" className="op-primary" disabled={!target || !available || busy}>
                Preview analysis
              </button>
            </div>
          </fieldset>
        </form>
      )}

      {outcome && (
        <OutcomeView key={JSON.stringify([projectRoot, outcome.request_id, outcome.revision, outcome.workflow_id])}
          projectRoot={projectRoot} outcome={outcome} operations={operations} busy={busy || !target || !available} onConfirm={() => void submit(true)} onOpenRun={onOpenRun}
          onRetry={steps.length > 0 ? retry : undefined} onUseMethod={steps.length > 0 ? switchMethod : undefined} />
      )}
      {busy && <p className="op-note" role="status">Working…</p>}

      {showPicker && !pageError && !catalogError &&
        (!available ? (
          <p className="op-note ui-wait" role="status">Loading operations…</p>
        ) : (
          <OperationPicker key={initialSearch} operations={operations} target={target} busy={busy} initialSearch={initialSearch} onPick={pick} />
        ))}
    </section>
  );
}

export function OperationsPanel(props: Parameters<typeof OperationEditor>[0]) {
  return <OperationEditor key={JSON.stringify({root: props.projectRoot, target: props.initialTarget, operation: props.initialOperation, replay: props.replay})} {...props} />;
}
