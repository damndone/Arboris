import { useEffect, useMemo, useState } from "react";
import {
  createGenesisDraft,
  executePipelineDraft,
  fetchArmaGarchTransformPreflight,
  getPipelineDraft,
  listPipelineDrafts,
  patchDraftNode,
  patchPipelineDraftParams,
  previewFile,
  uploadDataset,
  validatePipelineDraft,
  type DraftExecutionResult,
  type DraftValidationResult,
  type ArmaGarchTransformPreflight,
  type FilePreview,
  type PipelineDraftNode,
  type PipelineDraftResponse,
  type PipelineDraftV1,
} from "../../api";
import { DATA_FILE_ACCEPT, hasTypedColumns, tableLabel } from "../../dataFiles";
import { execute, type Outcome } from "../../manual/manualApi";
import { useCapabilities } from "../../capabilities/useCapabilities";
import { InfoHint } from "../../theme/InfoHint";
import { ModelTypeSelect } from "../../runForm/ModelTypeSelect";
import {CountModelControls, isCountModelType, buildCountModelOptions,
  countModelValidationError, emptyCountOptions, type CountModelOptions} from "../../runForm/CountModelControls";
import { ImputationControls } from "../../runForm/ImputationControls";
import { PanelControls } from "../../runForm/PanelControls";
import { LmmControls, type LmmControlValue } from "../../runForm/LmmControls";
import {
  SurveyDesignControls,
  emptySurveyDesign,
  hasSurveyDesign,
  savedSurveyDesign,
  surveyDesignApplies,
  type SurveyDesignValue,
} from "../../runForm/SurveyDesignControls";
import {
  AnovaControls,
  emptyAnovaOptions,
  toAnovaModelOptions,
  type AnovaOptionsValue,
} from "../../runForm/AnovaControls";
import { PredictionControls } from "../../runForm/PredictionControls";
import { FocalSelect } from "../../runForm/FocalSelect";
import { IVControls, type IVRoleValue } from "../../runForm/IVControls";
import { DIDControls, didRolesComplete, type DIDRoleValue } from "../../runForm/DIDControls";
import { CSControls, type CSValue } from "../../runForm/CSControls";
import { DCDHControls, type DCDHValue } from "../../runForm/DCDHControls";
import { ColumnRolePicker } from "../../runForm/ColumnRolePicker";
import { CovarianceSelect, covarianceChoices, covarianceDefault } from "../../runForm/CovarianceSelect";
import {
  ArmaGarchControls,
  armaGarchValidationErrors,
  armaGarchValueFromModelOptions,
  buildArmaGarchModelOptions,
  createDefaultArmaGarchValue,
  type ArmaGarchControlValue,
} from "../../runForm/ArmaGarchControls";
import {
  V186ModelControls,
  defaultV186ModelOptions,
  isV186ModelType,
  normalizeV186ModelOptions,
  type V186ModelOptionsByType,
} from "../../runForm/V186ModelControls";
import {
  ServerOwnedModelOptions,
  isServerOwnedObjectComplete,
  type ServerOwnedObjectControl,
  type ServerOwnedSchemaProperty,
} from "./ServerOwnedModelOptions";
import type { Capabilities } from "../../capabilities/types";
import type { Schema } from "../../apiTypes";
import { formatCount } from "../../format/numbers";

type BusyState =
  | "resume"
  | "file"
  | "table"
  | "model"
  | "validate"
  | "execute"
  | null;

function revealAlert(alert: HTMLDivElement | null) {
  alert?.scrollIntoView?.({ block: "nearest" });
}

export interface GenesisWizardProps {
  projectRoot: string;
  onDataReady?: (runId: string) => void;
  onDraftUpdated?: (response: PipelineDraftResponse) => void;
  onDraftValidated?: (draftId: string, validation: DraftValidationResult) => void;
  onDraftExecuting?: (draftId: string) => void;
  onDraftFailed?: (draftId: string) => void;
  onDraftExecuted?: (result: DraftExecutionResult, draftId: string) => void;
  /** Why the run started from this form produced no model. */
  runFailure?: string | null;
}

function parseColumns(value: string): string[] {
  return value
    .split(",")
    .map((part) => part.trim())
    .filter((part) => part !== "");
}

function previewColumns(preview: FilePreview | null): string[] {
  return preview?.columns.map((column) => column.name) ?? [];
}

function findNode<T extends PipelineDraftNode["node_type"]>(
  draft: PipelineDraftV1 | null,
  nodeType: T,
): Extract<PipelineDraftNode, { node_type: T }> | null {
  return (
    draft?.graph.nodes.find((node) => node.node_type === nodeType) as
      | Extract<PipelineDraftNode, { node_type: T }>
      | undefined
  ) ?? null;
}

function isGenesisDraft(draft: PipelineDraftV1): boolean {
  return draft.created_from?.source_type === "genesis";
}

function firstString(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function stringList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

function firstNumber(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return null;
}

/** A server control whose embedded `schema` (declared as JSON Schema) is read
 *  as the object form the Genesis editor renders. */
type GenesisServerControl = Omit<Schema<"EditableControlSpec">, "schema"> & {
  schema?: {
    type: "object";
    required?: string[];
    properties?: Record<string, ServerOwnedSchemaProperty>;
    additionalProperties?: boolean;
  };
};

function serverControls(node: PipelineDraftNode | null): GenesisServerControl[] {
  if (!node || node.node_type !== "model" || !Array.isArray(node.editable_schema)) {
    return [];
  }
  return node.editable_schema.filter(
    (item) => Boolean(item && typeof item === "object" && typeof item.key === "string"),
  ) as GenesisServerControl[];
}

function capabilityEntry(capabilities: Capabilities | null | undefined, modelType: string) {
  return capabilities?.model_types?.find((entry) => entry.key === modelType);
}

function predictorsAreRequired(
  capabilities: Capabilities | null | undefined,
  modelType: string,
): boolean {
  return capabilityEntry(capabilities, modelType)?.params?.find((param) => param.key === "x")?.required !== false;
}

function takesSuggestedPredictors(
  capabilities: Capabilities | null | undefined,
  modelType: string,
): boolean {
  return !capabilityEntry(capabilities, modelType)?.requires?.some((role) => role.startsWith("treatment_"));
}

function capabilityUsesObjectOnlyInput(
  capabilities: Capabilities | null | undefined,
  modelType: string,
): boolean {
  const params = capabilityEntry(capabilities, modelType)?.params ?? [];
  return (
    params.some((param) => param.key === "model_options") &&
    !params.some((param) => param.key === "y" || param.key === "x")
  );
}

function schemaUsesObjectOnlyInput(controls: GenesisServerControl[]): boolean {
  return (
    controls.some((control) => control.key === "model_options" && control.kind === "object") &&
    !controls.some((control) => control.key === "y" || control.key === "x")
  );
}

function hasSpecializedModelOptionsEditor(modelType: string): boolean {
  return modelType === "time_series.arma_garch" || modelType === "anova";
}

export function GenesisWizard({
  projectRoot,
  onDataReady,
  onDraftUpdated,
  onDraftValidated,
  onDraftExecuting,
  onDraftFailed,
  onDraftExecuted,
  runFailure = null,
}: GenesisWizardProps) {
  const { data: capabilities } = useCapabilities();
  const [busy, setBusy] = useState<BusyState>(null);
  const [error, setError] = useState<string | null>(null);
  const [resumeCandidate, setResumeCandidate] =
    useState<PipelineDraftResponse | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<FilePreview | null>(null);
  const [draft, setDraft] = useState<PipelineDraftV1 | null>(null);
  const [draftHash, setDraftHash] = useState("");
  const [review, setReview] = useState<Outcome | null>(null);
  const [sheetName, setSheetName] = useState("");
  const [transpose, setTranspose] = useState(false);
  const [tableConfigured, setTableConfigured] = useState(false);
  const [modelConfigured, setModelConfigured] = useState(false);
  const [modelType, setModelType] = useState("auto");
  const [countOptions,setCountOptions]=useState<CountModelOptions>(emptyCountOptions);
  const [serverModelSchemaId, setServerModelSchemaId] = useState("");
  const [serverModelControls, setServerModelControls] = useState<GenesisServerControl[]>([]);
  const [serverModelOptions, setServerModelOptions] = useState<Record<string, unknown>>({});
  const [imputationMethod, setImputationMethod] = useState<string | null>(null);
  const [entityCol, setEntityCol] = useState("");
  const [timeCol, setTimeCol] = useState("");
  const [covariance, setCovariance] = useState("");
  const [estimationEngine, setEstimationEngine] = useState("reference");
  const [lmmValue, setLmmValue] = useState<LmmControlValue>({
    subject_id: "",
    time: "",
    group: "",
    fit_method: "reml",
    random_slope: true,
  });
  const [armaGarchValue, setArmaGarchValue] = useState<ArmaGarchControlValue>(
    createDefaultArmaGarchValue,
  );
  const [v186ModelOptionsByType, setV186ModelOptionsByType] =
    useState<V186ModelOptionsByType>({});
  const [invalidOptions, setInvalidOptions] = useState(false);
  const [armaGarchPreflight, setArmaGarchPreflight] =
    useState<ArmaGarchTransformPreflight | null>(null);
  const [armaGarchPreflightError, setArmaGarchPreflightError] =
    useState<string | null>(null);
  const [ivRole, setIvRole] = useState<IVRoleValue>({
    endog: [],
    instruments: [],
  });
  const [didRole, setDidRole] = useState<DIDRoleValue>({
    mode: "cohort",
    entity: "",
    time: "",
    cohort: "",
    treat: "",
    post: "",
    status: "",
  });
  const [csValue, setCsValue] = useState<CSValue>({
    controlGroup: "never",
    estMethod: "dr",
    basePeriod: "varying",
    anticipation: 0,
    clusterVar: "",
    honestDid: false,
  });
  const [dcdhValue, setDcdhValue] = useState<DCDHValue>({
    entity: "",
    time: "",
    treatmentPath: "",
    clusterVar: "",
  });
  const [predictionEnabled, setPredictionEnabled] = useState(false);
  const [predictionModelType, setPredictionModelType] = useState("");
  const [predictionCvFolds, setPredictionCvFolds] = useState(5);
  const [predictionSampling, setPredictionSampling] = useState("");
  const [predictionDataStructure, setPredictionDataStructure] = useState("unknown");
  const [predictionEntityColumn, setPredictionEntityColumn] = useState("");
  const [predictionGroupColumn, setPredictionGroupColumn] = useState("");
  const [predictionTimeColumn, setPredictionTimeColumn] = useState("");
  const [predictionFinalHoldoutFraction, setPredictionFinalHoldoutFraction] = useState(0.2);
  const [predictionShuffle, setPredictionShuffle] = useState(true);
  const [frequencyWeight, setFrequencyWeight] = useState("");
  const [analysisWeight, setAnalysisWeight] = useState("");
  const [samplingWeight, setSamplingWeight] = useState("");
  const [surveyDesign, setSurveyDesign] = useState<SurveyDesignValue>(emptySurveyDesign);
  const [anovaOptions, setAnovaOptions] = useState<AnovaOptionsValue>(emptyAnovaOptions);
  const [y, setY] = useState("");
  const [x, setX] = useState("");
  const [focal, setFocal] = useState<string[]>([]);
  const [validation, setValidation] = useState<DraftValidationResult | null>(null);

  const estimationEngineControl = capabilities?.model_types
    ?.find((entry) => entry.key === modelType)?.params
    ?.find((control) => control.key === "estimation_engine");
  const estimationEngineOptions = estimationEngineControl?.options ?? [];

  const xColumns = useMemo(() => parseColumns(x), [x]);
  const columnNames = useMemo(() => {
    const fromPreview = previewColumns(preview);
    if (fromPreview.length > 0) return fromPreview;
    return findNode(draft, "table")?.columns ?? [];
  }, [draft, preview]);

  const serverModelOptionsControl = serverModelControls.find(
    (control) => control.key === "model_options" && control.kind === "object",
  );
  const familyParams = capabilityEntry(capabilities, modelType)?.params;
  const clusterField = familyParams?.find(param => param.role === "cluster");
  const designAvailable = surveyDesignApplies(capabilities?.survey_design, modelType);
  const designSelected = hasSurveyDesign(surveyDesign) && designAvailable;
  const hiddenDesign = !designAvailable && hasSurveyDesign(surveyDesign);
  const varianceConflict = designSelected && Boolean(covariance);
  const activeCovariance = designSelected ? "" : covariance || (estimationEngine === "v2" ? "robust" : covarianceDefault(capabilities, modelType));
  // Auto selects a family at execution; concrete families own their controls.
  const supportsCovariance = modelType === "auto" || familyParams === undefined ||
    familyParams.some((param) => param.key === "covariance");
  const needsPredictors = predictorsAreRequired(capabilities, modelType);
  const usesDidRoles = modelType === "did" || modelType === "cs_did" || modelType === "sa_did";
  const isRecipeModel =
    capabilityUsesObjectOnlyInput(capabilities, modelType) ||
    (findNode(draft, "model")?.model_type === modelType && schemaUsesObjectOnlyInput(serverModelControls));
  const weights = {
    frequency_weight: frequencyWeight,
    analysis_weight: analysisWeight,
    sampling_weight: samplingWeight,
  };
  const excludedSettings = isRecipeModel ? Object.entries({
    ...weights,
    imputation: imputationMethod,
    prediction_model_type: predictionEnabled && (predictionModelType || "enabled"),
  }).filter(([, value]) => value) : [];
  const usesGenericRecipeEditor =
    isRecipeModel && !hasSpecializedModelOptionsEditor(modelType);

  useEffect(() => {
    let cancelled = false;
    listPipelineDrafts(projectRoot)
      .then(async (summaries) => {
        const open = summaries.find(
          (summary) =>
            summary.status !== "executed" &&
            !summary.source_node_hash &&
            !summary.source_op_node_id,
        );
        if (!open) return;
        const response = await getPipelineDraft(projectRoot, open.draft_id);
        if (!cancelled && isGenesisDraft(response.draft)) {
          setResumeCandidate(response);
        }
      })
      .catch(() => {
        /* resume is best-effort */
      });
    return () => {
      cancelled = true;
    };
  }, [projectRoot]);

  function applyPreview(nextPreview: FilePreview, overwriteModel = true) {
    setPreview(nextPreview);
    setSheetName(nextPreview.selectedSheet);
    if (overwriteModel) {
      setY(nextPreview.suggestedY ?? "");
      setX(takesSuggestedPredictors(capabilities, modelType) ? nextPreview.suggestedX.join(", ") : "");
      setFocal([]);
    }
  }

  function adoptDraft(response: PipelineDraftResponse, part: "all" | "table" | "schema" = "all") {
    setReview(null);
    setDraft(response.draft);
    setDraftHash(response.draft_hash);
    onDraftUpdated?.(response);
    const source = findNode(response.draft, "input.upload");
    const table = findNode(response.draft, "table");
    const model = findNode(response.draft, "model");
    const tableParams = table?.params ?? {};
    const modelParams = model?.params ?? {};
    const nextServerControls = serverControls(model);
    if (nextServerControls.length > 0) setServerModelControls(nextServerControls);
    if (model?.schema_id) setServerModelSchemaId(model.schema_id);
    setSheetName(
      (current) =>
        firstString(tableParams.sheet_name) || current || source?.sheet_names[0] || "",
    );
    setTranspose(Boolean(tableParams.transpose));
    setTableConfigured(table?.status === "configured");
    setModelConfigured(part === "all" && model?.status === "configured");
    if (part === "table") return;
    const savedModelOptions = modelParams.model_options;
    if (
      savedModelOptions &&
      typeof savedModelOptions === "object" &&
      !Array.isArray(savedModelOptions)
    ) {
      setServerModelOptions(savedModelOptions as Record<string, unknown>);
    }
    if (part === "schema") return;
    const savedType = firstString(modelParams.model_type) || model?.model_type || "";
    setModelType((current) => savedType || current);
    const nextY = firstString(modelParams.y);
    if (nextY) setY(nextY);
    const modelX = stringList(modelParams.x);
    const modelFocal = stringList(modelParams.focal_x);
    if (modelFocal.length > 0) setFocal(modelFocal);

    // B2 (2026-07-08): saved model params must round-trip into the FULL form
    // state, not just y/x/focal. Otherwise resuming a structural draft
    // (IV/DID/CS/SA/dCDH/panel/prediction) and pressing "Save model" rebuilds
    // params from pristine role state and silently strips the saved roles.
    const savedCovariance = firstString(modelParams.covariance);
    setEstimationEngine(firstString(modelParams.estimation_engine) || "reference");
    if (savedCovariance) setCovariance(savedCovariance);
    if (savedType === "linear_mixed_effects") {
      const savedOptions = savedModelOptions;
      if (savedOptions && typeof savedOptions === "object" && !Array.isArray(savedOptions)) {
        const options = savedOptions as Record<string, unknown>;
        setLmmValue((current) => ({
          subject_id: firstString(options.subject_id) || current.subject_id,
          time: firstString(options.time) || current.time,
          group: firstString(options.group) || current.group,
          fit_method:
            options.fit_method === "ml" || options.fit_method === "reml"
              ? options.fit_method
              : current.fit_method,
          random_slope:
            typeof options.random_slope === "boolean"
              ? options.random_slope
              : current.random_slope,
        }));
      }
    }
    if (savedType === "time_series.arma_garch") {
      const savedOptions = savedModelOptions;
      if (savedOptions && typeof savedOptions === "object" && !Array.isArray(savedOptions)) {
        setArmaGarchValue((current) =>
          armaGarchValueFromModelOptions(savedOptions as Record<string, unknown>, current),
        );
      }
    }
    if (isCountModelType(savedType) && savedModelOptions && typeof savedModelOptions === "object") {
      const options=savedModelOptions as Record<string,unknown>;
      setCountOptions({dispersion:options.dispersion === "constant" ? "constant" : "mean",
        fixed:typeof options.alpha === "number",alpha:typeof options.alpha === "number" ? String(options.alpha) : ""});
    }
    if (isV186ModelType(savedType)) {
      setV186ModelOptionsByType((current) => ({
        ...current,
        [savedType]: normalizeV186ModelOptions(savedType, savedModelOptions),
      }));
    }
    const savedImputation = firstString(modelParams.imputation);
    if (savedImputation) {
      try {
        const parsed: unknown = JSON.parse(savedImputation);
        const method =
          parsed && typeof parsed === "object"
            ? firstString((parsed as Record<string, unknown>).method)
            : "";
        if (method) setImputationMethod(method);
      } catch {
        /* malformed imputation payload — leave the control untouched */
      }
    }
    const savedEntity = firstString(modelParams.entity_col);
    const savedTime = firstString(modelParams.time_col);
    const ivEndog = stringList(modelParams.iv_endog);
    const ivInstruments = stringList(modelParams.iv_instruments);
    if (ivEndog.length > 0 || ivInstruments.length > 0) {
      setIvRole({ endog: ivEndog, instruments: ivInstruments });
    }
    // The saved `x` is the exog remainder; the IV picker UI expects endog and
    // instruments back inside X so their role chips render.
    const uiX =
      savedType === "iv_2sls"
        ? [
            ...modelX,
            ...ivEndog.filter((col) => !modelX.includes(col)),
            ...ivInstruments.filter((col) => !modelX.includes(col)),
          ]
        : modelX;
    if (uiX.length > 0) setX(uiX.join(", "));
    if (savedType === "did" || savedType === "cs_did" || savedType === "sa_did") {
      setDidRole((current) => ({
        mode:
          (firstString(modelParams.did_mode) as DIDRoleValue["mode"]) ||
          current.mode,
        entity: savedEntity || current.entity,
        time: savedTime || current.time,
        cohort:
          firstString(modelParams.cohort_col)
          || firstString(modelParams.did_cohort_col)
          || current.cohort,
        treat: firstString(modelParams.did_treat_col) || current.treat,
        post: firstString(modelParams.did_post_col) || current.post,
        status: firstString(modelParams.did_status_col) || current.status,
      }));
    } else if (savedType === "dcdh") {
      setDcdhValue((current) => ({
        entity: savedEntity || current.entity,
        time: savedTime || current.time,
        treatmentPath:
          firstString(modelParams.treatment_path_col)
          || firstString(modelParams.did_treatment_path)
          || current.treatmentPath,
        clusterVar: firstString(modelParams.cs_cluster_var) || current.clusterVar,
      }));
    } else {
      if (savedEntity) setEntityCol(savedEntity);
      if (savedTime) setTimeCol(savedTime);
    }
    if (savedType === "cs_did" || savedType === "sa_did") {
      setCsValue((current) => ({
        controlGroup:
          (firstString(modelParams.cs_control_group) as CSValue["controlGroup"]) ||
          current.controlGroup,
        estMethod:
          (firstString(modelParams.cs_est_method) as CSValue["estMethod"]) ||
          current.estMethod,
        basePeriod:
          (firstString(modelParams.cs_base_period) as CSValue["basePeriod"]) ||
          current.basePeriod,
        anticipation:
          firstNumber(modelParams.cs_anticipation) ?? current.anticipation,
        clusterVar: firstString(modelParams.cs_cluster_var) || current.clusterVar,
        honestDid: modelParams.honest_did === true ? true : current.honestDid,
      }));
    }
    const savedPredictionType = firstString(modelParams.prediction_model_type);
    if (savedPredictionType) {
      setPredictionEnabled(true);
      setPredictionModelType(savedPredictionType);
      const savedFolds = firstNumber(modelParams.prediction_cv_folds);
      if (savedFolds !== null) setPredictionCvFolds(savedFolds);
      const savedSampling = firstString(modelParams.prediction_sampling_method);
      if (savedSampling) setPredictionSampling(savedSampling);
      const savedStructure = firstString(modelParams.prediction_data_structure);
      if (savedStructure) setPredictionDataStructure(savedStructure);
      const savedGroup = firstString(modelParams.prediction_group_column);
      if (savedGroup) setPredictionGroupColumn(savedGroup);
      const savedEntity = firstString(modelParams.prediction_entity_column);
      if (savedEntity) setPredictionEntityColumn(savedEntity);
      const savedTime = firstString(modelParams.prediction_time_column);
      if (savedTime) setPredictionTimeColumn(savedTime);
      const savedHoldout = firstNumber(modelParams.prediction_final_holdout_fraction);
      if (savedHoldout !== null) setPredictionFinalHoldoutFraction(savedHoldout);
      if (typeof modelParams.prediction_shuffle === "boolean") {
        setPredictionShuffle(modelParams.prediction_shuffle);
      }
    }
    setFrequencyWeight(firstString(modelParams.frequency_weight));
    setAnalysisWeight(firstString(modelParams.analysis_weight));
    setSamplingWeight(firstString(modelParams.sampling_weight));
    if (Object.keys(modelParams).some(key => key.startsWith("survey_"))) {
      setSurveyDesign(savedSurveyDesign(modelParams));
    }
  }

  async function handleFileChange(nextFile: File | null) {
    setInvalidOptions(false);
    setFile(nextFile);
    setPreview(null);
    setDraft(null);
    setDraftHash("");
    setTableConfigured(false);
    setModelConfigured(false);
    setValidation(null);
    setError(null);
    setSurveyDesign(emptySurveyDesign());
    if (!nextFile) return;
    setBusy("file");
    try {
      const nextPreview = await previewFile(nextFile, undefined, undefined, projectRoot);
      applyPreview(nextPreview);
      const upload = await uploadDataset(projectRoot, nextFile);
      const created = await createGenesisDraft(projectRoot, {
        upload_sha256: upload.sha256,
        filename: upload.filename,
        sheet_names: nextPreview.sheetNames,
        columns: previewColumns(nextPreview),
      });
      adoptDraft(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create the genesis draft");
    } finally {
      setBusy(null);
    }
  }

  async function handleResume() {
    if (!resumeCandidate) return;
    setBusy("resume");
    setError(null);
    try {
      adoptDraft(resumeCandidate);
    } finally {
      setBusy(null);
    }
  }

  useEffect(() => {
    if (modelType !== "time_series.arma_garch" || !preview) return;
    const suggestedTime =
      preview.columns.find((column) => column.suggestedRole === "time")?.name
      ?? preview.columns.find((column) => column.dtype === "datetime")?.name
      ?? "";
    const suggestedValue =
      preview.columns.find(
        (column) => column.name === preview.suggestedY && column.dtype === "numeric",
      )?.name
      ?? preview.columns.find(
        (column) => column.dtype === "numeric" && column.name !== suggestedTime,
      )?.name
      ?? "";
    setArmaGarchValue((current) => ({
      ...current,
      timeColumn: current.timeColumn || suggestedTime,
      valueColumn: current.valueColumn || suggestedValue,
    }));
  }, [modelType, preview]);

  useEffect(() => {
    if (
      modelType !== "time_series.arma_garch"
      || !file
      || !armaGarchValue.timeColumn
      || !armaGarchValue.valueColumn
    ) {
      setArmaGarchPreflight(null);
      setArmaGarchPreflightError(null);
      return;
    }
    let cancelled = false;
    setArmaGarchPreflight(null);
    setArmaGarchPreflightError(null);
    fetchArmaGarchTransformPreflight(projectRoot, file, {
      timeColumn: armaGarchValue.timeColumn,
      valueColumn: armaGarchValue.valueColumn,
      timeIndexSemantics: armaGarchValue.timeIndexSemantics,
      missingValuePolicy: armaGarchValue.missingValuePolicy,
      sheetName,
      transpose,
    }).then((result) => {
      if (!cancelled) setArmaGarchPreflight(result);
    }).catch((err: unknown) => {
      if (!cancelled) {
        setArmaGarchPreflightError(
          err instanceof Error ? err.message : "Full-data transform profile failed",
        );
      }
    });
    return () => {
      cancelled = true;
    };
  }, [
    armaGarchValue.missingValuePolicy,
    armaGarchValue.timeColumn,
    armaGarchValue.timeIndexSemantics,
    armaGarchValue.valueColumn,
    file,
    modelType,
    projectRoot,
    sheetName,
    transpose,
  ]);

  const source = findNode(draft, "input.upload");
  const savedTable = findNode(draft, "table");
  const tableSaved = savedTable?.status === "configured" && Boolean(savedTable.columns?.length) &&
    !savedTable.params.transpose && (savedTable.params.sheet_name ?? "") === sheetName;

  async function openData() {
    if (!onDataReady || !source || transpose || busy) return;
    const columns = tableSaved ? savedTable.columns : await saveTable();
    if (!columns?.length) return;
    setBusy("table");
    setError(null);
    try {
      const { filename, sha256 } = source.upload;
      const response = await execute(projectRoot, review ? {
        mode: "confirm", request_id: review.request_id, preview_id: review.preview_id, fingerprint: review.fingerprint,
      } : {
        mode: "preview", request_id: crypto.randomUUID(),
        target: { kind: "upload", filename, upload_sha256: sha256, sheet_names: sheetName ? [sheetName] : [] },
        steps: [{ step_id: "missing", operation_id: "statistical.explore",
          spec: { operation: "misstable", selected_columns: columns } }],
      });
      if (response.target.upload_sha256 !== sha256 || response.target.filename !== filename ||
          (response.target.sheet_name ?? "") !== sheetName) throw new Error("The uploaded table has changed. Review it again.");
      if (!review && response.status === "awaiting_confirmation") return setReview(response);
      if (review && response.status === "completed" && response.target.run_id === review.target.run_id &&
          typeof response.target.run_id === "string") return onDataReady(response.target.run_id);
      throw new Error(String(response.error?.message ?? "Could not open the saved table."));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setBusy(null);
    }
  }

  async function saveTable() {
    if (!draft) return;
    setBusy("table");
    setError(null);
    try {
      let nextPreview = preview;
      if (file) {
        nextPreview = await previewFile(file, sheetName || undefined, transpose, projectRoot);
        applyPreview(nextPreview, false);
      }
      const columns =
        previewColumns(nextPreview).length > 0
          ? previewColumns(nextPreview)
          : columnNames;
      const response = await patchDraftNode(projectRoot, draft.draft_id, "table_1", {
        // CSV sources have no worksheet name.  Keep that fact explicit rather
        // than forcing users to choose a meaningless value before they can
        // continue the genesis flow.
        params: { sheet_name: sheetName || undefined, transpose },
        columns,
      });
      setValidation(null);
      adoptDraft(response, "table");
      return findNode(response.draft, "table")?.columns;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save the table configuration");
    } finally {
      setBusy(null);
    }
  }

  function modelParams(): Record<string, unknown> {
    const isIV = modelType === "iv_2sls";
    const isDID = modelType === "did";
    const isCsDid = modelType === "cs_did";
    const isSaDid = modelType === "sa_did";
    const isDcdh = modelType === "dcdh";
    const usesCsParams = isCsDid || isSaDid;
    const didRoleCols = usesDidRoles
      ? [
          didRole.entity,
          didRole.time,
          didRole.cohort,
          didRole.treat,
          didRole.post,
          didRole.status,
        ].filter((col) => col !== "")
      : [];
    const dcdhRoleCols = isDcdh
      ? [dcdhValue.entity, dcdhValue.time, dcdhValue.treatmentPath].filter(
          (col) => col !== "",
        )
      : [];
    const exogColumns = isIV
      ? xColumns.filter(
          (col) =>
            !ivRole.endog.includes(col) && !ivRole.instruments.includes(col),
        )
      : usesDidRoles
        ? xColumns.filter((col) => !didRoleCols.includes(col))
          : isDcdh
            ? xColumns.filter((col) => !dcdhRoleCols.includes(col))
            : xColumns;
    const params: Record<string, unknown> = { model_type: modelType };
    if (!isRecipeModel) {
      params.y = y.trim();
      params.x = exogColumns;
    }
    if (!isRecipeModel && imputationMethod) {
      params.imputation = JSON.stringify({ method: imputationMethod });
    }
    if (!isRecipeModel && !isDID && !usesCsParams && !isDcdh && supportsCovariance && activeCovariance) {
      const choices = covarianceChoices(capabilities, modelType);
      if (!choices.some(option => option.key === activeCovariance)) {
        throw new Error("Choose a supported covariance for this model.");
      }
      params.covariance = activeCovariance;
      if (activeCovariance === "clustered" && clusterField) {
        if (!columnNames.includes(entityCol)) throw new Error("Choose a cluster variable.");
        params[clusterField.key] = entityCol;
      }
    }
    if (!isRecipeModel && modelType === "panel_ols") {
      if (entityCol) params.entity_col = entityCol;
      if (timeCol) params.time_col = timeCol;
    }
    if (!isRecipeModel && modelType === "linear_mixed_effects") {
      params.model_options = lmmValue;
    }
    if (isCountModelType(modelType)) {
      params.model_options=buildCountModelOptions(modelType,countOptions);
    }
    if (modelType === "time_series.arma_garch") {
      const sourceFilename = file?.name
        ?? findNode(draft, "input.upload")?.upload.filename
        ?? "dataset";
      params.model_options = buildArmaGarchModelOptions(
        armaGarchValue,
        `upload:${sourceFilename}`,
        false,
      );
    }
    if (usesGenericRecipeEditor) {
      params.model_options = serverModelOptions;
    }
    if (!isRecipeModel && isV186ModelType(modelType)) {
      params.model_options =
        v186ModelOptionsByType[modelType] ?? defaultV186ModelOptions(modelType);
    }
    if (!isRecipeModel && isIV) {
      if (ivRole.endog.length > 0) params.iv_endog = ivRole.endog;
      if (ivRole.instruments.length > 0) params.iv_instruments = ivRole.instruments;
    }
    if (!isRecipeModel && estimationEngineOptions.length) {
      if (estimationEngine !== "reference") {
        params.estimation_engine = estimationEngine;
      } else if (findNode(draft, "model")?.params.estimation_engine !== undefined) {
        // Draft edits merge keys: explicitly selecting reference must clear a
        // saved fast choice. A first default save keeps its original payload.
        params.estimation_engine = "reference";
      }
    }
    if (!isRecipeModel && usesDidRoles) {
      if (didRole.entity) params.entity_col = didRole.entity;
      if (didRole.time) params.time_col = didRole.time;
      params.did_mode = didRole.mode;
      if (didRole.cohort) {
        params[isCsDid || isSaDid ? "cohort_col" : "did_cohort_col"] = didRole.cohort;
      }
      if (didRole.treat) params.did_treat_col = didRole.treat;
      if (didRole.post) params.did_post_col = didRole.post;
      if (didRole.status) params.did_status_col = didRole.status;
    }
    if (!isRecipeModel && usesCsParams) {
      params.cs_control_group = csValue.controlGroup;
      params.cs_est_method = csValue.estMethod;
      params.cs_base_period = csValue.basePeriod;
      params.cs_anticipation = csValue.anticipation;
      if (csValue.clusterVar) params.cs_cluster_var = csValue.clusterVar;
      if (csValue.honestDid) params.honest_did = true;
    }
    if (!isRecipeModel && isDcdh) {
      if (dcdhValue.entity) params.entity_col = dcdhValue.entity;
      if (dcdhValue.time) params.time_col = dcdhValue.time;
      if (dcdhValue.treatmentPath) params.treatment_path_col = dcdhValue.treatmentPath;
      if (dcdhValue.clusterVar) params.cs_cluster_var = dcdhValue.clusterVar;
    }
    if (!isRecipeModel && predictionEnabled) {
      if (predictionModelType) params.prediction_model_type = predictionModelType;
      params.prediction_cv_folds = predictionCvFolds;
      if (predictionSampling) params.prediction_sampling_method = predictionSampling;
      params.prediction_data_structure = predictionDataStructure;
      if (predictionDataStructure === "panel") params.prediction_entity_column = predictionEntityColumn;
      if (predictionDataStructure === "grouped") params.prediction_group_column = predictionGroupColumn;
      if (predictionDataStructure === "panel" || predictionDataStructure === "temporal") {
        params.prediction_time_column = predictionTimeColumn;
      }
      params.prediction_final_holdout_fraction = predictionFinalHoldoutFraction;
      params.prediction_shuffle = predictionShuffle;
    }
    if (!isRecipeModel) {
      const saved = findNode(draft, "model");
      for (const [key, value] of Object.entries(weights)) {
        if (value || (saved?.model_type === modelType && saved.params[key])) params[key] = value;
      }
    }
    if (!isRecipeModel && !isIV && !usesDidRoles && !isDcdh && focal.length > 0) {
      params.focal_x = focal.filter((col) => exogColumns.includes(col));
    }
    // Sent only when a design was actually declared: the backend keys its
    // refusal of a sampling weight on whether one is present, so an empty
    // field must not read as a declaration.
    if (!isRecipeModel && designSelected) {
      for (const [key, value] of Object.entries(surveyDesign)) {
        if (value.length) params[key] = value;
      }
    }
    if (modelType === "anova") {
      params.model_options = JSON.stringify(toAnovaModelOptions(anovaOptions));
    }
    return params;
  }

  async function handleModelTypeChange(nextType: string) {
    const currentModel = findNode(draft, "model");
    const currentType =
      firstString(currentModel?.params.model_type) || currentModel?.model_type || "auto";
    if (nextType !== modelType) {
      setInvalidOptions(false);
      setEntityCol("");
      const suggestion = preview?.suggestedX.join(", ") ?? "";
      const suggests = takesSuggestedPredictors(capabilities, nextType);
      if (!suggests && x === suggestion) setX("");
      if (suggests && !takesSuggestedPredictors(capabilities, modelType) && !x) setX(suggestion);
      setEstimationEngine(nextType === currentType ? firstString(currentModel?.params.estimation_engine) || "reference" : "reference");
    }
    setModelType(nextType);
    setValidation(null);
    setError(null);
    if (
      !draft ||
      !tableConfigured ||
      nextType === currentType ||
      !capabilityUsesObjectOnlyInput(capabilities, nextType) ||
      hasSpecializedModelOptionsEditor(nextType)
    ) {
      return;
    }

    setBusy("model");
    try {
      const response = await patchDraftNode(projectRoot, draft.draft_id, "model_1", {
        params: { model_type: nextType },
      });
      // The selection-only response is the authoritative family schema. It is
      // intentionally pending until the generic editor submits all required
      // values; no client-side schema is invented in the meantime.
      adoptDraft(response, "schema");
    } catch (err) {
      setModelType(currentType);
      setError(err instanceof Error ? err.message : "Could not select the model family");
    } finally {
      setBusy(null);
    }
  }

  function setXSelection(column: string, checked: boolean) {
    invalidateModel();
    const current = xColumns;
    if (checked) {
      if (!current.includes(column)) setX([...current, column].join(", "));
      return;
    }
    setX(current.filter((col) => col !== column).join(", "));
    setFocal((items) => items.filter((col) => col !== column));
    setIvRole((role) => ({
      endog: role.endog.filter((col) => col !== column),
      instruments: role.instruments.filter((col) => col !== column),
    }));
  }

  async function saveModel() {
    if (!draft) return;
    if (isCountModelType(modelType)) {
      const issue=countModelValidationError(modelType,countOptions);
      if (issue) {setError(issue);return;}
    }
    if (modelType === "time_series.arma_garch") {
      const issues = armaGarchPreflightError ? [armaGarchPreflightError] : armaGarchValidationErrors(armaGarchValue);
      if (issues.length > 0) {
        setError(issues[0]);
        return;
      }
    } else if (usesGenericRecipeEditor) {
      if (
        !serverModelOptionsControl ||
        !isServerOwnedObjectComplete(
          serverModelOptionsControl as ServerOwnedObjectControl,
          serverModelOptions,
        )
      ) {
        setError("Complete the required fields in the server-owned model schema.");
        return;
      }
    } else if (!y.trim() || (needsPredictors && xColumns.length === 0)) {
      setError(needsPredictors ? "Choose a y and at least one x." : "Choose a y.");
      return;
    }
    if (
      modelType === "linear_mixed_effects" &&
      (!lmmValue.subject_id || !lmmValue.time || !lmmValue.group)
    ) {
      setError("LMM needs a subject, time and group column.");
      return;
    }
    if (
      modelType === "survival_cox" &&
      (!v186ModelOptionsByType.survival_cox?.event_column ||
        typeof v186ModelOptionsByType.survival_cox.event_column !== "string")
    ) {
      setError("Survival / Cox needs an event column.");
      return;
    }
    if (modelType === "panel_ols" && entityCol && timeCol && entityCol === timeCol) {
      setError("The entity and time columns cannot be the same column (entity == time).");
      return;
    }
    if (predictionEnabled && !predictionModelType) {
      setError("Prediction is enabled — choose an algorithm.");
      return;
    }
    if (predictionEnabled && predictionDataStructure === "unknown") {
      setError("Prediction requires a declared data structure (IID, grouped, temporal or panel).");
      return;
    }
    if (
      predictionEnabled &&
      predictionDataStructure === "grouped" &&
      !predictionGroupColumn
    ) {
      setError("Grouped prediction needs a group column.");
      return;
    }
    if (
      predictionEnabled &&
      predictionDataStructure === "panel" &&
      !predictionEntityColumn
    ) {
      setError("Panel prediction needs an entity column.");
      return;
    }
    if (
      predictionEnabled &&
      (predictionDataStructure === "temporal" || predictionDataStructure === "panel") &&
      !predictionTimeColumn
    ) {
      setError("Temporal or panel prediction needs a time column.");
      return;
    }
    setBusy("model");
    setError(null);
    try {
      const params = modelParams();
      const previous = findNode(draft, "model")?.params ?? {};
      const clear = [...Object.keys(surveyDesign), "focal_x",
        ...Object.keys(previous).filter(key => key.startsWith("prediction_"))];
      if (capabilities?.imputation_methods?.length) clear.push("imputation");
      if (designSelected) clear.push("covariance");
      if (clusterField && previous.covariance === "clustered") clear.push(clusterField.key);
      const removed = clear.filter(key => key in previous && !(key in params));
      const replace = previous.model_type === modelType && removed.length > 0;
      const response = replace
        ? await patchPipelineDraftParams(projectRoot, draft.draft_id, {
            model_node_id: "model_1",
            base_draft_hash: draftHash,
            params: {...Object.fromEntries(Object.entries(previous).filter(([key]) => !removed.includes(key))), ...params},
          })
        : await patchDraftNode(projectRoot, draft.draft_id, "model_1", {params});
      setValidation(null);
      adoptDraft(response);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save the model configuration");
    } finally {
      setBusy(null);
    }
  }

  function invalidateModel() {
    setModelConfigured(false);
    setError(null);
    setValidation(null);
  }

  async function validateAndExecute() {
    if (!draft) return;
    let executing = false;
    setBusy("validate");
    setError(null);
    try {
      const nextValidation = await validatePipelineDraft(
        projectRoot,
        draft.draft_id,
        "genesis",
      );
      setValidation(nextValidation);
      onDraftValidated?.(draft.draft_id, nextValidation);
      if (!nextValidation.executable) {
        setError("The genesis pipeline cannot run yet — resolve the validation problems first.");
        return;
      }
      setBusy("execute");
      executing = true;
      onDraftExecuting?.(draft.draft_id);
      const result = await executePipelineDraft(projectRoot, draft.draft_id, {
        validated_draft_hash: nextValidation.validated_draft_hash ?? draftHash,
        execution_mode: "genesis",
      });
      onDraftExecuted?.(result, draft.draft_id);
    } catch (err) {
      if (executing) onDraftFailed?.(draft.draft_id);
      setError(err instanceof Error ? err.message : "Could not execute the genesis pipeline");
    } finally {
      setBusy(null);
    }
  }

  const draftId = draft?.draft_id ?? null;
  const sourceSheetNames = findNode(draft, "input.upload")?.sheet_names ?? [];
  const sourceFilename = source?.upload.filename ?? file?.name ?? "";
  // An empty sheet list is the normal CSV case, not an incomplete table
  // configuration.  Spreadsheet uploads still require their selected sheet.
  const canSaveTable = Boolean(draftId && (sheetName || sourceSheetNames.length === 0));
  const lmmRolesConfigured = Boolean(lmmValue.subject_id && lmmValue.time && lmmValue.group);
  const armaGarchConfigured = !armaGarchPreflightError && armaGarchValidationErrors(armaGarchValue).length === 0;
  const genericRecipeConfigured = Boolean(
    serverModelOptionsControl &&
      isServerOwnedObjectComplete(
        serverModelOptionsControl as ServerOwnedObjectControl,
        serverModelOptions,
      ),
  );
  const canSaveModel = Boolean(
    draftId &&
      tableConfigured &&
      !invalidOptions &&
      !excludedSettings.length &&
      !hiddenDesign && !varianceConflict &&
      (!isCountModelType(modelType) || !countModelValidationError(modelType,countOptions)) &&
      (modelType === "time_series.arma_garch"
        ? armaGarchConfigured
        : usesGenericRecipeEditor
          ? genericRecipeConfigured
        : y.trim() &&
          (!needsPredictors || xColumns.length > 0) &&
          (modelType !== "linear_mixed_effects" || lmmRolesConfigured) &&
          (!usesDidRoles || didRolesComplete(didRole)) &&
          (modelType !== "dcdh" ||
            Boolean(dcdhValue.entity && dcdhValue.time && dcdhValue.treatmentPath))),
  );
  const canRun = Boolean(draftId && tableConfigured && modelConfigured &&
    !invalidOptions && !excludedSettings.length && !hiddenDesign && !varianceConflict);
  const activeV186ModelOptions = isV186ModelType(modelType)
    ? v186ModelOptionsByType[modelType] ?? defaultV186ModelOptions(modelType)
    : null;

  return (
    <div data-testid="genesis-wizard" className="genesis-wizard">

      {resumeCandidate && !draft && (
        <section className="ios-group" data-testid="genesis-resume">
          <div className="ios-group-label">
            Resume the previous pipeline
            <InfoHint label="About resuming">
              The file is stored in the project; switching tables or re-previewing needs the local file selected again.
            </InfoHint>
          </div>
          <button
            type="button"
            onClick={handleResume}
            disabled={busy !== null}
          >
            Resume
          </button>
        </section>
      )}

      <section className="ios-group">
        <div className="ios-group-label">1. Data file</div>
        <label className="genesis-file" data-selected={file ? "true" : undefined}>
          <input
            className="visually-hidden"
            aria-label="Dataset file"
            type="file"
            accept={DATA_FILE_ACCEPT}
            onChange={(event) => handleFileChange(event.currentTarget.files?.[0] ?? null)}
            disabled={busy !== null}
          />
          <span className="genesis-file__name">{file ? file.name : "Choose a file"}</span>
          <span className="genesis-file__formats">{file ? "Change" : "CSV · Excel · Parquet · SQLite · SPSS · Stata"}</span>
        </label>
        {preview && (
          <p className="ios-hint" style={{ marginBottom: 0 }}>
            {formatCount(preview.rowCount)} rows · {preview.columnCount} columns
          </p>
        )}
      </section>

      {draft && (
        <section className="ios-group" onChangeCapture={() => {
          setTableConfigured(false);
          invalidateModel();
        }}>
          <div className="ios-group-label">2. Table</div>
          {(preview?.sheetNames ?? sourceSheetNames).length > 0 && <label className="ios-field">
            <span>{tableLabel(sourceFilename)}</span>
            <select
              aria-label={`${tableLabel(sourceFilename).toLowerCase()} selector`}
              value={sheetName}
              onChange={(event) => setSheetName(event.target.value)}
            >
              {(preview?.sheetNames ?? findNode(draft, "input.upload")?.sheet_names ?? []).map(
                (name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ),
              )}
            </select>
          </label>}
          {!hasTypedColumns(sourceFilename) && <label className="ios-row">
            <span>
              Transpose
              <InfoHint label="About transpose">
                Treat rows as variables and columns as observations. Use this when
                the file is stored sideways; leave it off for the usual one-row-per-observation layout.
              </InfoHint>
            </span>
            <input
              aria-label="transpose"
              type="checkbox"
              checked={transpose}
              onChange={(event) => setTranspose(event.target.checked)}
            />
          </label>}
          {review && onDataReady && source && !transpose && <p className="ios-hint" role="status">
            Save {source.upload.filename} as a dataset and check {savedTable?.columns?.length} columns for missing values.{" "}
            {review.risks.join(" ")}
          </p>}
          <div className="genesis-wizard__actions">
            <button
              type="button"
              data-testid="genesis-save-table"
              onClick={saveTable}
              disabled={!canSaveTable || busy !== null}
            >
              Save table
            </button>
            {onDataReady && source && !transpose && (
              <button type="button" disabled={!(tableSaved || canSaveTable) || busy !== null} onClick={openData}>
                {review ? "Confirm and open Data" : "Review data before modeling"}
              </button>
            )}
          </div>
        </section>
      )}

      {draft && (
        <section className="ios-group" onChangeCapture={invalidateModel}>
          <div className="ios-group-label">3. Model</div>
          <label className="ios-field">
            <span>Model type</span>
            <ModelTypeSelect
              capabilities={capabilities}
              value={modelType}
              onChange={handleModelTypeChange}
            />
          </label>
          {modelType !== "time_series.arma_garch" && <label className="ios-field">
            <span>Dependent variable (y)</span>
            <select
              aria-label="dependent variable"
              value={y}
              onChange={(event) => setY(event.target.value)}
            >
              <option value="">(select)</option>
              {columnNames.map((column) => (
                <option key={column} value={column}>
                  {column}
                </option>
              ))}
            </select>
          </label>}
          {modelType !== "time_series.arma_garch" && <label className="ios-field">
            <span>
              Regressors (x, comma-separated)
              <InfoHint label="About regressors">
                Use the column cards below to add or remove x variables; the text field updates with your selection.
              </InfoHint>
            </span>
            <input
              aria-label="independent variables"
              value={x}
              onChange={(event) => setX(event.target.value)}
              placeholder="x1, x2"
            />
          </label>}
          {modelType !== "time_series.arma_garch" && <FocalSelect
            xColumns={xColumns}
            focal={focal}
            onChange={setFocal}
            family={modelType}
          />}
          {modelType !== "time_series.arma_garch" && preview && (
            <ColumnRolePicker
              columns={preview.columns}
              sampleRows={preview.sampleRows}
              totalRows={preview.rowCount}
              excludedColumns={preview.excludedColumns}
              y={y}
              xColumns={xColumns}
              onY={setY}
              onX={setXSelection}
            />
          )}
          {modelType === "anova" && (
            <AnovaControls
              columns={columnNames}
              value={anovaOptions}
              onChange={setAnovaOptions}
            />
          )}
          {isCountModelType(modelType) && <>
            <CountModelControls modelType={modelType} value={countOptions} onChange={setCountOptions}/>
            {countModelValidationError(modelType,countOptions) && <p role="alert" className="ios-warning">
              {countModelValidationError(modelType,countOptions)}</p>}
          </>}
          {excludedSettings.length > 0 && (
            <div role="alert" className="ios-warning">
              This model cannot use {excludedSettings.map(([key, value]) => key + " = " + value).join(", ")}.
              {" "}Switch models or remove these settings.
              <button type="button" onClick={() => {
                invalidateModel();
                setFrequencyWeight("");
                setAnalysisWeight("");
                setSamplingWeight("");
                setImputationMethod(null);
                setPredictionEnabled(false);
              }}>Remove incompatible settings</button>
            </div>
          )}
          {hiddenDesign && (
            <div role="alert" className="ios-warning">
              This model cannot use {Object.entries(surveyDesign).filter(([, value]) => value.length)
                .map(([key, value]) => key + " = " + String(value)).join(", ")}.
              {" "}Choose a model that supports the design or clear it.
              <button type="button" onClick={() => {
                invalidateModel();
                setSurveyDesign(emptySurveyDesign());
                setSamplingWeight("");
              }}>Clear survey settings</button>
            </div>
          )}
          {varianceConflict && (
            <div role="alert" className="ios-warning">
              The sampling design supplies its own variance. Remove the design to keep covariance = {covariance}.
              <button type="button" onClick={() => {
                invalidateModel();
                setCovariance("");
              }}>Use design-based variance</button>
            </div>
          )}
          {capabilities?.survey_design && designAvailable && (
            <SurveyDesignControls
              columns={columnNames}
              capability={capabilities.survey_design}
              value={surveyDesign}
              onChange={setSurveyDesign}
            />
          )}
          <ImputationControls
            capabilities={capabilities}
            value={imputationMethod}
            onChange={setImputationMethod}
          />
          {modelType === "panel_ols" && (
            <PanelControls
              capabilities={capabilities}
              columns={columnNames}
              entity={entityCol}
              time={timeCol}
              covariance={covariance}
              onEntity={setEntityCol}
              onTime={setTimeCol}
              onCovariance={setCovariance}
            />
          )}
          {modelType === "linear_mixed_effects" && (
            <LmmControls
              columns={columnNames}
              value={lmmValue}
              onChange={setLmmValue}
            />
          )}
          {modelType === "time_series.arma_garch" && (
            <ArmaGarchControls
              columns={columnNames}
              preview={preview}
              transformPreflight={armaGarchPreflight}
              transformPreflightError={armaGarchPreflightError}
              value={armaGarchValue}
              onChange={setArmaGarchValue}
            />
          )}
          {isV186ModelType(modelType) && activeV186ModelOptions && (
            <V186ModelControls
              key={modelType}
              onInvalid={setInvalidOptions}
              modelType={modelType}
              columns={columnNames}
              options={activeV186ModelOptions}
              onChange={(options) => {
                setV186ModelOptionsByType((current) => ({
                  ...current,
                  [modelType]: options,
                }));
              }}
            />
          )}
          {usesGenericRecipeEditor && serverModelOptionsControl && (
            <ServerOwnedModelOptions
              control={serverModelOptionsControl as ServerOwnedObjectControl}
              value={serverModelOptions}
              disabled={busy !== null}
              onChange={(key, value) => {
                setServerModelOptions((current) => ({ ...current, [key]: value }));
              }}
            />
          )}
          {modelType === "iv_2sls" && (
            <div className="ios-group">
              <div className="ios-group-label">
                Instrument roles
                <InfoHint label="About instrument roles">
                  Add controls, endogenous variables and instruments all to X, then assign each one a role below.
                </InfoHint>
              </div>
              <IVControls
                columns={xColumns}
                value={ivRole}
                onChange={setIvRole}
              />
              <CovarianceSelect
                modelType={modelType}
                capabilities={capabilities}
                value={activeCovariance}
                onChange={setCovariance}
              />
            </div>
          )}
          {estimationEngineOptions.length > 0 && (
            <>
              <label className="ios-field">
                <span>{estimationEngineControl?.label}</span>
                <select
                  aria-label="estimation engine"
                  value={estimationEngine}
                  onChange={(event) => setEstimationEngine(event.target.value)}
                >
                  {estimationEngineOptions.map((option) => {
                    const value = typeof option === "string" ? option : String(option.value);
                    const label = typeof option === "string"
                      ? ({ fast: "Fast IV (experimental)", reference: "Reference (default)", v1: "Version 1", v2: "Rust v2 (experimental)" } as Record<string, string>)[option] ?? option
                      : option.label;
                    return <option key={value} value={value}>{label}</option>;
                  })}
                </select>
              </label>
              {estimationEngine === "v2" && <p className="ios-hint" role="status">
                Use numeric predictors and robust HC1 errors without weights or groups.
              </p>}
              {estimationEngine === "fast" && (
                <p className="ios-hint" role="status">
                  Fast IV is experimental; resource acceptance has not passed. Results are not bit-identical
                  to the reference engine. If unavailable for the input, the result names the reference engine and reason.
                </p>
              )}
            </>
          )}
          {usesDidRoles && (
            <DIDControls
              columns={columnNames}
              value={didRole}
              onChange={setDidRole}
            />
          )}
          {(modelType === "cs_did" || modelType === "sa_did") && (
            <CSControls
              value={csValue}
              columns={columnNames}
              onChange={setCsValue}
            />
          )}
          {modelType === "dcdh" && (
            <DCDHControls
              value={dcdhValue}
              columns={columnNames}
              onChange={setDcdhValue}
            />
          )}
          <div className="ios-group" aria-label="Weight settings">
            <div className="ios-group-label">
              Weights
              <InfoHint label="About weights">
                Weights are recorded in this run's evidence. A sampling weight additionally requires a complex survey design to be declared below; without one the run is refused, because a weight alone does not tell the engine how the sample was drawn.
              </InfoHint>
            </div>
            <label className="ios-field">
              <span>Frequency weight (optional)</span>
              <select aria-label="frequency weight" value={frequencyWeight}
                onChange={(e) => setFrequencyWeight(e.target.value)}>
                <option value="">(not used)</option>
                {columnNames.map((column) => <option key={column} value={column}>{column}</option>)}
              </select>
            </label>
            <label className="ios-field">
              <span>Analysis weight (optional)</span>
              <select aria-label="analysis weight" value={analysisWeight}
                onChange={(e) => setAnalysisWeight(e.target.value)}>
                <option value="">(not used)</option>
                {columnNames.map((column) => <option key={column} value={column}>{column}</option>)}
              </select>
            </label>
            <label className="ios-field">
              <span>Sampling weight (requires a survey design)</span>
              <select aria-label="sampling weight" value={samplingWeight}
                onChange={(e) => setSamplingWeight(e.target.value)}>
                <option value="">(not used)</option>
                {columnNames.map((column) => <option key={column} value={column}>{column}</option>)}
              </select>
            </label>
          </div>
          {modelType !== "time_series.arma_garch" && <PredictionControls
            capabilities={capabilities}
            enabled={predictionEnabled}
            modelType={predictionModelType}
            cvFolds={predictionCvFolds}
            sampling={predictionSampling}
            columns={columnNames}
            dataStructure={predictionDataStructure}
            entityColumn={predictionEntityColumn}
            groupColumn={predictionGroupColumn}
            timeColumn={predictionTimeColumn}
            finalHoldoutFraction={predictionFinalHoldoutFraction}
            shuffle={predictionShuffle}
            onEnabled={setPredictionEnabled}
            onModelType={setPredictionModelType}
            onCvFolds={setPredictionCvFolds}
            onSampling={setPredictionSampling}
            onDataStructure={setPredictionDataStructure}
            onEntityColumn={setPredictionEntityColumn}
            onGroupColumn={setPredictionGroupColumn}
            onTimeColumn={setPredictionTimeColumn}
            onFinalHoldoutFraction={setPredictionFinalHoldoutFraction}
            onShuffle={setPredictionShuffle}
          />}
          {supportsCovariance && !designSelected && modelType !== "time_series.arma_garch" &&
            modelType !== "panel_ols" &&
            modelType !== "iv_2sls" &&
            modelType !== "did" &&
            modelType !== "cs_did" &&
            modelType !== "sa_did" &&
            modelType !== "dcdh" && (
              <CovarianceSelect
                modelType={modelType}
                capabilities={capabilities}
                value={activeCovariance}
                onChange={setCovariance}
              />
            )}
          {clusterField && activeCovariance === "clustered" && (
            <label className="ios-field">
              <span>{clusterField.label}</span>
              <select value={entityCol} onChange={event => setEntityCol(event.target.value)}>
                <option value="">Choose a column</option>
                {columnNames.map(name => <option key={name} value={name}>{name}</option>)}
              </select>
            </label>
          )}
          {serverModelSchemaId && modelType !== "auto" && (
            <p className="ios-hint" data-testid="genesis-server-schema">
              Server schema: <span className="identifier">{serverModelSchemaId}</span>
            </p>
          )}
          <button
            type="button"
            data-testid="genesis-save-model"
            onClick={saveModel}
            disabled={!canSaveModel || busy !== null}
          >
            Save model
          </button>
        </section>
      )}

      {draft && (
        <section className="ios-group">
          <div className="ios-group-label">4. Run</div>
          {validation && validation.checks.length > 0 && (
            <ul style={{ margin: "0 0 10px", paddingLeft: 18 }}>
              {validation.checks.map((check) => (
                <li key={`${check.code}:${check.message}`} style={{ fontSize: "var(--text-small)" }}>
                  {check.level}: {check.message}
                </li>
              ))}
            </ul>
          )}
          <button
            type="button"
            data-variant="primary"
            data-testid="genesis-run"
            onClick={validateAndExecute}
            disabled={!canRun || busy !== null}
          >
            Validate and run
          </button>
        </section>
      )}

      {busy && (
        <div role="status" className="ios-hint">
          {busy === "execute" ? "Running…" : "Working…"}
        </div>
      )}
      {(error ?? runFailure) && (
        <div role="alert" className="ios-warning" key={error ?? runFailure} ref={revealAlert}>
          {error ?? runFailure}
        </div>
      )}
    </div>
  );
}
