import { apiUrl, readResponse, jsonInit } from "../api";
import type { MethodOf, PathFor, RequestOf, ResponseOf, Schema } from "../apiTypes";

export type DataColumnCastRequest = Schema<"DataColumnCastRequest">;
export type DataColumnCastTarget = DataColumnCastRequest["target_dtype"];
export type DataColumnCastContext = ResponseOf<"/data-operations/column-cast/context", "get">;
export type DataColumnCastPreviewResponse = ResponseOf<"/data-operations/column-cast/preview", "post">;
export type DataColumnsCastRequest = Schema<"DataColumnsCastRequest">;
export type DataColumnsCastItem = DataColumnsCastRequest["casts"][number];
export type DataCastOutputFormat = NonNullable<DataColumnsCastRequest["output_format"]>;
export type DataColumnsCastPreviewResponse = ResponseOf<"/data-operations/columns-cast/preview", "post">;
export type DataColumnsCastPreview = DataColumnsCastPreviewResponse["preview"];
export type DataColumnCastItemResult = DataColumnsCastPreview["items"][number];
export type DataColumnCastConfirmResponse = Schema<"OperationConfirmed">;

export type FeatureRecipeRequest = Schema<"FeatureRecipeRequest">;
export type FeatureRecipeOperation = FeatureRecipeRequest["operation_id"];
export type FeatureRecipePreviewResponse = ResponseOf<"/data-operations/feature-recipe/preview", "post">;
export type FeatureRecipePreview = FeatureRecipePreviewResponse["preview"];
export type FeatureRecipeConfirmResponse = ResponseOf<"/data-operations/feature-recipe/confirm", "post">;

// The transform builder's own vocabulary: the operations and parameters this
// UI offers. The server admits operations from its registry and validates the
// parameters per operation, so the request declares them openly.
export type DataTransformOperation =
  | "merge"
  | "append"
  | "reshape"
  | "subset"
  | "dedupe"
  | "rename"
  | "aggregate"
  | "fill_missing"
  | "tsset"
  | "lag"
  | "recode";

export type DataTransformHow = "left" | "right" | "inner" | "outer";
export type DataTransformSchemaPolicy = "exact" | "union";
export type DataTransformDirection = "wide_to_long" | "long_to_wide";

export interface DataTransformGrowthPolicy {
  max_rows?: number;
  max_growth_factor?: number;
}

export interface DataTransformRowIndexRange {
  start: number;
  stop: number;
}

/** Canonical parameters sent to the fail-closed data-operation route. */
export interface DataTransformParameters {
  keys?: string[];
  how?: DataTransformHow;
  growth_policy?: DataTransformGrowthPolicy;
  schema_policy?: DataTransformSchemaPolicy;
  row_growth_policy?: DataTransformGrowthPolicy;
  direction?: DataTransformDirection;
  id_columns?: string[];
  value_columns?: string[];
  var_name?: string;
  value_name?: string;
  index?: string[];
  columns?: string | string[];
  values?: string;
  equals?: Record<string, unknown>;
  row_indices?: number[];
  exclude_row_indices?: number[];
  row_index_range?: DataTransformRowIndexRange;
  [key: string]: unknown;
}

export type DataTransformRequest = Omit<Schema<"DataTransformRequest">, "operation" | "parameters"> & {
  operation: DataTransformOperation;
  parameters: DataTransformParameters;
};
export type DataTransformPreviewResponse = ResponseOf<"/data-operations/transform/preview", "post">;
export type DataTransformPreview = DataTransformPreviewResponse["preview"];
export type DataTransformConfirmResponse = ResponseOf<"/data-operations/transform/confirm", "post">;

export type DataModelRunRequest = Schema<"DataModelRunRequest">;
export type DataModelRunResponse = ResponseOf<"/data-operations/model-run", "post">;

export type DataColumnCastOperationRecord = ResponseOf<"/data-operations/column-cast/by-child-node", "get">["operation"];

/** The diff a data operation records (its diff_ref): one shape per operation. */
export interface DataOperationDiff {
  kind: string;
  // data.column.cast
  column?: string;
  before_dtype?: string;
  after_dtype?: string;
  // data.columns.cast
  casts?: Array<{ column: string; before_dtype: string; after_dtype: string }>;
  // code.execute
  columns_added?: string[];
  columns_removed?: string[];
  dtype_changes?: Array<{ column: string; before_dtype: string; after_dtype: string }>;
  row_count_before?: number;
  row_count_after?: number;
  source_fingerprint: string;
  result_fingerprint: string;
}

export type CodeExecuteRequest = Schema<"CodeExecuteRequest">;
export type CodeDtypeChange = Schema<"CodeDtypeChange">;
export type CodeExecutePreviewResponse = ResponseOf<"/data-operations/code-execute/preview", "post">;
export type CodeExecutePreview = CodeExecutePreviewResponse["preview"];
export type CodeExecuteRiskAuthorizationResponse = ResponseOf<"/data-operations/code-execute/risk-authorize", "post">;
export type CodeExecuteRiskAuthorization = CodeExecuteRiskAuthorizationResponse["risk_authorization"];

function projectQuery(projectRoot: string): string {
  return `?project_root=${encodeURIComponent(projectRoot)}`;
}

type DataPath = Extract<PathFor<"post">, `/data-operations/${string}`>;
type Post<P extends DataPath> = Extract<MethodOf<P>, "post">;

function dataPost<P extends DataPath>(path: P) {
  return async (projectRoot: string, request: RequestOf<P, Post<P>>): Promise<ResponseOf<P, Post<P>>> => {
    const response = await fetch(apiUrl(`${path}${projectQuery(projectRoot)}`), jsonInit("POST", request));
    return readResponse<ResponseOf<P, Post<P>>>(response);
  };
}

export const previewCodeExecute = dataPost("/data-operations/code-execute/preview");
export const authorizeCodeExecuteRisk = dataPost("/data-operations/code-execute/risk-authorize");
export const confirmCodeExecute = dataPost("/data-operations/code-execute/confirm");

export async function fetchDataColumnCastContext(
  projectRoot: string,
  sourceRunId: string,
  sourceNodeId: string,
): Promise<DataColumnCastContext> {
  const params = new URLSearchParams({
    project_root: projectRoot,
    source_run_id: sourceRunId,
    source_node_id: sourceNodeId,
  });
  const response = await fetch(
    apiUrl(`/data-operations/column-cast/context?${params.toString()}`),
  );
  return readResponse<DataColumnCastContext>(response);
}

export async function fetchDataColumnCastRecordByChildNode(
  projectRoot: string,
  childNodeId: string,
): Promise<ResponseOf<"/data-operations/column-cast/by-child-node", "get">> {
  const params = new URLSearchParams({
    project_root: projectRoot,
    child_node_id: childNodeId,
  });
  const response = await fetch(
    apiUrl(`/data-operations/column-cast/by-child-node?${params.toString()}`),
  );
  return readResponse<ResponseOf<"/data-operations/column-cast/by-child-node", "get">>(response);
}

function castConfirmation<T extends { source_run_id: string; session_id?: string }>(
  send: (projectRoot: string, request: T) => Promise<DataColumnCastConfirmResponse>,
) {
  return (projectRoot: string, request: T) => send(projectRoot, {
    ...request, session_id: request.session_id || `agent_data_ui_${request.source_run_id}`,
  });
}

export const previewDataColumnCast = dataPost("/data-operations/column-cast/preview");
export const previewDataColumnsCast = dataPost("/data-operations/columns-cast/preview");
export const confirmDataColumnsCast = castConfirmation(dataPost("/data-operations/columns-cast/confirm"));
export const confirmDataColumnCast = castConfirmation(dataPost("/data-operations/column-cast/confirm"));
export const previewFeatureRecipe = dataPost("/data-operations/feature-recipe/preview");
export const confirmFeatureRecipe = dataPost("/data-operations/feature-recipe/confirm");
export const previewDataTransform: (project: string, request: DataTransformRequest) => Promise<DataTransformPreviewResponse> =
  dataPost("/data-operations/transform/preview");
export const confirmDataTransform: (project: string, request: DataTransformRequest & { preview_fingerprint: string }) =>
  Promise<DataTransformConfirmResponse> = dataPost("/data-operations/transform/confirm");
export const startModelFromDataNode = dataPost("/data-operations/model-run");
