
import { ResultTableExport } from "../../workspace/result/ResultTableExport";
import { hasSurveyDesign } from "../../format/inference";
import { CrossRunTable } from "../../workspace/result/CrossRunTable";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { useLineage } from "../../lineage/LineageContext";
import { useForest } from "../ForestContext";
import { useProjectRootOptional } from "../ProjectRootContext";
import { fetchArtifactJson, fetchRunArtifacts, fetchRunDetail, waitForRunTerminal, isRunPublished } from "../../api";
import type { ArtifactGroup, ArtifactItem, ModelResult, RunDetail } from "../../api";
import { DEFAULT_SIGNIFICANCE_LEVELS } from "../../report/RegressionTable";
import type { SignificanceLevels } from "../../report/RegressionTable";
import { FamilyEvidence, type FamilyModelResult } from "../../report/FamilyEvidence";
import { ArmaGarchChartGallery } from "../../runResult/ArmaGarchChartGallery";
import { ARMA_GARCH_CHART_IDS, useArmaGarchCharts } from "../../runResult/useArmaGarchCharts";
import { DatasetExportPanel } from "./DatasetExportPanel";
import { RawFiles } from "./RawFiles";
import { SectionNav } from "./SectionNav";
import { ResultSection, useFirst } from "./ResultSection";
import { StatisticalEvidenceTable } from "./StatisticalEvidence";
import { StatisticalExplorationTable } from "./StatisticalExplorationTable";
import { resolveTableRunScope } from "./tableRunScope";
import { RunVersionPicker, runModelName } from "../RunVersionPicker";
import { PredictionResearchEvidenceCard } from "../../runResult/PredictionResearchEvidenceCard";
import { EngineProvenanceNotice, MethodNotices, parseEngineProvenance } from "../../runResult/EngineProvenanceNotice";
import { shortRunId } from "../../lineage/runRail/runFormat";
import { type StatisticalEvidencePacket, normalizeSignificanceLevels, normalizeTableOne, normalizeStatisticalEvidence, tableViewExtensions, variableLabelsForTable } from "./tableViewData";
import { SignificanceControls, TableOnePreview, PostEstimationResultTable, CoefficientTable, RegressionTablePreview } from "./TableViewTables";
import { FigureCard } from "./TableViewFigures";

export function TableView({ projectRoot: projectRootProp }: { projectRoot?: string }) {
  const { model } = useLineage();
  const forest = useForest();
  const [searchParams] = useSearchParams();
  const contextProjectRoot = useProjectRootOptional();
  const projectRoot = projectRootProp ?? contextProjectRoot ?? searchParams.get("project_root") ?? "";
  const runIds = useMemo(
    () =>
      resolveTableRunScope({
        forest: forest?.forest ?? null,
        activeRunId: forest?.activeRunId ?? null,
        selectedKey: null,
        fallbackRunId: forest?.activeRunId ?? model.runId,
      }),
    [forest, model.runId],
  );
  const modelRunIds = forest ? runIds.filter((id) => runModelName(forest.forest, id)) : runIds;
  const activeRunId = forest?.activeRunId || runIds[0];
  const unindexed = activeRunId && !runIds.includes(activeRunId);

  const [exportingData, setExportingData] = useState(false);

  return (
    <div data-testid="view-table" data-view="table" className="wb-tables">
      {activeRunId ? (
        <RunResultsPanel
          key={JSON.stringify([projectRoot, activeRunId])}
          pending={unindexed ? forest?.refetch : null}
          runId={activeRunId}
          projectRoot={projectRoot}
          scopeSize={1}
          bar={(
            <RunVersionPicker
              forest={forest?.forest}
              runIds={unindexed ? [activeRunId, ...runIds] : runIds}
              activeRunId={activeRunId}
              label="Run results"
              subject="results"
              testId="table-view-run-picker"
              onPick={(runId) => forest?.setActiveRunId(runId)}
            >
              <div className="wb-tables__export" role="group" aria-label="Export">
                <ResultTableExport key={`${projectRoot}:${activeRunId}`} projectRoot={projectRoot} runId={activeRunId} />
                {projectRoot && (
                  <button type="button" aria-expanded={exportingData} onClick={() => setExportingData(!exportingData)}>Export dataset…</button>
                )}
              </div>
            </RunVersionPicker>
          )}
          lead={exportingData && projectRoot && (
            <DatasetExportPanel key={`export:${activeRunId}`} projectRoot={projectRoot} runId={activeRunId} onClose={() => setExportingData(false)} />
          )}
          compare={modelRunIds.length > 1 && (
            <CrossRunTable id="tables-compare" key={projectRoot} projectRoot={projectRoot} runIds={modelRunIds} nameOf={(id) => runModelName(forest?.forest, id)} />
          )}
        />
      ) : null}
    </div>
  );
}

function RunResultsPanel({
  runId,
  projectRoot,
  pending,
  scopeSize,
  bar,
  lead,
  compare,
}: {
  runId: string;
  projectRoot: string;
  pending: (() => void) | undefined | null;
  scopeSize: number;
  bar: ReactNode;
  lead: ReactNode;
  compare: ReactNode;
}) {
  const initialPending = useRef(pending);
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [artifacts, setArtifacts] = useState<ArtifactItem[]>([]);
  const [explorations, setExplorations] = useState<Array<{ item: ArtifactItem; payload: unknown }>>([]);
  const [artifactGroups, setArtifactGroups] = useState<ArtifactGroup[] | undefined>(undefined);
  const [statisticalEvidence, setStatisticalEvidence] = useState<StatisticalEvidencePacket | null>(null);
  const [significanceLevels, setSignificanceLevels] = useState<SignificanceLevels>(
    DEFAULT_SIGNIFICANCE_LEVELS,
  );
  const scroller = useRef<HTMLDivElement | null>(null);
  const leading = Boolean(lead);
  useEffect(() => {
    if (leading && scroller.current) scroller.current.scrollTop = 0;
  }, [leading]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const armaGarchCharts = useArmaGarchCharts(
    projectRoot,
    artifactGroups === undefined ? null : runId,
    artifactGroups,
  );

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    setArtifactGroups(undefined);
    setExplorations([]);
    setStatisticalEvidence(null);
    setSignificanceLevels(DEFAULT_SIGNIFICANCE_LEVELS);
    const waiting = new AbortController();
    const refresh = initialPending.current;
    const load = async () => {
      if (refresh === null) return Promise.all([fetchRunDetail(projectRoot, runId), fetchRunArtifacts(projectRoot, runId)]);
      const result = await waitForRunTerminal(projectRoot, runId, { signal: waiting.signal });
      if (cancelled || !isRunPublished(result.status)) throw new Error("This run has no published results.");
      refresh?.();
      return [result, await fetchRunArtifacts(projectRoot, runId)] as const;
    };
    load()
      .then(async ([d, a]) => {
        const explorationItems = a.groups
          .filter((group) => group.artifact_type === "statistical_exploration")
          .flatMap((group) => group.items);
        const statisticalEvidenceItem = a.groups
          .filter((group) => group.artifact_type === "statistical_test")
          .flatMap((group) => group.items)
          .find((item) => item.artifact_id === "statistical_tests_evidence");
        const explorationResults = (await Promise.all(
          explorationItems.map(async (item) => {
            try {
              return { item, payload: await fetchArtifactJson(projectRoot, runId, item.artifact_id) };
            } catch {
              return null;
            }
          }),
        )).filter((entry): entry is { item: ArtifactItem; payload: unknown } => entry !== null);
        const artifactEvidence = statisticalEvidenceItem
          ? await fetchArtifactJson(projectRoot, runId, statisticalEvidenceItem.artifact_id)
            .then(normalizeStatisticalEvidence)
            .catch(() => null)
          : null;
        if (cancelled) return;
        setDetail(d);
        setArtifactGroups(a.groups);
        setArtifacts(a.groups.flatMap((g) => g.items));
        setExplorations(explorationResults);
        const extensions = tableViewExtensions(d);
        setSignificanceLevels(normalizeSignificanceLevels(extensions.significance_levels));
        setStatisticalEvidence(
          normalizeStatisticalEvidence(extensions.statistical_evidence) ?? artifactEvidence,
        );
      })
      .catch((e: unknown) => {
        if (!cancelled) setError(e instanceof Error ? e.message : String(e));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
      waiting.abort();
    };
  }, [runId, projectRoot]);

  const models = detail?.model_results ?? [];
  const actions = [...new Set(detail?.errors?.issues?.flatMap(issue =>
    issue.is_user_action_required && issue.message?.trim() ? [issue.message.trim()] : [],
  ))];
  const familyModels = models.filter((model) =>
    ["ordinal_logit", "multinomial_logit", "survival_cox", "quantile_regression"]
      .includes(model.model_type ?? ""),
  );
  const familyEvidenceModels = familyModels.length > 0
    ? familyModels
    : detail?.model_family_evidence && typeof detail.model_family_evidence.model_type === "string"
      ? [detail.model_family_evidence as unknown as ModelResult]
      : [];
  const extensions = tableViewExtensions(detail);
  const variableLabels = variableLabelsForTable(detail);
  const tableOne = normalizeTableOne(extensions.table_1);
  const postEstimation = detail?.post_estimation_results ?? [];
  const figures = artifacts.filter((a) => a.artifact_type === "figure");
  const files = artifacts.filter((a) => a.artifact_type !== "figure" && a.artifact_type !== "inference_kernel");
  const firstFigures = useFirst(figures, 6);
  const chartArtifactIds = new Set<string>(Object.values(ARMA_GARCH_CHART_IDS));
  const hasArmaGarchChartArtifacts = artifacts.some((artifact) =>
    chartArtifactIds.has(artifact.artifact_id),
  );
  const isEmpty =
    !loading &&
    !error &&
    models.length === 0 &&
    tableOne.length === 0 &&
    statisticalEvidence === null &&
    explorations.length === 0 &&
    figures.length === 0 &&
    files.length === 0;
  if (isEmpty && scopeSize > 1) return null;

  const engines = models.filter((entry) => parseEngineProvenance(entry.engine_provenance));
  const engineDiffers = engines.some((entry) => {
    const engine = parseEngineProvenance(entry.engine_provenance);
    return engine !== null && engine.requested !== engine.used;
  });
  const ready = !loading && !error;
  const sections = [
    { id: "tables-estimates", label: "Estimates", shown: ready && models.length > 0 },
    { id: "tables-compare", label: "Compare", shown: Boolean(compare) },
    { id: "tables-descriptives", label: "Descriptives", shown: ready && tableOne.length > 0 },
    { id: "tables-tests", label: "Tests", shown: ready && Boolean(statisticalEvidence?.results.length) },
    { id: "tables-family", label: "Model evidence", shown: ready && familyEvidenceModels.length > 0 },
    { id: "tables-post", label: "Post-estimation", shown: ready && postEstimation.length > 0 },
    { id: "tables-exploration", label: "Exploration", shown: ready && explorations.length > 0 },
    { id: "tables-figures", label: "Figures", shown: ready && figures.length > 0 },
    { id: "tables-series", label: "Time series", shown: ready && hasArmaGarchChartArtifacts },
    { id: "tables-files", label: "Raw files", shown: ready && files.length > 0 },
  ].filter((section) => section.shown);

  return (
    <>
      <div className="wb-tables__bar">
        {bar}
        <SectionNav key={runId} sections={sections} scroller={scroller}>
          <span className="wb-tables__run" data-testid="table-view-run-header" title={runId}>run {shortRunId(runId)}</span>
        </SectionNav>
      </div>
      <div ref={scroller} className="wb-tables__scroll">
      <div className="wb-tables__content" data-run-id={runId}>
        {lead}
        {ready && actions.length > 0 && (
          <div className="wb-tables__actions" role="status" aria-label="Settings to review">
            {actions.map(message => <div key={message}>{message}</div>)}
          </div>
        )}
        <PredictionResearchEvidenceCard evidence={detail?.prediction_evidence} />
        {loading && <div data-testid="table-view-loading" className="rs-card rs-empty ui-wait">Loading results…</div>}
        {error && <div data-testid="table-view-error" role="alert" className="rs-card rs-empty">Failed to load results: {error}</div>}

        {ready && models.length > 0 && (
          <ResultSection
            id="tables-estimates"
            testId={models.length > 1 ? "table-view-regression" : "table-view-coefficients"}
            title={models.length > 1 ? "Regression table" : "Coefficients"}
            actions={models.length > 1 && (
              <SignificanceControls
                levels={significanceLevels}
                onChange={(marker, value) => setSignificanceLevels((current) => ({ ...current, [marker]: value }))}
              />
            )}
          >
            <MethodNotices models={models} />
            {models.length > 1
              ? <RegressionTablePreview models={models} significanceLevels={significanceLevels} variableLabels={variableLabels} />
              : <CoefficientTable model={models[0]} termLabels={variableLabels} />}
            {engines.length > 0 && (
              <details className="rs-engine" open={engineDiffers || undefined}>
                <summary>Estimation engine</summary>
                {engines.map((entry) => <EngineProvenanceNotice key={entry.model_id} modelId={entry.model_id} value={entry.engine_provenance} />)}
              </details>
            )}
          </ResultSection>
        )}

        {compare && <div hidden={loading}>{compare}</div>}

        {ready && <TableOnePreview id="tables-descriptives" rows={tableOne} unweighted={models.some(hasSurveyDesign)} />}
        {ready && statisticalEvidence && <StatisticalEvidenceTable key={runId} id="tables-tests" packet={statisticalEvidence} />}

        {ready && familyEvidenceModels.length > 0 && (
          <ResultSection id="tables-family" title="Model evidence">
            <div className="rs-part__body">
              <FamilyEvidence modelResults={familyEvidenceModels as unknown as FamilyModelResult[]}
                runId={runId} summary={detail?.family_evidence} />
            </div>
          </ResultSection>
        )}

        {ready && postEstimation.length > 0 && (
          <ResultSection id="tables-post" testId="table-view-post-estimation" title="Post-estimation">
            {postEstimation.map((entry) => <PostEstimationResultTable key={entry.artifact_id} entry={entry} />)}
          </ResultSection>
        )}

        {ready && <StatisticalExplorationTable id="tables-exploration" explorations={explorations} />}

        {ready && figures.length > 0 && (
          <ResultSection id="tables-figures" testId="table-view-figures" title="Figures" count={figures.length}>
            <div className="rs-figures">
              {firstFigures.shown.map((f) => <FigureCard key={f.artifact_id} item={f} projectRoot={projectRoot} runId={runId} />)}
            </div>
            {firstFigures.more}
          </ResultSection>
        )}

        {ready && hasArmaGarchChartArtifacts && (
          <ResultSection id="tables-series" testId="table-view-time-series-charts" title="Time-series charts">
            <div className="wb-result-artifact-scroll" data-testid="table-view-time-series-scroll" tabIndex={0} aria-label="Time-series chart scroll region">
              <div className="wb-result-artifact-scroll__content">
                <ArmaGarchChartGallery charts={armaGarchCharts} />
              </div>
            </div>
          </ResultSection>
        )}

        {ready && <RawFiles id="tables-files" items={files} projectRoot={projectRoot} runId={runId} />}

        {isEmpty && (
          <div data-testid="table-view-empty" className="rs-card rs-empty">
            This run produced no model results or artifacts yet.
          </div>
        )}
      </div>
      </div>
    </>
  );
}
