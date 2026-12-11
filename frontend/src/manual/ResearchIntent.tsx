import { useEffect, useState } from "react";
import {
  loadResearchPreview, previewResearch, researchIntents,
  type Outcome, type ResearchDesign, type ResearchSummary, type Target,
} from "./manualApi";
import type { ModelChoice } from "./operations/targets";
import { caption, SchemaField } from "./SchemaFields";
import { initialValue, validateValue, type JsonSchema } from "./schemaModel";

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

  useEffect(() => {
    let live = true;
    researchIntents(projectRoot)
      .then(({ intents }) => {
        if (!live) return;
        setDesigns(intents);
        if (!intents.length) setCatalogError("No research designs available.");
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
      : await previewResearch(projectRoot, { request_id, target, intent });
    const source = result.target;
    if (source.run_id !== target.run_id || source.node_ref !== target.node_id || source.artifact_id !== target.artifact_id) {
      throw new Error("This preview uses a different dataset. Select its source and load it again.");
    }
    if (result.request_id !== request_id || !result.research?.intent || !result.research.assumptions) {
      throw new Error("A matching research preview with assumptions is required.");
    }
    return result;
  }

  return (
    <>
      <form className="op-steps" onSubmit={(event) => {
        event.preventDefault();
        onPreview(preview);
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
                <select required value={design?.id ?? ""} disabled={!designs.length} onChange={(event) => {
                  const next = designs.find((entry) => entry.id === event.target.value);
                  setDesign(next);
                  setIntent(next ? initialValue(next.schema) as Record<string, unknown> : {});
                }}>
                  <option value="" disabled>{designs.length || catalogError ? "Choose a design…" : "Loading designs…"}</option>
                  {designs.map((option) => <option key={option.id} value={option.id}>{option.title}</option>)}
                </select>
              </label>
            )}
            <button type="button" className="op-secondary" onClick={() => { onEdit(); setReview(!review); }}>
              {review ? "Choose design" : "Review MCP preview"}
            </button>
          </div>
          {!review && catalogError && <p role="alert">{catalogError}</p>}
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
      <h3 className="op-outcome__status">{design?.title ?? String(summary.intent.design)}</h3>
      <dl className="research-values">
        {Object.entries(summary.intent).filter(([name]) => name !== "design").map(([name, value]) => (
          <div key={name}>
            <dt>{caption(name, design?.schema.properties?.[name] ?? {})}</dt>
            <dd>{JSON.stringify(value)}</dd>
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
