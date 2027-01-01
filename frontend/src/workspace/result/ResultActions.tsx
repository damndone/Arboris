import { useWorkspaceCommands } from "../workspaceCommands";
import {useForest} from '../../workbench/ForestContext';
import {useState} from 'react';
import {OperationsPanel} from '../../manual/OperationsPanel';
import {useWorkbench} from '../../workbench/WorkbenchStateProvider';

export function ResultActions({projectRoot, runId, modelId, label, onRefresh}: {
  projectRoot: string; runId: string; modelId: string; label: string; onRefresh: () => void;
}) {
  const [search, setSearch] = useState<string | null>(null);
  const {dispatch} = useWorkbench();
  const forest = useForest();
  const dedicated = useWorkspaceCommands()?.dedicated;
  const openView = (view: "table" | "report", owner = runId) => {forest?.setActiveRunId(owner);dispatch.setView(view);};
  return <section aria-label="Next steps" className="ws-result-actions">
    <div className="detail-actions" role="group" aria-label="Next steps">
      <button type="button" className="ws-button" onClick={() => setSearch('postestimation')}>New test</button>
      <button type="button" className="ws-button" onClick={() => setSearch('diagnostics')}>Diagnostics</button>
      <button type="button" className="ws-button" onClick={() => openView('table')}>Add to table</button>
      <button type="button" className="ws-button" onClick={() => openView('report')}>Add to report</button>
    </div>
    {search !== null && <OperationsPanel projectRoot={projectRoot} runId={runId} initialSearch={search}
      models={[{runId, nodeId: `model:${modelId}`, label}]}
      initialTarget={{kind: 'model_node', run_id: runId, node_id: `model:${modelId}`}}
      onClose={() => setSearch(null)} onRefresh={onRefresh}
      onOpenRun={owner => openView('table', owner)}
      onDedicated={dedicated && (async (op, target) => {
        const problem = await dedicated(op, target);
        if (!problem) setSearch(null);
        return problem;
      })}/>}
  </section>;
}
