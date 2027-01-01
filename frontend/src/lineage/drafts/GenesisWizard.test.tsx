import {
  clickButton,
  changeField, clickByTestId, expectFieldValue, expectTestId,
  expectText, findButton, findByTestId, getByTestId,
} from "../../fixtures/testControls";
import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GenesisWizard } from "./GenesisWizard";
import * as api from "../../api";
import * as manual from "../../manual/manualApi";
import { columnFixture, draftSummaryFixture, modelDraftNodeFixture, sheetDraftFixture } from "../../apiFixtures";

vi.mock("../../capabilities/useCapabilities", () => ({
  useCapabilities: () => ({
    data: {
      schema_version: 1,
      model_types: [
        { key: "auto", label: "Auto", group: "auto" },
        { key: "ols", label: "OLS", group: "Linear", params: [
          { key: "covariance", kind: "select", options: ["robust", "clustered"] },
          { key: "entity_col", role: "cluster", label: "Cluster variable" },
        ] },
        { key: "panel_ols", label: "Panel OLS", group: "Panel" },
        { key: "linear_mixed_effects", label: "Linear Mixed Effects", group: "Panel", params: [{ key: "x", kind: "columns" }, { key: "model_options", kind: "object" }] },
        { key: "iv_2sls", label: "IV / 2SLS", group: "IV", params: [
          { key: "covariance", kind: "select", label: "Covariance", value: "robust", options: ["robust", "hac"] },
          { key: "estimation_engine", kind: "select", label: "Estimation engine (experimental; resource acceptance pending)",
            options: ["reference", "fast"], value: "reference" },
        ] },
        ...["did", "cs_did", "sa_did"].map((key) => ({ key, label: key, group: "DID",
          requires: ["entity", "time", "treatment_timing"], params: [{ key: "x", kind: "columns", required: false }] })),
        { key: "dcdh", label: "DCDH DID", group: "DID", requires: ["entity", "time", "treatment_path"],
          params: [{ key: "x", kind: "columns", required: false }] },
        {
          key: "time_series.arma_garch",
          label: "ARMA-GARCH",
          group: "Time series",
          params: [{ key: "model_options", kind: "json", required: true }],
        },
        {
          key: "time_series.ets",
          label: "ETS",
          group: "Time series",
          params: [{ key: "model_options", kind: "json", required: true }],
        },
        { key: "ordinal_logit", label: "Ordinal logit", group: "Ordinal" },
        { key: "multinomial_logit", label: "Multinomial logit", group: "Nominal" },
        { key: "survival_cox", label: "Survival / Cox", group: "Survival" },
        { key: "quantile_regression", label: "Quantile regression", group: "Robust / distributional" },
        { key: "anova", label: "ANOVA / ANCOVA", group: "ANOVA" },
        { key: "negative_binomial", label: "Negative Binomial", group: "Count" },
        { key: "glm:negative_binomial", label: "GLM - negative binomial", group: "GLM" },
      ],
      survey_design: {
        variance_methods: ["linearization", "replicate"],
        variance_method_requirements: {
          linearization: ["deterministic_refit", "influence_function"],
          replicate: ["deterministic_refit"],
        },
        replicate_types: ["brr", "jackknife"],
        df_conventions: ["design", "design_minus_p"],
        lonely_psu_policies: ["fail", "adjust"],
        design_fields: [],
        sampling_weight_families: ["ols", "logit", "probit", "poisson"],
      },
      imputation_methods: [],
      covariance_options: [{ key: "robust", label: "Robust" }, { key: "hac", label: "HAC" }, { key: "clustered", label: "Clustered" }],
      prediction_models: [{ key: "prediction_ridge", label: "Ridge" }],
      sampling_methods: [{ key: "smote", label: "SMOTE" }],
    },
  }),
}));

afterEach(() => {
  vi.restoreAllMocks();
});

const sha = "a".repeat(64);

function preview(): api.FilePreview {
  return {
    fileName: "data.csv",
    sheetNames: ["Sheet1"],
    selectedSheet: "Sheet1",
    rowCount: 3,
    columnCount: 2,
    columns: [
      columnFixture("y", "numeric", 3, "y"),
      columnFixture("x", "numeric", 3, "x"),
    ],
    previewRows: [{ y: 1, x: 2 }],
    suggestedY: "y",
    suggestedX: ["x"],
    excludedColumns: [],
  };
}

function draftResponse(
  draftHash: string,
  tableStatus: "pending" | "configured" = "pending",
  modelStatus: "pending" | "configured" = "pending",
): api.PipelineDraftResponse {
  return {
    draft_hash: draftHash,
    draft: sheetDraftFixture(
      "draft_g1", { sha256: sha, filename: "data.csv" }, tableStatus,
      modelDraftNodeFixture({
        model_type: modelStatus === "configured" ? "ols" : "auto",
        schema_id: modelStatus === "configured" ? "ols@v1" : "genesis.selector@v1",
        params: modelStatus === "configured" ? { model_type: "ols", y: "y", x: ["x"] } : {},
        status: modelStatus,
      }),
    ),
  };
}

function etsSchemaResponse(
  draftHash: string,
  status: "pending" | "configured",
  params: Record<string, unknown>,
): api.PipelineDraftResponse {
  const response = draftResponse(draftHash, "configured", status);
  response.draft.graph.nodes = response.draft.graph.nodes.map((node) =>
    node.node_type === "model"
      ? {
          ...node,
          model_type: "time_series.ets",
          params,
          schema_id: "time_series.ets@v1",
          editable_schema_hash: "ets-schema-hash",
          editable_schema: [
            {
              key: "model_type",
              kind: "select",
              label: "Model",
              required: true,
              options: ["time_series.ets"],
            },
            {
              key: "model_options",
              kind: "object",
              label: "ETS specification",
              required: true,
              schema: {
                type: "object",
                required: [
                  "time_column",
                  "value_column",
                  "error",
                  "trend",
                  "seasonal",
                  "damped_trend",
                ],
                properties: {
                  time_column: { type: "string", column_options: ["y", "x"] },
                  value_column: { type: "string", column_options: ["y", "x"] },
                  error: { enum: ["add", "mul"] },
                  trend: { enum: ["add", "mul", null] },
                  seasonal: { enum: ["add", "mul", null] },
                  damped_trend: { type: "boolean" },
                },
                additionalProperties: false,
              },
            },
          ],
        }
      : node,
  );
  return response;
}

function ivEngineDraft(engine?: "reference" | "fast"): api.PipelineDraftResponse {
  const response = draftResponse("iv-hash", "configured", "configured");
  response.draft.graph.nodes = response.draft.graph.nodes.map((node) =>
    node.node_type === "input.upload" || node.node_type === "table"
      ? { ...node, columns: ["y", "w", "d", "z"] }
      : node.node_type === "model"
        ? { ...node, model_type: "iv_2sls", params: {
            model_type: "iv_2sls", y: "y", x: ["w"], iv_endog: ["d"], iv_instruments: ["z"], covariance: "robust",
            ...(engine ? { estimation_engine: engine } : {}),
          } }
        : node,
  );
  return response;
}

function chooseDataset(contents: string, filename: string) {
  fireEvent.change(screen.getByLabelText("Dataset file"), {
    target: { files: [new File([contents], filename, { type: "text/csv" })] },
  });
}

function mockGenesisUpload() {
  vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([]);
  vi.spyOn(api, "previewFile").mockResolvedValue(preview());
  vi.spyOn(api, "uploadDataset").mockResolvedValue({ sha256: sha, filename: "data.csv" });
  vi.spyOn(api, "createGenesisDraft").mockResolvedValue(draftResponse("h1"));
}

function mockTableAndModelPatches() {
  vi.spyOn(api, "patchDraftNode")
    .mockResolvedValueOnce(draftResponse("h2", "configured", "pending"))
    .mockResolvedValueOnce(draftResponse("h3", "configured", "configured"));
}

describe("GenesisWizard", () => {
  it.each([true, false])("opens only the reviewed upload without running a model (same source %s)", async (same) => {
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([draftSummaryFixture({ draft_id: "draft_g1" })]);
    vi.spyOn(api, "getPipelineDraft").mockResolvedValue(draftResponse("saved", "configured"));
    const target = { filename: "data.csv", upload_sha256: sha, sheet_name: "Sheet1", run_id: "source" };
    const receipt = { request_id: "r", fingerprint: "pinned", preview_id: "p", revision: 1, risks: [],
      workflow_id: null, operation_record_id: null, target, steps: [], expected_effect: [], error: null };
    const submit = vi.spyOn(manual, "execute")
      .mockResolvedValueOnce({ ...receipt, status: "awaiting_confirmation", confirmation_required: true })
      .mockResolvedValueOnce({ ...receipt, status: "completed", confirmation_required: false,
        target: same ? target : { ...target, upload_sha256: "changed" } });
    const open = vi.fn();
    render(<GenesisWizard projectRoot="/proj" onDataReady={open} />);
    fireEvent.click(await findButton("Resume"));
    fireEvent.click(await findButton("Review data before modeling"));
    const confirm = await findButton("Confirm and open Data");
    expect(submit.mock.calls[0][1]).toMatchObject({ mode: "preview", target: { upload_sha256: sha, sheet_names: ["Sheet1"] },
      steps: [{ operation_id: "statistical.explore", spec: { operation: "misstable", selected_columns: ["y", "x"] } }] });
    expect(open).not.toHaveBeenCalled();
    fireEvent.click(confirm);
    expect(submit.mock.calls[1][1]).toEqual({ mode: "confirm", request_id: "r", fingerprint: "pinned", preview_id: "p" });
    if (same) await waitFor(() => expect(open).toHaveBeenCalledWith("source"));
    else {
      expect(await screen.findByText(/uploaded table has changed/)).toBeVisible();
      expect(open).not.toHaveBeenCalled();
    }
  });

  it("keeps the chosen model when the table is saved, and asks for the variables first", async () => {
    mockGenesisUpload();
    mockTableAndModelPatches();
    render(<GenesisWizard projectRoot="/proj" />);
    chooseDataset("y,x\n1,2\n", "data.csv");
    fireEvent.change(await screen.findByLabelText("model type"), { target: { value: "ols" } });
    fireEvent.click(getByTestId("genesis-save-table"));
    await waitFor(() => expect(getByTestId("genesis-save-model")).toBeEnabled());
    expectFieldValue("model type", "ols");
    const after = (later: string) => screen.getByLabelText("dependent variable")
      .compareDocumentPosition(screen.getByLabelText(later)) & Node.DOCUMENT_POSITION_FOLLOWING;
    expect(after("independent variables")).toBeTruthy();
    expect(after("covariance")).toBeTruthy();
  });

  it("saves the table on the way to reviewing the data, and stops when that fails", async () => {
    mockGenesisUpload();
    const patch = vi.spyOn(api, "patchDraftNode").mockRejectedValueOnce(new Error("disk full"))
      .mockResolvedValueOnce(draftResponse("h2", "configured", "pending"));
    const submit = vi.spyOn(manual, "execute").mockRejectedValue(new Error("stop here"));
    render(<GenesisWizard projectRoot="/proj" onDataReady={vi.fn()} />);
    chooseDataset("y,x\n1,2\n", "data.csv");
    fireEvent.click(await findButton("Review data before modeling"));
    expect(await screen.findByText("disk full")).toBeVisible();
    expect(submit).not.toHaveBeenCalled();
    fireEvent.click(await findButton("Review data before modeling"));
    await waitFor(() => expect(submit).toHaveBeenCalledTimes(1));
    expect(patch).toHaveBeenCalledTimes(2);
    expect(submit.mock.calls[0][1]).toMatchObject({ steps: [{ spec: { selected_columns: ["y", "x"] } }] });
  });

  it.each(["sampling", "analysis", "frequency"])("keeps the chosen %s weight across a table-only patch", async kind => {
    mockGenesisUpload();
    mockTableAndModelPatches();
    render(<GenesisWizard projectRoot="/proj" />);
    chooseDataset("y,x\n1,2", "data.csv");
    fireEvent.change(await screen.findByLabelText("model type"), {target: {value: "ols"}});
    changeField(kind + " weight", "x");
    if (kind === "sampling") changeField("Survey PSU", "x");
    clickByTestId("genesis-save-table");
    await waitFor(() => expect(getByTestId("genesis-save-model")).toBeEnabled());
    expectFieldValue(kind + " weight", "x");
    clickByTestId("genesis-save-model");
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenLastCalledWith(
      "/proj", "draft_g1", "model_1", {params: expect.objectContaining({[kind + "_weight"]: "x"})}));
  });

  it("invalidates a saved model after editing a weight, a regressor or the table", async () => {
    mockGenesisUpload();
    const saved = draftResponse("saved", "configured", "configured");
    vi.spyOn(api, "patchDraftNode").mockResolvedValueOnce(draftResponse("h2", "configured")).mockResolvedValue(saved);
    render(<GenesisWizard projectRoot="/proj" />);
    chooseDataset("y,x\n1,2", "data.csv");
    fireEvent.click(await findByTestId("genesis-save-table"));
    const save = async () => {
      await waitFor(() => expect(getByTestId("genesis-save-model")).toBeEnabled());
      clickByTestId("genesis-save-model");
      await waitFor(() => expect(getByTestId("genesis-run")).toBeEnabled());
    };
    await save();
    changeField("analysis weight", "x");
    expect(getByTestId("genesis-run")).toBeDisabled();
    clickByTestId("genesis-save-table");
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenCalledTimes(3));
    expectFieldValue("analysis weight", "x");
    expect(getByTestId("genesis-run")).toBeDisabled();
    changeField("analysis weight", "");
    await save();
    changeField("independent variables", "");
    expect(getByTestId("genesis-run")).toBeDisabled();
    changeField("independent variables", "x");
    await save();
    fireEvent.click(screen.getByLabelText("transpose"));
    expect(getByTestId("genesis-save-model")).toBeDisabled();
    expect(getByTestId("genesis-run")).toBeDisabled();
  });

  it("requires a real cluster binding and never substitutes inference on a family change", async () => {
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([draftSummaryFixture({ draft_id: "draft_g1" })]);
    vi.spyOn(api, "getPipelineDraft").mockResolvedValue(ivEngineDraft());
    const patch = vi.spyOn(api, "patchDraftNode").mockResolvedValue(ivEngineDraft());
    render(<GenesisWizard projectRoot="/proj" />);
    fireEvent.click(await screen.findByText("Resume"));
    const family = await screen.findByLabelText("model type");
    const change = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
    change("model type", "ols");
    change("covariance", "clustered");
    const save = getByTestId("genesis-save-model");
    fireEvent.click(save);
    expect(await screen.findByText("Choose a cluster variable.")).toBeInTheDocument();
    fireEvent.change(family, { target: { value: "iv_2sls" } });
    expect(screen.queryByText("Clustered")).toBeNull();
    expectFieldValue("covariance", "");
    fireEvent.click(save);
    expect(patch).not.toHaveBeenCalled();
    change("model type", "ols");
    change("Cluster variable", "z");
    fireEvent.click(save);
    await waitFor(() => expect(patch.mock.calls[0][3].params).toMatchObject({ covariance: "clustered", entity_col: "z" }));
  });

  it("restores an experimental IV engine and explicitly clears it when reference is selected", async () => {
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([draftSummaryFixture({ draft_id: "draft_g1" })]);
    vi.spyOn(api, "getPipelineDraft").mockResolvedValue(ivEngineDraft("fast"));
    const patch = vi.spyOn(api, "patchDraftNode").mockImplementation(async (_root, _draftId, _nodeId, body) =>
      ivEngineDraft(body.params.estimation_engine === "fast" ? "fast" : "reference"));
    render(<GenesisWizard projectRoot="/proj" />);
    fireEvent.click(await findButton("Resume"));
    const engine = await screen.findByLabelText("estimation engine");
    expect(engine).toHaveValue("fast");
    expectText(/resource acceptance has not passed/i);
    clickByTestId("genesis-save-model");
    await waitFor(() => expect(patch).toHaveBeenCalledWith("/proj", "draft_g1", "model_1", {
      params: expect.objectContaining({ estimation_engine: "fast", model_type: "iv_2sls" }),
    }));
    fireEvent.change(engine, { target: { value: "reference" } });
    clickByTestId("genesis-save-model");
    await waitFor(() => expect(patch).toHaveBeenLastCalledWith("/proj", "draft_g1", "model_1", {
      params: expect.objectContaining({ estimation_engine: "reference" }),
    }));
  });

  it("keeps the default IV engine absent from saved parameters", async () => {
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([draftSummaryFixture({ draft_id: "draft_g1" })]);
    vi.spyOn(api, "getPipelineDraft").mockResolvedValue(ivEngineDraft());
    const patch = vi.spyOn(api, "patchDraftNode").mockResolvedValue(ivEngineDraft());
    render(<GenesisWizard projectRoot="/proj" />);
    fireEvent.click(await findButton("Resume"));
    expect(await screen.findByLabelText("estimation engine")).toHaveValue("reference");
    clickByTestId("genesis-save-model");
    await waitFor(() => expect(patch).toHaveBeenCalled());
    expect(patch.mock.calls[0][3].params).not.toHaveProperty("estimation_engine");
  });

  it("does not carry the IV engine into another model family", async () => {
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([draftSummaryFixture({ draft_id: "draft_g1" })]);
    vi.spyOn(api, "getPipelineDraft").mockResolvedValue(ivEngineDraft("fast"));
    const patch = vi.spyOn(api, "patchDraftNode").mockResolvedValue(draftResponse("ols-hash", "configured", "configured"));
    render(<GenesisWizard projectRoot="/proj" />);
    fireEvent.click(await findButton("Resume"));
    await screen.findByLabelText("estimation engine");
    changeField("model type", "ols");
    expect(screen.queryByLabelText("estimation engine")).not.toBeInTheDocument();
    clickByTestId("genesis-save-model");
    await waitFor(() => expect(patch).toHaveBeenCalled());
    expect(patch.mock.calls[0][3].params).not.toHaveProperty("estimation_engine");
  });

  it("shows the shared server refusal for an uncovered fast covariance", async () => {
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([draftSummaryFixture({ draft_id: "draft_g1" })]);
    vi.spyOn(api, "getPipelineDraft").mockResolvedValue(ivEngineDraft("fast"));
    vi.spyOn(api, "patchDraftNode").mockRejectedValue(new Error("ESTIMATION_ENGINE_NOT_COVERED: fast IV requires covariance robust, unadjusted. Choose reference to retain this covariance, or choose a supported covariance."));
    render(<GenesisWizard projectRoot="/proj" />);
    fireEvent.click(await findButton("Resume"));
    await screen.findByLabelText("estimation engine");
    changeField("covariance", "hac");
    clickByTestId("genesis-save-model");
    expect(await screen.findByText(/ESTIMATION_ENGINE_NOT_COVERED.*Choose reference/)).toBeInTheDocument();
  });

  it("uses the returned schema to edit a recipe without a recipe-specific form branch", async () => {
    mockGenesisUpload();
    const patch = vi.spyOn(api, "patchDraftNode")
      .mockResolvedValueOnce(draftResponse("h2", "configured", "pending"))
      .mockResolvedValueOnce(
        etsSchemaResponse("h3", "pending", { model_type: "time_series.ets" }),
      )
      .mockResolvedValueOnce(
        etsSchemaResponse("h4", "configured", {
          model_type: "time_series.ets",
          model_options: {
            time_column: "y",
            value_column: "x",
            error: "add",
            trend: "add",
            seasonal: null,
            damped_trend: true,
          },
        }),
      );

    render(<GenesisWizard projectRoot="/proj" />);
    chooseDataset("y,x\n1,2", "data.csv");
    fireEvent.click(await findByTestId("genesis-save-table"));
    await waitFor(() => expect(patch).toHaveBeenCalledTimes(1));
    changeField("model type", "time_series.ets");
    await waitFor(() => expectTestId("server-owned-model-options"));

    changeField("time_column", "y");
    changeField("value_column", "x");
    fireEvent.change(screen.getByLabelText("error"), { target: { value: JSON.stringify("add") } });
    fireEvent.change(screen.getByLabelText("trend"), { target: { value: JSON.stringify("add") } });
    changeField("seasonal", "__server_null__");
    fireEvent.click(screen.getByLabelText("damped_trend"));
    clickByTestId("genesis-save-model");

    await waitFor(() => expect(patch).toHaveBeenCalledTimes(3));
    expect(patch.mock.calls[2]?.[3]).toMatchObject({
      params: {
        model_type: "time_series.ets",
        model_options: {
          time_column: "y",
          value_column: "x",
          error: "add",
          trend: "add",
          seasonal: null,
          damped_trend: true,
        },
      },
    });
  });

  it("saves a univariate ARMA-GARCH genesis model with the shared contract controls", async () => {
    const timePreview: api.FilePreview = {
      ...preview(),
      fileName: "vix.csv",
      columns: [
        columnFixture("date", "datetime", 3, "time"),
        columnFixture("vix", "numeric", 2, "y", 0.1),
      ],
      previewRows: [{ date: "2025-01-02", vix: 14.2 }],
      suggestedY: "vix",
      suggestedX: [],
    };
    const withColumns = (response: api.PipelineDraftResponse): api.PipelineDraftResponse => ({
      ...response,
      draft: {
        ...response.draft,
        graph: {
          ...response.draft.graph,
          nodes: response.draft.graph.nodes.map((node) =>
            node.node_type === "input.upload" || node.node_type === "table"
              ? { ...node, columns: ["date", "vix"] }
              : node,
          ),
        },
      },
    });
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([]);
    vi.spyOn(api, "previewFile").mockResolvedValue(timePreview);
    vi.spyOn(api, "fetchArmaGarchTransformPreflight").mockResolvedValue({
      schema_version: 1,
      source_row_count: 3,
      analysis_row_count: 2,
      diagnostics: [],
      transform_profiles: {},
      recommendation: { transform_id: "log_return_pct", score: 4, reason: "Full series favors changes." },
      transform_confirmation_required: true,
    });
    vi.spyOn(api, "uploadDataset").mockResolvedValue({ sha256: sha, filename: "vix.csv" });
    vi.spyOn(api, "createGenesisDraft").mockResolvedValue(withColumns(draftResponse("h1")));
    const patch = vi.spyOn(api, "patchDraftNode")
      .mockResolvedValueOnce(withColumns(draftResponse("h2", "configured", "pending")))
      .mockResolvedValueOnce(withColumns(draftResponse("h3", "configured", "configured")));

    render(<GenesisWizard projectRoot="/proj" />);
    chooseDataset("date,vix\n2025-01-02,14.2", "vix.csv");
    fireEvent.click(await findByTestId("genesis-save-table"));
    await waitFor(() => expect(patch).toHaveBeenCalledTimes(1));
    changeField("model type", "time_series.arma_garch");
    await waitFor(() => expectFieldValue("time column", "date"));
    expectFieldValue("value column", "vix");
    fireEvent.click(screen.getByLabelText("confirm drop missing values"));
    fireEvent.click(screen.getByLabelText("confirm transform"));
    expect(getByTestId("genesis-save-model")).toBeEnabled();
    clickByTestId("genesis-save-model");

    await waitFor(() => expect(patch).toHaveBeenCalledTimes(2));
    expect(patch.mock.calls[1]?.[3]).toMatchObject({
      params: {
        model_type: "time_series.arma_garch",
        model_options: {
          time_column: "date",
          value_column: "vix",
          missing_value_policy: "drop_missing_confirmed",
          transform_confirmed: true,
        },
      },
    });
    expect(patch.mock.calls[1]?.[3]?.params?.model_options).not.toHaveProperty("dataset_ref");
    expect(patch.mock.calls[1]?.[3]?.params).not.toHaveProperty("y");
    expect(patch.mock.calls[1]?.[3]?.params).not.toHaveProperty("x");
  });

  it("creates a genesis draft, patches table/model nodes, then validates and executes as genesis", async () => {
    mockGenesisUpload();
    mockTableAndModelPatches();
    vi.spyOn(api, "validatePipelineDraft").mockResolvedValue({
      ok: true,
      status: "valid",
      executable: true,
      checks: [],
      resolved_execution: {
        execution_mode: "genesis",
        genesis: true,
      } as never,
      validated_execution_mode: "genesis",
      validated_draft_hash: "vh1",
      validated_at: "t",
    });
    const executeResult = {
      ok: true,
      run_id: "run_first",
      draft_id: "draft_g1",
      executed_draft_hash: "eh1",
      execution_mode: "genesis",
      produced_lineage: { genesis: true },
      focus: {
        status: "pending_index",
        run_id: "run_first",
        poll: { genesis: true },
      },
    } as api.DraftExecutionResult;
    vi.spyOn(api, "executePipelineDraft").mockResolvedValue(executeResult);
    const onDraftUpdated = vi.fn();
    const onDraftValidated = vi.fn();
    const onDraftExecuting = vi.fn();
    const onDraftExecuted = vi.fn();

    render(
      <GenesisWizard
        projectRoot="/proj"
       
        onDraftUpdated={onDraftUpdated}
        onDraftValidated={onDraftValidated}
        onDraftExecuting={onDraftExecuting}
        onDraftExecuted={onDraftExecuted}
      />,
    );

    chooseDataset("y,x\n1,2", "data.csv");

    await waitFor(() =>
      expect(api.createGenesisDraft).toHaveBeenCalledWith("/proj", {
        upload_sha256: sha,
        filename: "data.csv",
        sheet_names: ["Sheet1"],
        columns: ["y", "x"],
      }),
    );
    expect(onDraftUpdated).toHaveBeenCalledWith(draftResponse("h1"));
    expectFieldValue("dependent variable", "y");
    expectFieldValue("independent variables", "x");
    expectText(/Treat rows as variables and columns as observations/i);
    expectText(/Use the column cards below to add or remove x variables/i);

    clickByTestId("genesis-save-table");
    await waitFor(() =>
      expect(api.patchDraftNode).toHaveBeenNthCalledWith(1, "/proj", "draft_g1", "table_1", {
        params: { sheet_name: "Sheet1", transpose: false },
        columns: ["y", "x"],
      }),
    );

    changeField("model type", "ols");
    clickByTestId("genesis-save-model");
    await waitFor(() =>
      expect(api.patchDraftNode).toHaveBeenNthCalledWith(2, "/proj", "draft_g1", "model_1", {
        params: { model_type: "ols", y: "y", x: ["x"], covariance: "robust" },
      }),
    );

    clickByTestId("genesis-run");
    await waitFor(() =>
      expect(api.validatePipelineDraft).toHaveBeenCalledWith(
        "/proj",
        "draft_g1",
        "genesis",
      ),
    );
    expect(api.executePipelineDraft).toHaveBeenCalledWith("/proj", "draft_g1", {
      validated_draft_hash: "vh1",
      execution_mode: "genesis",
    });
    expect(onDraftValidated).toHaveBeenCalledWith("draft_g1", expect.any(Object));
    expect(onDraftExecuting).toHaveBeenCalledWith("draft_g1");
    expect(onDraftExecuted).toHaveBeenCalledWith(executeResult, "draft_g1");
  });

  it("explicitly clears a previously saved analysis weight when the UI selects none", async () => {
    mockGenesisUpload();
    const savedWithWeight = draftResponse("h3", "configured", "configured");
    const modelNode = savedWithWeight.draft.graph.nodes.find(
      (node) => node.node_id === "model_1" && node.node_type === "model",
    );
    if (!modelNode || modelNode.node_type !== "model") {
      throw new Error("model_1 fixture node is missing");
    }
    modelNode.params = {
      model_type: "ols",
      y: "y",
      x: ["x"],
      covariance: "robust",
      analysis_weight: "x",
    };
    vi.spyOn(api, "patchDraftNode")
      .mockResolvedValueOnce(draftResponse("h2", "configured", "pending"))
      .mockResolvedValueOnce(savedWithWeight)
      .mockResolvedValueOnce(savedWithWeight);

    render(<GenesisWizard projectRoot="/proj" />);
    chooseDataset("y,x\n1,2", "data.csv");
    fireEvent.click(await findByTestId("genesis-save-table"));
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenCalledTimes(1));
    changeField("model type", "ols");
    changeField("analysis weight", "x");
    clickByTestId("genesis-save-model");
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenCalledTimes(2));
    changeField("analysis weight", "");
    clickByTestId("genesis-save-model");

    await waitFor(() =>
      expect(api.patchDraftNode).toHaveBeenNthCalledWith(
        3,
        "/proj",
        "draft_g1",
        "model_1",
        expect.objectContaining({
          params: expect.objectContaining({ analysis_weight: "" }),
        }),
      ),
    );
  });

  it("renders the preview column role picker so x/y can be selected without comma typing", async () => {
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([]);
    vi.spyOn(api, "previewFile").mockResolvedValue({
      ...preview(),
      columnCount: 3,
      columns: [
        ...preview().columns,
        columnFixture("marketing_spend", "numeric", 3, "x"),
      ],
      previewRows: [{ y: 1, x: 2, marketing_spend: 7 }],
      suggestedX: ["x"],
    });
    vi.spyOn(api, "uploadDataset").mockResolvedValue({ sha256: sha, filename: "data.csv" });
    vi.spyOn(api, "createGenesisDraft").mockResolvedValue(
      draftResponse("h1", "pending", "pending"),
    );

    render(
      <GenesisWizard
        projectRoot="/proj"
       
      />,
    );

    chooseDataset("y,x,marketing_spend\n1,2,7", "data.csv");

    expect(await screen.findByLabelText("column selector")).toBeInTheDocument();
    clickByTestId("column-x-marketing_spend");
    expectFieldValue("independent variables", "x, marketing_spend");
  });

  it("patches bound LMM options from the genesis model step", async () => {
    const lmmPreview: api.FilePreview = {
      ...preview(),
      columnCount: 5,
      columns: [
        columnFixture("participant_id", "string", 3, "id"),
        columnFixture("week", "numeric", 3, "time"),
        columnFixture("arm", "string", 2, "x"),
        columnFixture("baseline_score", "numeric", 3, "x"),
        columnFixture("score", "numeric", 3, "y"),
      ],
      previewRows: [{ participant_id: "p1", week: 1, arm: "control", baseline_score: 10, score: 11 }],
      suggestedY: "score",
      suggestedX: ["baseline_score"],
    };
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([]);
    vi.spyOn(api, "previewFile").mockResolvedValue(lmmPreview);
    vi.spyOn(api, "uploadDataset").mockResolvedValue({ sha256: sha, filename: "data.csv" });
    vi.spyOn(api, "createGenesisDraft").mockResolvedValue(draftResponse("h1"));
    mockTableAndModelPatches();

    render(<GenesisWizard projectRoot="/proj" />);
    chooseDataset("score\n11", "data.csv");
    fireEvent.click(await findByTestId("genesis-save-table"));
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenCalledTimes(1));

    changeField("model type", "linear_mixed_effects");
    expect(screen.queryByLabelText("covariance")).not.toBeInTheDocument();
    changeField("LMM subject", "participant_id");
    changeField("LMM time", "week");
    changeField("LMM group", "arm");
    fireEvent.click(screen.getByLabelText("LMM random slope"));
    clickByTestId("genesis-save-model");

    await waitFor(() =>
      expect(api.patchDraftNode).toHaveBeenNthCalledWith(2, "/proj", "draft_g1", "model_1", {
        params: {
          model_type: "linear_mixed_effects",
          y: "score",
          x: ["baseline_score"],
          model_options: {
            subject_id: "participant_id",
            time: "week",
            group: "arm",
            fit_method: "reml",
            random_slope: false,
          },
        },
      }),
    );
  });

  it("renders IV role controls and patches structural IV params into the genesis model node", async () => {
    const ivPreview: api.FilePreview = {
      ...preview(),
      columnCount: 4,
      columns: [
        columnFixture("wage", "numeric", 3, "y"),
        columnFixture("age", "numeric", 3, "x"),
        columnFixture("educ", "numeric", 3, "x"),
        columnFixture("distance_college", "numeric", 3, "x"),
      ],
      previewRows: [{ wage: 10, age: 30, educ: 12, distance_college: 5 }],
      suggestedY: "wage",
      suggestedX: ["age", "educ", "distance_college"],
    };
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([]);
    vi.spyOn(api, "previewFile").mockResolvedValue(ivPreview);
    vi.spyOn(api, "uploadDataset").mockResolvedValue({ sha256: sha, filename: "data.csv" });
    vi.spyOn(api, "createGenesisDraft").mockResolvedValue({
      ...draftResponse("h1"),
      draft: {
        ...draftResponse("h1").draft,
        graph: {
          ...draftResponse("h1").draft.graph,
          nodes: draftResponse("h1").draft.graph.nodes.map((node) =>
            node.node_type === "input.upload"
              ? { ...node, columns: ["wage", "age", "educ", "distance_college"] }
              : node.node_type === "table"
                ? { ...node, columns: ["wage", "age", "educ", "distance_college"] }
                : node,
          ),
        },
      },
    });
    mockTableAndModelPatches();

    render(
      <GenesisWizard
        projectRoot="/proj"
       
      />,
    );

    chooseDataset("wage,age,educ,distance_college\n10,30,12,5", "data.csv");
    fireEvent.click(await findByTestId("genesis-save-table"));
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenCalledTimes(1));

    changeField("model type", "iv_2sls");
    expect(screen.getByLabelText("IV settings")).toBeInTheDocument();
    changeField("role-educ", "endog");
    changeField("role-distance_college", "instrument");
    clickByTestId("genesis-save-model");

    await waitFor(() =>
      expect(api.patchDraftNode).toHaveBeenNthCalledWith(2, "/proj", "draft_g1", "model_1", {
        params: {
          model_type: "iv_2sls",
          y: "wage",
          x: ["age"],
          covariance: "robust",
          iv_endog: ["educ"],
          iv_instruments: ["distance_college"],
        },
      }),
    );
  });

  it("resuming a structural draft round-trips saved params so re-save does not strip them", async () => {
    // B2 regression (2026-07-08): adoptDraft used to restore only
    // y/x/focal/model_type. Resuming an IV draft and pressing Save model then
    // rebuilt params from pristine role state, silently deleting
    // iv_endog/iv_instruments from the saved draft.
    const base = draftResponse("h1", "configured", "configured");
    const ivDraft: api.PipelineDraftResponse = {
      ...base,
      draft: {
        ...base.draft,
        graph: {
          ...base.draft.graph,
          nodes: base.draft.graph.nodes.map((node) =>
            node.node_type === "input.upload" || node.node_type === "table"
              ? { ...node, columns: ["wage", "age", "educ", "distance_college"] }
              : node.node_type === "model"
                ? {
                    ...node,
                    model_type: "iv_2sls",
                    params: {
                      model_type: "iv_2sls",
                      y: "wage",
                      x: ["age"],
                      covariance: "robust",
                      iv_endog: ["educ"],
                      iv_instruments: ["distance_college"],
                    },
                  }
                : node,
          ),
        },
      },
    };
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([
      draftSummaryFixture({ draft_id: "draft_g1", draft_hash: "h1" }),
    ]);
    vi.spyOn(api, "getPipelineDraft").mockResolvedValue(ivDraft);
    const patchSpy = vi.spyOn(api, "patchDraftNode").mockResolvedValue(ivDraft);

    render(<GenesisWizard projectRoot="/proj" />);

    fireEvent.click(
      await findButton("Resume"),
    );
    // The IV role picker must show the saved assignment (endog/instrument
    // restored, and those columns folded back into the UI X list).
    await waitFor(() =>
      expectFieldValue("role-educ", "endog"),
    );
    expectFieldValue("role-distance_college", "instrument");

    clickByTestId("genesis-save-model");
    await waitFor(() =>
      expect(patchSpy).toHaveBeenCalledWith("/proj", "draft_g1", "model_1", {
        params: {
          model_type: "iv_2sls",
          y: "wage",
          x: ["age"],
          covariance: "robust",
          iv_endog: ["educ"],
          iv_instruments: ["distance_college"],
        },
      }),
    );
  });

  it.each([
    ["study.sqlite", "Table", false], ["study.parquet", "Sheet", false], ["study.xlsx", "Sheet", true],
  ])("labels the table choice of %s and offers transpose only where the import allows it", async (filename, label, transposes) => {
    mockGenesisUpload();
    const response = draftResponse("h1");
    const upload = response.draft.graph.nodes.find((node) => node.node_type === "input.upload")!;
    upload.upload = { sha256: sha, filename };
    vi.spyOn(api, "createGenesisDraft").mockResolvedValue(response);
    render(<GenesisWizard projectRoot="/proj" />);
    expect(screen.getByLabelText("Dataset file")).toHaveAttribute("accept", expect.stringContaining(".parquet,.pq,.sqlite"));
    chooseDataset("bytes", filename);
    await findByTestId("genesis-save-table");
    expect(screen.getByLabelText(`${label.toLowerCase()} selector`)).toBeVisible();
    expect(screen.queryByLabelText("transpose") !== null).toBe(transposes);
  });

  it("lets a resumed CSV genesis draft save its table without inventing a sheet name", async () => {
    const base = draftResponse("h1");
    const csvDraft: api.PipelineDraftResponse = {
      ...base,
      draft: {
        ...base.draft,
        graph: {
          ...base.draft.graph,
          nodes: base.draft.graph.nodes.map((node) =>
            node.node_type === "input.upload"
              ? { ...node, sheet_names: [] }
              : node.node_type === "table"
                ? { ...node, params: { sheet_name: undefined, transpose: false } }
                : node,
          ),
        },
      },
    };
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([
      draftSummaryFixture({ draft_id: "draft_g1", draft_hash: "h1" }),
    ]);
    vi.spyOn(api, "getPipelineDraft").mockResolvedValue(csvDraft);
    const patchSpy = vi.spyOn(api, "patchDraftNode").mockResolvedValue(csvDraft);

    render(<GenesisWizard projectRoot="/proj" />);

    fireEvent.click(await findButton("Resume"));
    const saveTable = await findByTestId("genesis-save-table");
    expect(saveTable).toBeEnabled();
    fireEvent.click(saveTable);

    await waitFor(() =>
      expect(patchSpy).toHaveBeenCalledWith("/proj", "draft_g1", "table_1", {
        params: { sheet_name: undefined, transpose: false },
        columns: ["y", "x"],
      }),
    );
  });

  it("patches covariance for ordinary regression genesis models", async () => {
    mockGenesisUpload();
    mockTableAndModelPatches();

    render(
      <GenesisWizard
        projectRoot="/proj"
       
      />,
    );

    chooseDataset("y,x\n1,2", "data.csv");
    fireEvent.click(await findByTestId("genesis-save-table"));
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenCalledTimes(1));

    expect(screen.getByLabelText("covariance")).toBeInTheDocument();
    clickByTestId("genesis-save-model");

    await waitFor(() =>
      expect(api.patchDraftNode).toHaveBeenNthCalledWith(2, "/proj", "draft_g1", "model_1", {
        params: {
          model_type: "auto",
          y: "y",
          x: ["x"],
          covariance: "robust",
        },
      }),
    );
  });

  it("blocks incomplete prediction settings like legacy Submit", async () => {
    mockGenesisUpload();
    vi.spyOn(api, "patchDraftNode")
      .mockResolvedValueOnce(draftResponse("h2", "configured", "pending"));

    render(
      <GenesisWizard
        projectRoot="/proj"
       
      />,
    );

    chooseDataset("y,x\n1,2", "data.csv");
    fireEvent.click(await findByTestId("genesis-save-table"));
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenCalledTimes(1));

    fireEvent.click(screen.getByLabelText("prediction"));
    clickByTestId("genesis-save-model");

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /algorithm/,
    );
    expect(api.patchDraftNode).toHaveBeenCalledTimes(1);
  });

  it("configures survival Cox columns and persists model_options", async () => {
    const survivalPreview: api.FilePreview = {
      ...preview(),
      columnCount: 4,
      columns: [
        columnFixture("duration", "numeric", 3, "y"),
        columnFixture("event", "numeric", 2, "x"),
        columnFixture("group", "string", 2, "x"),
        columnFixture("age", "numeric", 3, "x"),
      ],
      previewRows: [{ duration: 10, event: 1, group: "A", age: 40 }],
      suggestedY: "duration",
      suggestedX: ["age"],
    };
    const withColumns = (response: api.PipelineDraftResponse): api.PipelineDraftResponse => ({
      ...response,
      draft: {
        ...response.draft,
        graph: {
          ...response.draft.graph,
          nodes: response.draft.graph.nodes.map((node) =>
            node.node_type === "input.upload" || node.node_type === "table"
              ? { ...node, columns: ["duration", "event", "group", "age"] }
              : node,
          ),
        },
      },
    });
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([]);
    vi.spyOn(api, "previewFile").mockResolvedValue(survivalPreview);
    vi.spyOn(api, "uploadDataset").mockResolvedValue({ sha256: sha, filename: "survival.csv" });
    vi.spyOn(api, "createGenesisDraft").mockResolvedValue(withColumns(draftResponse("h1")));
    vi.spyOn(api, "patchDraftNode")
      .mockResolvedValueOnce(withColumns(draftResponse("h2", "configured", "pending")))
      .mockResolvedValueOnce(withColumns(draftResponse("h3", "configured", "configured")));

    render(<GenesisWizard projectRoot="/proj" />);
    chooseDataset("duration,event,group,age\n10,1,A,40", "survival.csv");
    fireEvent.click(await findByTestId("genesis-save-table"));
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenCalledTimes(1));

    changeField("model type", "survival_cox");
    expect(screen.getByLabelText("survival event column")).toBeInTheDocument();
    changeField("survival event column", "event");
    changeField("survival group column", "group");
    clickByTestId("genesis-save-model");

    await waitFor(() =>
      expect(api.patchDraftNode).toHaveBeenNthCalledWith(2, "/proj", "draft_g1", "model_1", {
        params: {
          model_type: "survival_cox",
          y: "duration",
          x: ["age"],
          covariance: "robust",
          model_options: {
            event_column: "event",
            group_column: "group",
            ties: "breslow",
          },
        },
      }),
    );
  });

  it("persists quantile defaults and bootstrap configuration", async () => {
    mockGenesisUpload();
    mockTableAndModelPatches();

    render(<GenesisWizard projectRoot="/proj" />);
    chooseDataset("y,x\n1,2", "data.csv");
    fireEvent.click(await findByTestId("genesis-save-table"));
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenCalledTimes(1));

    changeField("model type", "quantile_regression");
    expectFieldValue("quantiles", "0.25, 0.5, 0.75");
    changeField("bootstrap reps", "200");
    clickByTestId("genesis-save-model");

    await waitFor(() =>
      expect(api.patchDraftNode).toHaveBeenNthCalledWith(2, "/proj", "draft_g1", "model_1", {
        params: {
          model_type: "quantile_regression",
          y: "y",
          x: ["x"],
          covariance: "robust",
          model_options: {
            quantiles: [0.25, 0.5, 0.75],
            bootstrap_reps: 200,
            random_state: 0,
          },
        },
      }),
    );
  });

  it("keeps ordinal and multinomial model families selectable with options", async () => {
    mockGenesisUpload();
    vi.spyOn(api, "patchDraftNode").mockResolvedValue(draftResponse("h2", "configured", "pending"));

    render(<GenesisWizard projectRoot="/proj" />);
    chooseDataset("y,x\n1,2", "data.csv");
    fireEvent.click(await findByTestId("genesis-save-table"));
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenCalledTimes(1));

    const modelSelect = screen.getByLabelText("model type");
    expect(screen.getByRole("option", { name: "Ordinal logit" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Multinomial logit" })).toBeInTheDocument();

    fireEvent.change(modelSelect, { target: { value: "ordinal_logit" } });
    expectFieldValue("ordinal model options", '{"optimizer":"bfgs","maxiter":500}');
    fireEvent.change(modelSelect, { target: { value: "multinomial_logit" } });
    expectFieldValue("multinomial model options", '{"maxiter":500}');
  });

  it.each([
    ["ordinal_logit", "ordinal model options", '{"maxiter":', '{"maxiter":500}'],
    ["multinomial_logit", "multinomial model options", '[]', '{"maxiter":500}'],
    ["ordinal_logit", "ordinal model options", '{"link":"probit","link":"logit"}', '{"link":"probit"}'],
    ["ordinal_logit", "ordinal model options", '{"maxiter":1e500}', '{"maxiter":500}'],
    ["quantile_regression", "quantiles", "0.1, miss, 0.9", "0.1, 0.9"],
    ["quantile_regression", "quantiles", "0.5,0.5", "0.5"],
  ])("never saves stale %s options while %s contains %s", async (family, field, invalid, valid) => {
    mockGenesisUpload();
    mockTableAndModelPatches();
    render(<GenesisWizard projectRoot="/proj" />);
    chooseDataset("y,x\n1,2", "data.csv");
    fireEvent.click(await findByTestId("genesis-save-table"));
    await waitFor(() => expect(getByTestId("genesis-save-model")).toBeEnabled());
    changeField("model type", family);
    changeField(field, invalid);
    expectFieldValue(field, invalid);
    expect(screen.getByRole("alert")).toHaveTextContent(/model_options|quantiles/);
    expect(getByTestId("genesis-save-model")).toBeDisabled();
    expect(getByTestId("genesis-run")).toBeDisabled();
    changeField(field, valid);
    expect(screen.queryByRole("alert")).toBeNull();
    clickByTestId("genesis-save-model");
    const options = field === "quantiles" ? {quantiles: valid.split(",").map(Number)} : JSON.parse(valid);
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenLastCalledWith("/proj", "draft_g1", "model_1", {
      params: expect.objectContaining({model_type: family, model_options: expect.objectContaining(options)})}));
  });

  it("patches dCDH and prediction params with the same field names as legacy Submit", async () => {
    const dcdhPreview: api.FilePreview = {
      ...preview(),
      columnCount: 6,
      columns: [
        columnFixture("sales", "numeric", 3, "y"),
        columnFixture("price", "numeric", 3, "x"),
        columnFixture("firm", "string", 3, "id"),
        columnFixture("year", "numeric", 3, "time"),
        columnFixture("treated", "numeric", 2, "x"),
        columnFixture("market", "string", 2, "x"),
      ],
      previewRows: [{ sales: 1, price: 2, firm: "a", year: 2020, treated: 0, market: "n" }],
      suggestedY: "sales",
      suggestedX: ["price", "firm", "year", "treated", "market"],
    };
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([]);
    vi.spyOn(api, "previewFile").mockResolvedValue(dcdhPreview);
    vi.spyOn(api, "uploadDataset").mockResolvedValue({ sha256: sha, filename: "data.csv" });
    vi.spyOn(api, "createGenesisDraft").mockResolvedValue(draftResponse("h1"));
    mockTableAndModelPatches();

    render(
      <GenesisWizard
        projectRoot="/proj"
       
      />,
    );

    chooseDataset("sales,price,firm,year,treated,market\n1,2,a,2020,0,n", "data.csv");
    fireEvent.click(await findByTestId("genesis-save-table"));
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenCalledTimes(1));

    changeField("model type", "dcdh");
    expectFieldValue("independent variables", "");
    changeField("independent variables", "price, market");
    changeField("dcdh-entity", "firm");
    changeField("dcdh-time", "year");
    changeField("dcdh-treatment-path", "treated");
    changeField("dcdh-cluster-var", "market");
    changeField("frequency weight", "price");
    changeField("analysis weight", "treated");
    changeField("sampling weight", "market");
    fireEvent.click(screen.getByLabelText("prediction"));
    changeField("algorithm", "prediction_ridge");
    changeField("cv_folds", "7");
    changeField("data structure", "iid");
    changeField("sampling", "smote");
    clickByTestId("genesis-save-model");

    await waitFor(() =>
      expect(api.patchDraftNode).toHaveBeenNthCalledWith(2, "/proj", "draft_g1", "model_1", {
        params: {
          model_type: "dcdh",
          y: "sales",
          x: ["price", "market"],
          entity_col: "firm",
          time_col: "year",
          treatment_path_col: "treated",
          cs_cluster_var: "market",
          frequency_weight: "price",
          analysis_weight: "treated",
          sampling_weight: "market",
          prediction_model_type: "prediction_ridge",
          prediction_cv_folds: 7,
          prediction_sampling_method: "smote",
          prediction_data_structure: "iid",
          prediction_final_holdout_fraction: 0.2,
          prediction_shuffle: true,
        },
      }),
    );
  });
});


/**
 * GenesisWizard is the entry point a user actually reaches from "Import data
 * and create analysis". RunForm imports the same controls and looks almost
 * identical, and wiring only RunForm left these controls unreachable in the
 * product while every component test and every RunForm test stayed green --
 * the failure was visible only in a browser. These assertions exist so the
 * same mistake fails here instead.
 */
describe("GenesisWizard exposes the v1.8.7 declarations", () => {
  async function reachModelStep() {
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([]);
    vi.spyOn(api, "previewFile").mockResolvedValue(preview());
    vi.spyOn(api, "uploadDataset").mockResolvedValue({ sha256: sha, filename: "d.csv" });
    vi.spyOn(api, "createGenesisDraft").mockResolvedValue(draftResponse("h1"));
    const patch = vi.spyOn(api, "patchDraftNode")
      .mockResolvedValue(draftResponse("h2", "configured", "pending"));

    render(<GenesisWizard projectRoot="/proj" />);
    chooseDataset("y,x\n1,2\n3,4", "d.csv");
    fireEvent.click(await findByTestId("genesis-save-table"));
    await waitFor(() => expect(patch).toHaveBeenCalled());
  }

  it("persists NB1 options from the current genesis path", async () => {
    await reachModelStep();
    changeField("model type", "negative_binomial");
    changeField("Dispersion", "constant");
    clickByTestId("genesis-save-model");
    await waitFor(()=>expect(api.patchDraftNode).toHaveBeenLastCalledWith(
      "/proj","draft_g1","model_1",{params:expect.objectContaining({
        model_type:"negative_binomial",model_options:{dispersion:"constant"}})}));
  });

  it("blocks missing GLM alpha then saves the explicit value", async () => {
    await reachModelStep();
    changeField("model type", "glm:negative_binomial");
    expect(getByTestId("genesis-save-model")).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent("explicit finite positive alpha");
    changeField("Fixed alpha", "1");
    clickByTestId("genesis-save-model");
    await waitFor(()=>expect(api.patchDraftNode).toHaveBeenLastCalledWith(
      "/proj","draft_g1","model_1",{params:expect.objectContaining({
        model_type:"glm:negative_binomial",model_options:{alpha:1}})}));
  });

  it("renders the survey design controls with options taken from capabilities", async () => {
    await reachModelStep();
    fireEvent.change(await screen.findByLabelText("model type"), { target: { value: "ols" } });
    await waitFor(() => {
      expect(screen.getByLabelText("Complex survey design")).toBeInTheDocument();
    });
    const replicate = screen.getByLabelText("Survey replicate type") as HTMLSelectElement;
    expect([...replicate.options].map((o) => o.value).filter(Boolean)).toEqual([
      "brr",
      "jackknife",
    ]);
  });

  it("omits unselected survey options instead of submitting invalid empty choices", async () => {
    await reachModelStep();
    changeField("model type", "ols");
    changeField("Survey PSU", "x");
    changeField("sampling weight", "x");
    clickByTestId("genesis-save-model");
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenLastCalledWith(
      "/proj", "draft_g1", "model_1", {params: {
        model_type: "ols", y: "y", x: ["x"], survey_psu_col: "x", sampling_weight: "x",
      }}));
  });

  it("removes a previous design from the saved revision when a user clears it", async () => {
    await reachModelStep();
    const weighted = draftResponse("weighted", "configured", "configured");
    const node = weighted.draft.graph.nodes.find(n => n.node_type === "model");
    if (node?.node_type !== "model") throw Error("Missing model in the fixture");
    Object.assign(node.params, {survey_psu_col: "x", survey_df: "design_minus_p", by_group: "y"});
    vi.mocked(api.patchDraftNode).mockResolvedValueOnce(weighted);
    vi.spyOn(api, "patchPipelineDraftParams").mockResolvedValue(draftResponse("plain", "configured", "configured"));
    changeField("model type", "ols");
    changeField("Survey PSU", "x");
    changeField("Survey degrees of freedom", "design_minus_p");
    clickByTestId("genesis-save-model");
    await waitFor(() => expect(getByTestId("genesis-run")).toBeEnabled());
    changeField("Survey degrees of freedom", "");
    changeField("Survey PSU", "");
    clickByTestId("genesis-save-model");
    await waitFor(() => expect(api.patchPipelineDraftParams).toHaveBeenCalledWith(
      "/proj", "draft_g1", {model_node_id: "model_1", base_draft_hash: "weighted",
        params: {model_type: "ols", y: "y", x: ["x"], covariance: "robust", by_group: "y"}}));
  });

  it("clears a stale server error when the model is edited", async () => {
    await reachModelStep();
    vi.mocked(api.patchDraftNode).mockRejectedValueOnce(new Error("Check maxiter."));
    changeField("model type", "ordinal_logit");
    clickByTestId("genesis-save-model");
    expect(await screen.findByRole("alert")).toHaveTextContent("Check maxiter.");
    changeField("ordinal model options", '{"maxiter":900}');
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it.each(["frequency", "analysis", "sampling"])("omits the %s weight after a rejected first save and correction", async kind => {
    await reachModelStep();
    changeField("model type", "ordinal_logit");
    changeField(kind + " weight", "x");
    vi.mocked(api.patchDraftNode).mockRejectedValueOnce(new Error("Remove " + kind + "_weight"));
    clickByTestId("genesis-save-model");
    expect(await screen.findByRole("alert")).toHaveTextContent(kind + "_weight");
    changeField(kind + " weight", "");
    clickByTestId("genesis-save-model");
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenCalledTimes(3));
    expect(vi.mocked(api.patchDraftNode).mock.calls[2][3].params).not.toHaveProperty(kind + "_weight");
  });

  it("removes deselected prediction, focal and cluster fields on a resumed model", async () => {
    const saved = draftResponse("resumed", "configured", "configured");
    const node = saved.draft.graph.nodes.find(n => n.node_type === "model");
    if (node?.node_type !== "model") throw Error("Missing model in the fixture");
    Object.assign(node.params, {covariance: "clustered", entity_col: "x", focal_x: ["x"],
      prediction_model_type: "prediction_ridge", prediction_cv_folds: 7, prediction_data_structure: "iid",
      prediction_final_holdout_fraction: 0.2, prediction_shuffle: true});
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([draftSummaryFixture({draft_id: "draft_g1"})]);
    vi.spyOn(api, "getPipelineDraft").mockResolvedValue(saved);
    vi.spyOn(api, "patchDraftNode").mockResolvedValue(saved);
    vi.spyOn(api, "patchPipelineDraftParams").mockResolvedValue(draftResponse("plain", "configured", "configured"));
    render(<GenesisWizard projectRoot="/proj" />);
    fireEvent.click(await findButton("Resume"));
    expect(await screen.findByLabelText("prediction")).toBeChecked();
    fireEvent.click(screen.getByLabelText("prediction"));
    expect(screen.getByLabelText("x")).toBeChecked();
    fireEvent.click(screen.getByLabelText("x"));
    changeField("covariance", "robust");
    clickByTestId("genesis-save-model");
    await waitFor(() => expect(api.patchPipelineDraftParams).toHaveBeenCalledWith(
      "/proj", "draft_g1", {model_node_id: "model_1", base_draft_hash: "resumed",
        params: {model_type: "ols", y: "y", x: ["x"], covariance: "robust"}}));
  });

  it("names weights an object-only model cannot use and preserves them on returning", async () => {
    await reachModelStep();
    changeField("model type", "ols");
    changeField("analysis weight", "x");
    changeField("model type", "time_series.arma_garch");
    expect(screen.getByRole("alert")).toHaveTextContent(/analysis_weight.*x/);
    expect(getByTestId("genesis-save-model")).toBeDisabled();
    changeField("model type", "ols");
    expectFieldValue("analysis weight", "x");
  });

  it("sends provided weights as a column list on a resumed survey", async () => {
    const saved = draftResponse("provided", "configured", "configured");
    const node = saved.draft.graph.nodes.find(n => n.node_type === "model");
    if (node?.node_type !== "model") throw Error("Missing model in the fixture");
    Object.assign(node.params, {survey_psu_col: "x", survey_replicate_type: "provided",
      survey_replicate_weights: ["x", "y"]});
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([draftSummaryFixture({draft_id: "draft_g1"})]);
    vi.spyOn(api, "getPipelineDraft").mockResolvedValue(saved);
    vi.spyOn(api, "patchDraftNode").mockResolvedValue(saved);
    render(<GenesisWizard projectRoot="/proj" />);
    fireEvent.click(await findButton("Resume"));
    fireEvent.click(await findByTestId("genesis-save-model"));
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenCalledWith("/proj", "draft_g1", "model_1", {
      params: expect.objectContaining({survey_replicate_weights: ["x", "y"]})}));
  });

  it("keeps the design controls off families whose engine refuses a sampling weight", async () => {
    /**
     * `cs_did` is not in the server's `sampling_weight_families`.  Offering it a
     * design would produce a run the engine rejects for a reason nothing on the
     * form explains.
     */
    await reachModelStep();
    fireEvent.change(await screen.findByLabelText("model type"), { target: { value: "cs_did" } });
    await waitFor(() => {
      expect(screen.queryByLabelText("Complex survey design")).not.toBeInTheDocument();
    });
  });

  it("keeps a declared PSU visible until the user resolves a changed model", async () => {
    await reachModelStep();
    changeField("model type", "ols");
    changeField("Survey PSU", "x");
    changeField("model type", "negative_binomial");
    expect(screen.getByRole("alert")).toHaveTextContent(/survey_psu_col.*x/);
    expect(getByTestId("genesis-save-model")).toBeDisabled();
    changeField("model type", "ols");
    expect(screen.getByLabelText("Survey PSU")).toHaveValue("x");
    changeField("model type", "negative_binomial");
    clickButton("Clear survey settings");
    expect(getByTestId("genesis-save-model")).toBeEnabled();
    changeField("model type", "ols");
    expect(screen.getByLabelText("Survey PSU")).toHaveValue("");
  });

  it.each(["clustered", "robust"])("asks before replacing a chosen %s covariance with design-based inference", async (choice) => {
    await reachModelStep();
    changeField("model type", "ols");
    changeField("covariance", choice);
    expectFieldValue("covariance", choice);
    changeField("Survey strata", "x");
    expect(screen.getByRole("alert")).toHaveTextContent("covariance = " + choice);
    expect(getByTestId("genesis-save-model")).toBeDisabled();
    clickButton("Use design-based variance");
    clickByTestId("genesis-save-model");
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenLastCalledWith(
      "/proj", "draft_g1", "model_1", {params: expect.objectContaining({survey_strata_col: "x"})}));
    const calls = vi.mocked(api.patchDraftNode).mock.calls;
    expect(calls[calls.length - 1][3].params).not.toHaveProperty("covariance");
  });

  it("renders the ANOVA controls with no preset sums-of-squares type", async () => {
    await reachModelStep();
    fireEvent.change(await screen.findByLabelText("model type"), {
      target: { value: "anova" },
    });
    await waitFor(() => {
      expect(screen.getByLabelText("ANOVA settings")).toBeInTheDocument();
    });
    expect((screen.getByLabelText("ANOVA sums of squares") as HTMLSelectElement).value).toBe("");
  });

  it("shows why the run started from the form produced no model", () => {
    const { rerender } = render(<GenesisWizard projectRoot="/proj" />);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    rerender(<GenesisWizard projectRoot="/proj" runFailure="HC3 standard errors do not exist: data row 7." />);
    expect(screen.getByRole("alert")).toHaveTextContent("data row 7");
  });
});

describe("GenesisWizard fits a DID without covariates", () => {
  const names = ["state", "year", "first_treated_year", "policy_intensity", "outcome"];
  async function openModel() {
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([]);
    vi.spyOn(api, "previewFile").mockResolvedValue({
      ...preview(), suggestedY: "outcome", suggestedX: names.slice(1, 4),
      columns: names.map((name) => columnFixture(name, "numeric", 3, "x")),
    });
    vi.spyOn(api, "uploadDataset").mockResolvedValue({ sha256: sha, filename: "panel.csv" });
    vi.spyOn(api, "createGenesisDraft").mockResolvedValue(draftResponse("first"));
    mockTableAndModelPatches();
    render(<GenesisWizard projectRoot="/proj" />);
    chooseDataset(names.join(","), "panel.csv");
    fireEvent.click(await findByTestId("genesis-save-table"));
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenCalledTimes(1));
  }

  it.each(["did", "cs_did", "sa_did"])("saves %s from its roles and adds no covariate by itself", async (family) => {
    await openModel();
    const suggested = "year, first_treated_year, policy_intensity";
    expectFieldValue("independent variables", suggested);
    changeField("model type", family);
    expectFieldValue("independent variables", "");
    const save = getByTestId("genesis-save-model");
    expect(save).toBeDisabled();
    changeField("did-entity", "state");
    changeField("did-time", "year");
    expect(save).toBeDisabled();
    changeField("did-cohort", "first_treated_year");
    expect(save).toBeEnabled();
    fireEvent.click(save);
    await waitFor(() => expect(api.patchDraftNode).toHaveBeenLastCalledWith("/proj", "draft_g1", "model_1", {
      params: expect.objectContaining({ model_type: family, y: "outcome", x: [], entity_col: "state", time_col: "year" }),
    }));
  });

  it("keeps covariates the user chose and restores the suggestion for a regression", async () => {
    await openModel();
    changeField("model type", "cs_did");
    changeField("model type", "ols");
    expectFieldValue("independent variables", "year, first_treated_year, policy_intensity");
    changeField("independent variables", "policy_intensity");
    changeField("model type", "sa_did");
    expectFieldValue("independent variables", "policy_intensity");
    changeField("model type", "ols");
    changeField("independent variables", "");
    expect(getByTestId("genesis-save-model")).toBeDisabled();
  });
});
