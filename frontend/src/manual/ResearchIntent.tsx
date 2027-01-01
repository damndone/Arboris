import { useCallback, useEffect, useState } from "react";
import { composeIntent, GoalFields, MethodPicker, type Goal } from "./ResearchGoals";
import {
  loadResearchPreview, previewResearch, researchIntents,
  type Outcome, type ResearchDesign, type ResearchSummary, type Target,
} from "./manualApi";
import type { ModelChoice } from "./operations/targets";
import { SchemaField } from "./SchemaFields";
import { caption, initialValue, reportForm, validateValue, type JsonSchema } from "./schemaModel";

type Props = {
  projectRoot: string;
  target: Extract<Target, { kind: "dataset_node" }>;
  columns: string[];
  models: ModelChoice[];
  busy: boolean;
  summary?: ResearchSummary;
  onEdit: () => void;
  onPreview: (preview: (requestId: string) => Promise<Outcome>) => void;
};

export function ResearchIntent({ projectRoot, target, columns, models, busy, summary, onEdit, onPreview }: Props) {
  const [designs, setDesigns] = useState<ResearchDesign[]>([]);
  const [catalogError, setCatalogError] = useState("");
  const [design, setDesign] = useState<ResearchDesign>();
  const [intent, setIntent] = useState<Record<string, unknown>>({});
  const [review, setReview] = useState(false);
  const [externalId, setExternalId] = useState("");
  const [goals, setGoals] = useState<Goal[]>([]);
  const [adding, setAdding] = useState(false);
  const composing = !review && intent.design === "compose";
  const picking = composing && (adding || !goals.length);
  const addGoal = useCallback((goal: Goal) => {
    setGoals((current) => [...current, goal]);
    setAdding(false);
  }, []);

  useEffect(() => {
    let live = true;
    researchIntents(projectRoot)
      .then(({ intents }) => {
        if (!live) return;
        setDesigns(intents);
        if (!intents.length) setCatalogError("No preset designs available.");
      })
      .catch((error) => live && setCatalogError(String(error)));
    return () => { live = false; };
  }, [projectRoot]);

  async function preview(id: string) {
    const request_id = review ? externalId.trim() : id;
    if (!review && design) {
      const issues = validateValue(design.schema, intent, design.schema, "Research");
      if (issues.length) throw new Error(issues.join("\n"));
    }
    const result = review
      ? await loadResearchPreview(projectRoot, request_id)
      : await previewResearch(projectRoot, { request_id, target, intent: composing ? composeIntent(goals) : intent });
    const source = result.target;
    if (source.run_id !== target.run_id || source.node_ref !== target.node_id || source.artifact_id !== target.artifact_id) {
      throw new Error("This preview uses a different dataset. Select its source and load it again.");
    }
    if (result.request_id !== request_id || !result.research?.intent || !result.research.assumptions) {
      throw new Error("A matching research preview with assumptions is required.");
    }
    const resolved = result.research.intent;
    if (composing || resolved.design === "compose") {
      const entries = resolved.goals;
      if (resolved.design !== "compose" || !Array.isArray(entries) || !entries.length
        || (composing && entries.length !== goals.length)
        || entries.some((goal, i) => !goal || typeof goal.capability !== "string"
          || (composing && goals[i].method.id !== goal.capability)
          || !goal.bindings || typeof goal.bindings !== "object" || Array.isArray(goal.bindings)
          || (goal.from !== undefined && !Array.isArray(goal.from)))) {
        throw new Error("The research goals do not match this preview. Request a new preview.");
      }
    }
    return result;
  }

  return (
    <>
      <form className="op-steps" noValidate onSubmit={(event) => {
        event.preventDefault();
        if (!reportForm(event.currentTarget)) return;
        if (!picking && (review || design || composing)) onPreview(preview);
      }} onChange={onEdit}>
        <fieldset disabled={busy}>
          <legend className="ws-visually-hidden">Research</legend>
          <div className="research-header">
            {review ? (
              <label className="manual-field">
                MCP request ID
                <input required value={externalId} onChange={(event) => setExternalId(event.target.value)} />
              </label>
            ) : (
              <label className="manual-field">
                Research design
                <select required value={composing ? "compose" : design?.id ?? ""} onChange={(event) => {
                  const next = designs.find((entry) => entry.id === event.target.value);
                  setDesign(next);
                  setIntent(next ? initialValue(next.schema) as Record<string, unknown> : { design: event.target.value });
                  setGoals([]);
                  setAdding(false);
                }}>
                  <option value="" disabled>{designs.length || catalogError ? "Choose a design…" : "Loading designs…"}</option>
                  <option value="compose">Compose analysis</option>
                  {designs.map((option) => <option key={option.id} value={option.id}>{option.title}</option>)}
                </select>
              </label>
            )}
            <button type="button" className="op-secondary" onClick={() => { onEdit(); setReview(!review); }}>
              {review ? "Choose design" : "Review MCP preview"}
            </button>
          </div>
          {!review && !composing && catalogError && <p role="alert">{catalogError}</p>}
          {composing && (
            <>
              <GoalFields goals={goals} columns={columns} onChange={(next) => { onEdit(); setGoals(next); }} />
              {picking && <MethodPicker projectRoot={projectRoot} onAdd={addGoal} />}
              {!!goals.length && (
                <div className="research-header">
                  <button type="button" className="op-secondary" onClick={() => { onEdit(); setAdding(!adding); }}>
                    {adding ? "Cancel" : "Add goal"}
                  </button>
                  {!adding && <button type="submit" className="op-primary">Preview analysis</button>}
                </div>
              )}
            </>
          )}
          {!review && design && (
            <div className="research-fields" key={design.id}>
              {Object.entries(design.schema.properties ?? {}).map(([name, field]) => {
                if (field.const !== undefined) return null;
                const required = design.schema.required?.includes(name);
                const label = caption(name, field);
                const update = (value: unknown) => {
                  onEdit();
                  const next = { ...intent, [name]: value };
                  if (!required && value === undefined) delete next[name];
                  setIntent(next);
                };
                if (field["x-model"] || (field["x-column"] && field.type === "string")) {
                  const options = field["x-model"]
                    ? models.filter((m) => m.runId === target.run_id).map((m) => ({ id: m.nodeId, title: m.label }))
                    : columns.map((id) => ({ id, title: id }));
                  return (
                    <label key={name} className="manual-field">
                      {label}{required && " *"}
                      <select aria-label={label} required={required} value={String(intent[name] ?? "")}
                        onChange={(event) => update(event.target.value)}>
                        <option value="">{options.length ? "Choose…" : "None available"}</option>
                        {options.map((option) => <option key={option.id} value={option.id}>{option.title}</option>)}
                      </select>
                    </label>
                  );
                }
                if (field.anyOf?.length && field.anyOf.every(({ type }) => type === "string" || type === "number")) {
                  return <LevelField key={name} choices={field.anyOf} label={label} required={required}
                    value={intent[name]} onChange={update} />;
                }
                return (
                  <SchemaField key={name} schema={field} label={label} required={required} value={intent[name]}
                    columns={field["x-column"] ? columns : undefined} onChange={update} />
                );
              })}
            </div>
          )}
          {(review || design) && (
            <button type="submit" className="op-primary" disabled={review && !externalId.trim()}>
              {review ? "Load preview" : "Preview analysis"}
            </button>
          )}
        </fieldset>
      </form>
      {summary && <ResearchReview summary={summary} designs={designs} />}
    </>
  );
}

function LevelField({ choices, label, required, value, onChange }: {
  choices: JsonSchema[];
  label: string;
  required?: boolean;
  value: unknown;
  onChange: (value: unknown) => void;
}) {
  const [index, setIndex] = useState(() => Math.max(0, choices.findIndex((choice) => choice.type === typeof value)));
  return (
    <div className="research-level">
      <SchemaField key={index} schema={choices[index]} label={label} required={required} value={value}
        onChange={(next) => onChange(next === "" ? undefined : next)} />
      <select aria-label={`${label} value type`} value={index} onChange={(event) => {
        setIndex(Number(event.target.value));
        onChange(undefined);
      }}>
        {choices.map(({ type, title }, i) => (
          <option key={i} value={i}>{title ?? (type === "string" ? "Text" : "Number")}</option>
        ))}
      </select>
    </div>
  );
}

function ResearchReview({ summary, designs }: { summary: ResearchSummary; designs: ResearchDesign[] }) {
  const design = designs.find((entry) => entry.id === summary.intent.design);
  return (
    <section className="op-outcome" aria-label="Research details">
      <h3 className="op-outcome__status">{summary.intent.design === "compose" ? "Research goals" : design?.title ?? String(summary.intent.design)}</h3>
      <dl className="research-values">
        {Object.entries(summary.intent).filter(([name]) => name !== "design").map(([name, value]) => (
          <div key={name}>
            <dt>{caption(name, design?.schema.properties?.[name] ?? {})}</dt>
            <dd>{name === "goals" && Array.isArray(value) ? (
              <ol>
                {value.map((goal, i) => (
                  <li key={i}>
                    {goal.capability}
                    {goal.from?.length > 0 && <span> · From {goal.from.join(", ")}</span>}
                    {Object.entries(goal.bindings).map(([key, setting]) => (
                      <div key={key}>{caption(key, {})} {JSON.stringify(setting)}</div>
                    ))}
                  </li>
                ))}
              </ol>
            ) : JSON.stringify(value)}</dd>
          </div>
        ))}
      </dl>
      {summary.assumptions.length > 0 && (
        <>
          <h3 className="op-outcome__status">Assumptions</h3>
          <ul className="op-outcome__effects">
            {summary.assumptions.map((text, i) => <li key={i}>{text}</li>)}
          </ul>
        </>
      )}
      {!!summary.results?.length && (
        <>
          <h3 className="op-outcome__status">Results</h3>
          <dl className="research-values">
            {summary.results.map(({ label, value, refs }, i) => (
              <div key={i}>
                <dt>{label}</dt>
                <dd>{value}
                  {refs.length > 0 && <details><summary>Evidence</summary>{refs.map((ref) => <div key={ref}>{ref}</div>)}</details>}
                </dd>
              </div>
            ))}
          </dl>
        </>
      )}
    </section>
  );
}
