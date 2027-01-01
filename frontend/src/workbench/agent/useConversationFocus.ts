import { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { ForestViewModel } from "../../lineage/api/graphViewTypes";
import { ownerRunOf } from "../../lineage/runRail/runFormat";
import { resolveFocus, type FocusRef } from "./focus";

type Selection = { projectRoot: string; runId: string; selectedKey: string | null };
type Binding = Selection & { view: string; focus: FocusRef | null; retained?: boolean };

function matches(binding: Selection | null, selection: Selection) {
  return binding?.projectRoot === selection.projectRoot && binding.runId === selection.runId
    && binding.selectedKey === selection.selectedKey;
}

export function useConversationFocus({
  projectRoot, runId, selectedKey, declared, view, keepConversation, forest,
}: Selection & {
  view: string;
  declared: FocusRef | null;
  keepConversation: boolean;
  forest: ForestViewModel | null;
}) {
  const selection = { projectRoot, runId, selectedKey };
  const [chosen, setChosen] = useState<Binding | null>(null);
  const previous = useRef<Binding | null>(null);
  const manual = matches(chosen, selection) ? chosen : null;
  const held = keepConversation && matches(previous.current, selection) && (previous.current?.retained || previous.current?.view !== view)
    ? previous.current : null;
  const binding = manual ?? held;
  const focus = binding ? binding.focus : declared;

  useLayoutEffect(() => {
    if (chosen && !manual) setChosen(null);
    previous.current = { projectRoot, runId, selectedKey, focus, view, retained: Boolean(held) };
  }, [projectRoot, runId, selectedKey, focus, view, chosen, manual, held]);

  const options = useMemo(() => {
    if (!forest) return [];
    const entries: Array<{ key: string; label: string; focus: FocusRef }> = [
      { key: "project", label: "Whole project", focus: { kind: "project", id: projectRoot } },
    ];
    if (declared && declared.kind !== "node" && declared.kind !== "project") {
      const page = resolveFocus(declared, { projectRoot, activeRunId: runId, forest });
      entries.push({ key: "page", label: page.label, focus: declared });
    }
    for (const node of forest.nodes) {
      if (!node.runs?.length || !node.nodeKey || node.isDraft) continue;
      const owner = ownerRunOf(node.runs, forest.heads, runId);
      if (!owner) continue;
      const step: FocusRef = { kind: "node", id: node.nodeKey, runId: owner };
      entries.push({ key: "node:" + node.nodeKey,
        label: resolveFocus(step, { projectRoot, activeRunId: runId, forest }).label, focus: step });
    }
    return entries;
  }, [forest, projectRoot, runId, declared]);
  const choose = useCallback((key: string) => {
    const option = options.find(entry => entry.key === key);
    if (!option) return;
    setChosen({ projectRoot, runId, selectedKey, view, focus: option.focus });
  }, [options, projectRoot, runId, selectedKey, view]);
  const clear = useCallback(() => { setChosen(null); previous.current = null; }, []);
  return useMemo(() => ({ focus, options, choose, clear }), [focus, options, choose, clear]);
}
