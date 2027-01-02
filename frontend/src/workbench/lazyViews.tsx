import { Component, lazy, Suspense, type ReactNode } from "react";
import type { LlmProviderManagerProps } from "../llm/LlmProviderManager";

const Settings = lazy(() => import("../llm/LlmProviderManager").then(m => ({ default: m.LlmProviderManager })));

export function LlmProviderManager(props: LlmProviderManagerProps) {
  return <LazyView><Settings {...props} /></LazyView>;
}

export class OptionalAgent extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (this.state.failed) return <span role="status">Agent unavailable</span>;
    return <Suspense fallback={null}>{this.props.children}</Suspense>;
  }
}

export const DataView = lazy(() => import("../dataView/DataView").then((m) => ({ default: m.DataView })));
export const TableView = lazy(() => import("./views/TableView").then((m) => ({ default: m.TableView })));
export const PipelineView = lazy(() => import("./views/PipelineView").then((m) => ({ default: m.PipelineView })));
export const ReportView = lazy(() => import("../report/ReportView").then((m) => ({ default: m.ReportView })));
export const ComparePlansView = lazy(() =>
  import("../notebook/ComparePlansView").then((m) => ({ default: m.ComparePlansView })),
);

export function ViewLoading() {
  return (
    <div className="wb-view-loading ui-wait" role="status" aria-live="polite">
      Loading…
    </div>
  );
}

export function LazyView({ children }: { children: ReactNode }) {
  return <Suspense fallback={<ViewLoading />}>{children}</Suspense>;
}
