import { useEffect, useId, useState } from "react";
import { researchCapabilities, type ResearchMethod } from "./manualApi";
import { SchemaField } from "./SchemaFields";
import { initialValue, validateValue, type JsonSchema } from "./schemaModel";

export type Goal = {
  key: string;
  method: ResearchMethod & { schema: JsonSchema };
  bindings: unknown;
  inputs: string[];
};

function numberedModels({ method, bindings }: Goal): [string, number][] {
  const roles = method.requirements?.model_roles;
  if (!Array.isArray(roles) || !bindings || typeof bindings !== "object") return [];
  return Object.entries(bindings).filter((pair): pair is [string, number] =>
    roles.includes(pair[0]) && Number.isInteger(pair[1]));
}

export function composeIntent(goals: Goal[]) {
  const issues = goals.flatMap(({ method, bindings }, i) =>
    validateValue(method.schema, bindings, method.schema, `Goal ${i + 1}`));
  if (issues.length) throw new Error(issues.join("\n"));
  return {
    design: "compose",
    goals: goals.map(({ method, bindings, inputs }, i) => {
      const from = inputs.map((key) => goals.findIndex((goal) => goal.key === key) + 1);
      if (from.some((n) => n < 1 || n > i)) throw new Error(`Choose an earlier input for goal ${i + 1}.`);
      return { capability: method.id, bindings, ...(from.length ? { from } : {}) };
    }),
  };
}

export function GoalFields({ goals, columns, onChange }: {
  goals: Goal[];
  columns: string[];
  onChange: (next: Goal[]) => void;
}) {
  return goals.map((goal, i) => {
    const requirements = goal.method.requirements;
    const update = (patch: Partial<Goal>) => onChange(goals.map((g) => g === goal ? { ...g, ...patch } : g));
    const consumer = goals.findIndex((g) => g.inputs.includes(goal.key)
      || numberedModels(g).some(([, n]) => n === i + 1));
    const remove = () => onChange(goals.filter((g) => g !== goal).map((g) => {
      const shifted = numberedModels(g).filter(([, n]) => n > i + 1);
      if (!shifted.length) return g;
      const bindings = Object.assign({}, g.bindings, Object.fromEntries(shifted.map(([k, n]) => [k, n - 1])));
      return { ...g, bindings };
    }));
    return (
      <article className="op-step research-goal" key={goal.key}>
        <header className="op-step__head">
          <span className="op-step__n">{i + 1}</span>
          <div className="op-step__what">
            <h3>{goal.method.title}</h3>
            {goal.method.summary && <p>{goal.method.summary}</p>}
            {Array.isArray(requirements?.model_families) && (
              <p>Compatible models · {requirements.model_families.join(", ")}</p>
            )}
            {Array.isArray(requirements?.model_covariances) && (
              <p>Required covariance · {requirements.model_covariances.join(", ")}</p>
            )}
            {requirements?.input_check === "deferred" && <p>Data checks run at execution.</p>}
            {requirements?.input_check === "native_size_limit" && <p>Preview checks the input size.</p>}
            {typeof requirements?.required_module === "string" && <p>Required module · {requirements.required_module}</p>}
            {typeof requirements?.max_rows === "number" && typeof requirements.max_source_columns === "number" && (
              <p>Source limit · {requirements.max_rows} rows and {requirements.max_source_columns} columns
                {requirements.numeric_bindings === true && " · Numeric inputs required"}</p>
            )}
            {consumer >= 0 && <small>Used by goal {consumer + 1}</small>}
          </div>
          <button type="button" disabled={consumer >= 0} aria-label={`Remove goal ${i + 1}`}
            onClick={remove}>Remove</button>
        </header>
        <SchemaField label={`Goal ${i + 1}`} schema={goal.method.schema} value={goal.bindings}
          columns={columns} flat onChange={(bindings) => update({ bindings })} />
        {i > 0 && (
          <details className="op-step__chain">
            <summary>Use earlier goals</summary>
            {goals.slice(0, i).map(({ key, method }, j) => (
              <label key={key}>
                <input type="checkbox" checked={goal.inputs.includes(key)}
                  onChange={(event) => update({ inputs: event.target.checked
                    ? [...goal.inputs, key] : goal.inputs.filter((k) => k !== key) })} />
                {j + 1}. {method.title}
              </label>
            ))}
          </details>
        )}
      </article>
    );
  });
}

const composable = ({ route }: Pick<ResearchMethod, "route">) => route === "workflow" || route === "model";
const pageSize = 20;

export function MethodPicker({ projectRoot, onAdd }: { projectRoot: string; onAdd: (goal: Goal) => void }) {
  const listId = useId();
  const [request, setRequest] = useState({ query: "", offset: 0, capability: "" });
  const { query, offset, capability } = request;
  const [page, setPage] = useState<Awaited<ReturnType<typeof researchCapabilities>>>();
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    setError("");
    if (!capability) setPage(undefined);
    const timer = setTimeout(async () => {
      try {
        const data = await researchCapabilities(projectRoot, capability ? { capability } : { query, offset });
        if (!live) return;
        if (!capability) return setPage(data);
        const [item] = data.items;
        if (data.items.length !== 1 || item.id !== capability || !composable(item) || !item.schema) {
          throw new Error(item?.reason ?? "The selected method is unavailable. Choose another method.");
        }
        const method = { ...item, schema: item.schema as JsonSchema };
        onAdd({ key: crypto.randomUUID(), method, bindings: initialValue(method.schema), inputs: [] });
      } catch (reason) {
        if (live) setError(reason instanceof Error ? reason.message : String(reason));
      }
    }, query && !capability ? 150 : 0);
    return () => { live = false; clearTimeout(timer); };
  }, [projectRoot, request, onAdd]);

  const search = (query: string, offset = 0) => setRequest({ query, offset, capability: "" });
  return (
    <div className="op-list research-methods">
      <label className="manual-field">Search methods
        <input type="search" value={query} onChange={(event) => search(event.target.value)} />
      </label>
      {error ? <p role="alert">{error} <button type="button" onClick={() => setRequest({ ...request })}>Retry</button></p>
        : (!page || capability) && <p role="status">Loading…</p>}
      {page && (
        <>
          {page.total > pageSize && (
            <div className="manual-actions">
              <button type="button" disabled={!offset} onClick={() => search(query, offset - pageSize)}>Previous</button>
              <span>{offset + 1}–{offset + page.items.length} of {page.total}</span>
              <button type="button" disabled={offset + pageSize >= page.total}
                onClick={() => search(query, offset + pageSize)}>Next</button>
            </div>
          )}
          {!page.items.length && <p role="status">No matching methods.</p>}
          <ul key={offset}>
            {page.items.map((item) => (
              <li key={item.id}>
                <button type="button" className="op-row" aria-label={item.title} aria-describedby={listId + item.id}
                  disabled={!composable(item)} onClick={() => setRequest({ ...request, capability: item.id })}>
                  <span className="op-row__title">{item.title}</span>
                  <span id={listId + item.id} className="op-row__blurb">
                    {item.reason || (composable(item) ? item.id : "Not available as a research goal.")}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
