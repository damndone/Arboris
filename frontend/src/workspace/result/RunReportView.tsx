import { useEffect, useState } from "react";
import { reportUrl } from "../../api";
import { useForest } from "../../workbench/ForestContext";
import { useWorkbench } from "../../workbench/WorkbenchStateProvider";

/** The report a run saved, read where its node is opened. */
export function RunReportView({ projectRoot, runId }: { projectRoot: string; runId: string }) {
  const forest = useForest();
  const { dispatch } = useWorkbench();
  const url = reportUrl(projectRoot, runId);
  const [page, setPage] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const request = new AbortController();
    fetch(url, { signal: request.signal })
      .then((response) => (response.ok ? response.text() : Promise.reject(new Error(String(response.status)))))
      .then((text) => { if (!request.signal.aborted) setPage(text); })
      .catch(() => { if (!request.signal.aborted) setFailed(true); });
    return () => request.abort();
  }, [url]);

  return (
    <div className="run-report">
      <div className="detail-actions">
        <button type="button" className="ws-button" onClick={() => { forest?.setActiveRunId(runId); dispatch.setView("report"); }}>
          Write a report
        </button>
        <a className="ws-button" href={url} target="_blank" rel="noreferrer">Open in new tab</a>
        <a className="ws-button" href={url} download={`${runId}-report.html`}>Download</a>
      </div>
      {failed && <p className="ws-result__note" role="alert">This run has no saved report.</p>}
      {!failed && page === null && <p className="ws-result__note ui-wait" aria-live="polite">Loading the report…</p>}
      {page !== null && <iframe className="run-report__page" srcDoc={page} sandbox="" title="Run report" />}
    </div>
  );
}
