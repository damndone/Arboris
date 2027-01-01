import { useEffect, useMemo, useRef, useState } from "react";
import { fetchDatasetPage, listDatasets } from "../../dataView/dataViewApi";
import { namedAsInGraph } from "../../lineage/runRail/runFormat";
import { useForest } from "../../workbench/ForestContext";
import { catalog, type Target } from "../manualApi";

export type ModelChoice = { runId: string; nodeId: string; label: string };
export type AnalysisTarget = Target | Omit<Extract<Target, { kind: "dataset_node" }>, "artifact_id">;

function numbered<T extends { label: string }>(items: T[]): T[] {
  const totals = new Map<string, number>();
  items.forEach((item) => totals.set(item.label, (totals.get(item.label) ?? 0) + 1));
  const seen = new Map<string, number>();
  return items.map((item) => {
    if ((totals.get(item.label) ?? 0) < 2) return item;
    const n = (seen.get(item.label) ?? 0) + 1;
    seen.set(item.label, n);
    return { ...item, label: `${item.label} (${n})` };
  });
}

export function targetKey(target?: AnalysisTarget | null) {
  return target && "run_id" in target ? JSON.stringify([target.kind, target.run_id, target.node_id]) : "";
}

function useLookup<T>(load: (() => Promise<T>) | undefined) {
  const [result, setResult] = useState<{ load: typeof load; value?: T; error?: string }>();
  useEffect(() => {
    if (!load) return;
    let live = true;
    load().then(value => {
      if (live) setResult({ load, value });
    }, reason => {
      if (live) setResult({ load, error: reason instanceof Error ? reason.message : String(reason) });
    });
    return () => { live = false; };
  }, [load]);
  return result?.load === load ? result : undefined;
}

/** The last value read for this key, so a form keeps its shape while the same source is read again. */
export function useLast<T>(key: string, value: T | undefined): T | undefined {
  const last = useRef<{ key: string; value: T }>();
  if (value !== undefined) last.current = { key, value };
  return last.current?.key === key ? last.current.value : undefined;
}

export function useTargetChoices(root: string, run: string, models: ModelChoice[], revision: number) {
  const index = useLookup(useMemo(() => () => run ? listDatasets(root, run) : Promise.resolve([]), [root, run, revision]));
  const forest = useForest()?.forest;
  const choices = useMemo(() => index && [
    ...numbered(namedAsInGraph(index.value ?? [], run, forest).map(node => ({
      kind: "Data", label: node.label, target: { kind: "dataset_node" as const, run_id: run, node_id: node.node_id },
    }))),
    ...numbered(models.map(model => ({
      kind: "Model", label: model.label, target: { kind: "model_node" as const, run_id: model.runId, node_id: model.nodeId },
    }))),
  ], [forest, index, models, run]);
  return { choices, error: index?.error };
}

export function useSelectedTarget(root: string, selected: AnalysisTarget | null | undefined, revision: number) {
  const page = useLookup(useMemo(() => {
    if (selected?.kind !== "dataset_node") return;
    return async () => {
      const { run_id, node_id } = selected;
      const result = await fetchDatasetPage(root, run_id, node_id, { offset: 0, limit: 1 });
      if (result.run_id !== run_id || result.node_id !== node_id || !result.artifact_id ||
          ("artifact_id" in selected && selected.artifact_id !== result.artifact_id)) {
        throw new Error("The selected dataset has changed. Choose the source again.");
      }
      return { target: { ...selected, artifact_id: result.artifact_id }, columns: result.columns };
    };
  }, [root, selected, revision]));
  if (selected?.kind !== "dataset_node") return { target: selected ?? undefined, columns: undefined, loading: false, error: undefined };
  return { target: page?.value?.target, columns: page?.value?.columns, loading: !page, error: page?.error };
}

export function useOperationCatalog(root: string, target: Target | undefined, ready: boolean) {
  const result = useLookup(useMemo(() => ready ? () => catalog(root, target) : undefined, [root, target, ready]));
  return { operations: result?.value?.operations, modelColumns: result?.value?.model_columns, error: result?.error, available: Boolean(result?.value) };
}
