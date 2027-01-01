import { changeField, clickButton, findButton, getButton, getByTestId } from "../fixtures/testControls";
import * as dataApi from "../dataView/dataViewApi";
import { act, fireEvent, render, screen, waitFor, cleanup } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { OperationsPanel } from "./OperationsPanel";
import { ManualReportPanel } from "./ManualReportPanel";
import * as api from "./manualApi";
import { useReportVersions } from "../report/ReportVersions";
vi.mock("./manualApi", async (original) => ({ ...await original<typeof api>(), catalog: vi.fn(), execute: vi.fn(), reportDraft: vi.fn(), reportHistory: vi.fn(), saveReport: vi.fn() }));
vi.mock("../dataView/dataViewApi", () => ({ listDatasets: vi.fn(async () => [{ node_id: "data", label: "Input" }]), fetchDatasetPage: vi.fn(async (_root: string, run_id: string, node_id: string) => ({ run_id, node_id, artifact_id: "input.csv", columns: ["x"] })) }));
const operation = { id: "test.example", name: "Example", category: "test", summary: "Example test", spec_schema: { type: "object", properties: { options: { type: "object" } }, required: ["options"] }, execution: { kind: "workflow" }, availability: { status: "available" } };
const preview = { request_id: "request-frozen", preview_id: "preview-frozen", fingerprint: "sha256:frozen", status: "awaiting_confirmation", expected_effect: ["Read data"], risks: [], steps: [] };
const draft = { run_id: "run", title: "Evidence report", text: "Computed findings", source_fingerprint: "sha256:original", facts: [{ id: "fact1", label: "N", value: 80, field: "n", source: { run_id: "run" } }], figures: [], limitations: [] };
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.catalog).mockResolvedValue({ operations: [operation] } as never);
  vi.mocked(api.execute).mockResolvedValue(preview as never);
  vi.mocked(api.reportDraft).mockResolvedValue(draft as never);
  vi.mocked(api.reportHistory).mockResolvedValue({ reports: [] } as never);
});
afterEach(cleanup);
type PanelOptions = Partial<Parameters<typeof OperationsPanel>[0]>;

function panel(options: PanelOptions) {
  return <OperationsPanel projectRoot="/test" runId="run" models={[]} onClose={vi.fn()}
    onRefresh={vi.fn()} onOpenRun={vi.fn()} onDedicated={vi.fn()} {...options} />;
}

function operations(options: PanelOptions = {}) {
  return render(panel(options));
}

async function add() {
  await findButton(/^Example$/);
  await waitFor(() => expect(screen.getByLabelText("Analysis target")).toHaveValue("0"));
  clickButton(/^Example$/);
}
function addOption() {changeField("Step 1.options new field name", "alpha");clickButton("Add Step 1.options field");}
it("offers resume only on an approved receipt and reuses its identity", async () => {
  vi.mocked(api.execute)
    .mockResolvedValueOnce({ ...preview, status: "pending" } as never)
    .mockResolvedValueOnce({ ...preview, status: "pending", next_actions: ["resume_in_workbench"] } as never)
    .mockResolvedValueOnce({ ...preview, status: "completed" } as never);
  operations();
  await add();
  const show = getButton("Preview analysis");
  fireEvent.click(show);
  expect(await screen.findByRole("heading", { name: "Pending" })).toHaveFocus();
  expect(screen.queryByRole("button", { name: "Resume analysis" })).toBeNull();
  fireEvent.click(show);
  fireEvent.click(await findButton("Resume analysis"));
  expect(await screen.findByRole("heading", { name: "Completed" })).toHaveFocus();
  expect(screen.queryByRole("button", { name: "Confirm analysis" })).toBeNull();
  const { request_id, preview_id, fingerprint } = preview;
  expect(vi.mocked(api.execute).mock.calls[2][1]).toEqual({ mode: "confirm", request_id, preview_id, fingerprint });
});

it("says in English which kind of answer a required field needs and clears it once answered", async () => {
  vi.mocked(api.catalog).mockResolvedValue({ operations: [{ ...operation, spec_schema: { type: "object",
    properties: { method: { type: "string", enum: ["one", "two"] }, name: { type: "string" } }, required: ["method", "name"] } }] } as never);
  operations();
  await add();
  clickButton("Preview analysis");
  const method = screen.getByLabelText<HTMLSelectElement>("Step 1.method");
  const name = screen.getByLabelText<HTMLInputElement>("Step 1.name");
  expect(method.validationMessage).toBe("Choose an option.");
  expect(name.validationMessage).toBe("Fill in this field.");
  expect(api.execute).not.toHaveBeenCalled();
  changeField("Step 1.method", '"one"');
  changeField("Step 1.name", "x");
  clickButton("Preview analysis");
  await waitFor(() => expect(api.execute).toHaveBeenCalledOnce());
});

it("keeps the step's form in place while the source is read again after a run", async () => {
  vi.mocked(api.execute).mockResolvedValueOnce(preview as never).mockResolvedValueOnce({ ...preview, status: "completed" } as never);
  operations();
  await add();
  clickButton("Preview analysis");
  const confirm = await findButton("Confirm analysis");
  vi.mocked(api.catalog).mockReturnValue(new Promise(() => {}));
  const reads = vi.mocked(api.catalog).mock.calls.length;
  fireEvent.click(confirm);
  await screen.findByRole("heading", { name: "Completed" });
  await waitFor(() => expect(vi.mocked(api.catalog).mock.calls.length).toBeGreaterThan(reads));
  expect(screen.getByRole("article", { name: "Step 1: Example" })).toBeInTheDocument();
  expect(getButton("Preview analysis")).toBeDisabled();
});

it("confirms only frozen tokens and invalidates confirmation on structure changes",async()=>{
  operations();
  await add();
  clickButton("Preview analysis");
  fireEvent.click(await findButton("Confirm analysis"));
  await waitFor(() => expect(api.execute).toHaveBeenCalledTimes(2));
  expect(vi.mocked(api.execute).mock.calls[1][1]).toEqual({ mode: "confirm", request_id: "request-frozen", preview_id: "preview-frozen", fingerprint: "sha256:frozen" });
  addOption();
  expect(screen.queryByRole("button", { name: "Confirm analysis" })).toBeNull();
});
it("blocks incomplete typed values and preserves the request id for network retry",async()=>{
  vi.mocked(api.execute).mockRejectedValueOnce(new Error("Network interrupted")).mockResolvedValue(preview as never);
  operations();
  await add();
  addOption();
  clickButton("Preview analysis");
  expect(api.execute).not.toHaveBeenCalled();
  changeField("Step 1.options.alpha value type", "1");
  changeField("Step 1.options.alpha", "0.05");
  clickButton("Preview analysis");
  await screen.findByText("Network interrupted");
  clickButton("Preview analysis");
  await findButton("Confirm analysis");
  expect(vi.mocked(api.execute).mock.calls[0][1]).toEqual(vi.mocked(api.execute).mock.calls[1][1]);
});
it("target changes discard the preview and its editable steps", async () => {
  operations();
  await add();
  clickButton("Preview analysis");
  await findButton("Confirm analysis");
  changeField("Analysis target", "");
  expect(screen.queryByRole("button", { name: "Confirm analysis" })).toBeNull();
  expect(screen.queryByLabelText("Step 1.options")).toBeNull();
  await waitFor(() => expect(screen.queryByText("Loading operations…")).toBeNull());
});
it("publishes a saved revision only to readers of the same project and run", async () => {
  function Count({ root, run }: { root: string; run: string }) {
    const { versions } = useReportVersions(root, run, []);
    return <output data-testid={root + run}>{versions.filter((v) => v.kind === "written").length}</output>;
  }
  vi.mocked(api.saveReport).mockImplementationOnce(async (_root, _run, body) => ({
    record: { ...draft, ...body, revision_number: 1, created_at: "2026-10-09", author: "user" },
  } as never));
  render(<><ManualReportPanel projectRoot="/test" runId="run" />
    <Count root="/test" run="run" /><Count root="/other" run="run" /><Count root="/test" run="other" /></>);
  await screen.findByDisplayValue("Evidence report");
  clickButton("Save manual report");
  await screen.findByText("Saved · revision 1");
  expect(getByTestId("/testrun")).toHaveTextContent("1");
  expect(getByTestId("/otherrun")).toHaveTextContent("0");
  expect(getByTestId("/testother")).toHaveTextContent("0");
  expect(api.reportHistory).toHaveBeenCalledTimes(3);
});

it("saves immutable evidence references and creates a linked report revision", async () => {
  vi.mocked(api.saveReport).mockImplementation(async (_root, _run, body) => ({ record: { ...draft, ...body, id: body.id, revision_number: body.parent_report_id ? 2 : 1, created_at: "2026-10-09", author: "user" } } as never));
  render(<ManualReportPanel projectRoot="/test" runId="run"/>);
  await screen.findByDisplayValue("Evidence report");
  clickButton("Edit text");
  changeField("Report text", "My interpretation");
  clickButton("Save manual report");
  await screen.findByText("Saved · revision 1");
  clickButton("Evidence");
  const evidenceList = screen.getByText(/Computed evidence/).closest("details")!;
  expect(screen.queryByRole("checkbox")).toBeNull();
  evidenceList.open = true;
  fireEvent(evidenceList, new Event("toggle"));
  expect(await screen.findByRole("checkbox")).toBeDisabled();
  const first = vi.mocked(api.saveReport).mock.calls[0][2];
  expect(first).toMatchObject({ title: "Evidence report", text: "My interpretation", source_fingerprint: "sha256:original", fact_ids: ["fact1"], figure_ids: [] });
  expect(first).not.toHaveProperty("facts");
  expect(screen.getByRole("link", { name: "Export DOCX" })).toHaveAttribute("href", expect.stringContaining("format=docx"));
  changeField("Report text", "Revised interpretation");
  clickButton("Save report revision");
  await screen.findByText("Saved · revision 2");
  expect(vi.mocked(api.saveReport).mock.calls[1][2]).toMatchObject({ parent_report_id: first.id, text: "Revised interpretation" });
});
it("keeps typed union values consistent after deleting an earlier rule",async()=>{
  vi.mocked(api.catalog).mockResolvedValue({ operations: [{ ...operation, spec_schema: { type: "object", properties: { rules: { type: "array", items: { type: "object", required: ["from"], properties: { from: { anyOf: [{ type: "string" }, { type: "number" }] } } } } }, required: ["rules"] } }] } as never);
  operations();
  await add();
  for (const [index, value] of ["first", "second"].entries()) {
    clickButton("Add Step 1.rules item");
    changeField(`Step 1.rules[${index + 1}].from value type`, "0");
    fireEvent.change(screen.getByLabelText(`Step 1.rules[${index + 1}].from`), { target: { value } });
}
  clickButton("Remove Step 1.rules item 1");
  expect(screen.getByLabelText("Step 1.rules[1].from")).toHaveValue("second");
  clickButton("Preview analysis");
  await findButton("Confirm analysis");
  expect(vi.mocked(api.execute).mock.calls[0][1].steps?.[0].spec).toEqual({ rules: [{ from: "second" }] });
});
it('passes a selected producer binding through preview and refuses a deleted producer',async()=>{
  vi.mocked(api.catalog).mockResolvedValue({operations:[{...operation,spec_schema:{...operation.spec_schema,additionalProperties:false}}]} as never);
  operations();await add();clickButton('Add a step');clickButton(/^Example$/);
  const select=screen.getByLabelText('Step 2 dataset producer') as HTMLSelectElement;
  fireEvent.change(select,{target:{value:select.options[1].value}});
  clickButton('Preview analysis');await findButton('Confirm analysis');
  const steps=vi.mocked(api.execute).mock.calls[0][1].steps as {step_id:string;spec:Record<string,unknown>}[];
  expect(steps[1].spec.source).toEqual({from_step:steps[0].step_id,output:'produced_dataset'});
  clickButton('Remove step 1');
  clickButton('Preview analysis');
  expect(screen.getByRole('alert')).toHaveTextContent('dataset producer no longer exists');expect(api.execute).toHaveBeenCalledTimes(1);
});
it('selects an earlier model branch and removes a stale explicit owner run',async()=>{
  const branch = {type: 'object', required: ['branch_id'], additionalProperties: false, properties: {branch_id: {type: 'string'}}};
  const producer = {...operation, spec_schema: {type: 'object', required: ['branches'], additionalProperties: false, properties: {branches: {type: 'array', items: branch}}}};
  const consumer={...operation,id:'postestimation.example',name:'Model test',spec_schema:{type:'object',required:['model_ref'],additionalProperties:false,properties:{model_ref:{type:'string'},model_run_id:{type:'string'}}}};
  vi.mocked(api.catalog).mockResolvedValue({operations:[producer,consumer]} as never);
  operations();await add();clickButton('Add Step 1.branches item');changeField('Step 1.branches[1].branch_id', 'fit');
  clickButton('Add a step');clickButton(/^Model test$/);changeField('Step 2 optional field', 'model_run_id');changeField('Step 2.model_run_id', 'stale-owner');
  const select=screen.getByLabelText('Step 2 model producer') as HTMLSelectElement;fireEvent.change(select,{target:{value:select.options[1].value}});
  clickButton('Preview analysis');await findButton('Confirm analysis');
  const steps=vi.mocked(api.execute).mock.calls[0][1].steps as {step_id:string;spec:Record<string,unknown>}[];
  expect(steps[1].spec.model_ref).toBe(`step:${steps[0].step_id}:fit`);expect(steps[1].spec).not.toHaveProperty('model_run_id');
});

it('keeps dedicated navigation on the explicitly selected target and explains mismatches',async()=>{
 const onDedicated=vi.fn();
 vi.mocked(api.catalog).mockResolvedValue({operations:[{...operation,id:'code.execute',name:'Run code',target_requirements:['dataset_node','risk_authorization'],execution:{kind:'dedicated'}}]} as never);
 operations({models:[{runId:'other',nodeId:'model:ols',label:'OLS'}], onDedicated});
 await waitFor(()=>expect(screen.getByLabelText('Analysis target')).toHaveValue('0'));
 fireEvent.click(await findButton(/Run code/));
 expect(onDedicated).toHaveBeenCalledWith(expect.objectContaining({id:'code.execute'}),{kind:'dataset_node',run_id:'run',node_id:'data',artifact_id:'input.csv'});
 changeField('Analysis target', '1');
 await waitFor(()=>expect(getButton(/Run code/)).toBeDisabled());
 expect(getButton(/Run code/)).toHaveTextContent('Select a dataset target first.');
});
it('retains the original target and receipt when execution refresh selects a new run',async()=>{
 vi.mocked(api.execute).mockResolvedValue({...preview,status:'completed'} as never);
 const props={projectRoot:'/test',models:[],onClose:vi.fn(),onRefresh:vi.fn(),onOpenRun:vi.fn(),onDedicated:vi.fn()};
 const view=render(<OperationsPanel {...props} runId="original"/>);await add();
 clickButton('Preview analysis');await screen.findByRole('heading',{name:'Completed'});
 view.rerender(<OperationsPanel {...props} runId="newly-created" models={[{runId:'newly-created',nodeId:'model:iv',label:'IV'}]}/>);
 await waitFor(()=>expect(screen.getByLabelText('Analysis target')).toHaveTextContent('IV'));
 expect(screen.getByRole('heading',{name:'Completed'})).toBeVisible();
 expect(vi.mocked(api.catalog).mock.calls.some(([,target]) => target?.kind === 'dataset_node' && target.run_id === 'original')).toBe(true);
 expect(api.execute).toHaveBeenCalledOnce();
});

it("opens the exact result node even when it shares the source run", async () => {
  const onOpenRun = vi.fn();
  vi.mocked(api.execute).mockResolvedValue({...preview, status:"completed", steps:[{
    step_id:"fit", operation_id:operation.id, status:"completed", artifact_refs:[],
    node_refs:[{run_id:"run", node_id:"native-result:fit-2"}],
  }]} as never);
  operations({onOpenRun});
  await add();
  clickButton("Preview analysis");
  fireEvent.click(await findButton("Open result"));
  expect(onOpenRun).toHaveBeenCalledWith("run", "native-result:fit-2");
});

it("binds an inline model test to its owner rather than the first dataset", async () => {
  operations({
    models: [{runId:"source",nodeId:"model:ols_1",label:"OLS"}],
    initialTarget: {kind:"model_node",run_id:"source",node_id:"model:ols_1"},
  });
  await waitFor(()=>expect(screen.getByLabelText("Analysis target")).toHaveValue("1"));
  await waitFor(()=>expect(api.catalog).toHaveBeenLastCalledWith("/test",{kind:"model_node",run_id:"source",node_id:"model:ols_1"}));
  expect(dataApi.fetchDatasetPage).not.toHaveBeenCalled();
});

it("offers the columns of the table a model was estimated on", async () => {
  vi.mocked(api.catalog).mockResolvedValue({ model_columns: ["wage", "education"], operations: [{ ...operation, spec_schema: {
    type: "object", required: ["design"], properties: { design: { type: "array", minItems: 1, items: { type: "string" } } } } }] } as never);
  operations({
    models: [{runId:"source",nodeId:"model:ols_1",label:"OLS"}],
    initialTarget: {kind:"model_node",run_id:"source",node_id:"model:ols_1"},
  });
  fireEvent.click(await findButton(/^Example$/));
  clickButton("education");
  clickButton("Preview analysis");
  await waitFor(() => expect(vi.mocked(api.execute).mock.calls[0][1]).toMatchObject({ steps: [{ spec: { design: ["education"] } }] }));
});

it("reopens a saved analysis as an editable preview on its original dataset", async () => {
  const target = {kind:"dataset_node" as const, run_id:"original", node_id:"data", artifact_id:"input.csv"};
  const spec = {options:{alpha:0.5}};
  operations({runId:"another", replay:{target, operationId:operation.id, spec}});
  await waitFor(() => expect(screen.getByLabelText("Analysis target")).toHaveValue("0"));
  expect(api.execute).not.toHaveBeenCalled();
  fireEvent.click(await findButton("Preview analysis"));
  await findButton("Confirm analysis");
  expect(vi.mocked(api.execute).mock.calls[0][1]).toMatchObject({
    mode:"preview", target, steps:[{operation_id:operation.id, spec}],
  });
});

it("keeps a saved analysis unbound when its original source is missing", async () => {
  const target = {kind:"dataset_node" as const, run_id:"original", node_id:"missing", artifact_id:"input.csv"};
  operations({runId:"another", replay:{target, operationId:operation.id, spec:{options:{}}}});
  expect(await screen.findByRole("alert")).toHaveTextContent("Saved analysis source is unavailable");
  expect(screen.getByLabelText("Analysis target")).toHaveValue("");
  expect(getButton("Preview analysis")).toBeDisabled();
  expect(api.execute).not.toHaveBeenCalled();
});

it.each([{run_id: "other"}, {node_id: "other"}, {artifact_id: "replaced"}])(
  "blocks a replay when the returned page has a different owner or artifact %j",
  async mismatch => {
    const target = {kind:"dataset_node" as const, run_id:"run", node_id:"data", artifact_id:"input.csv"};
    vi.mocked(dataApi.fetchDatasetPage).mockResolvedValueOnce({...target, ...mismatch, columns:["x"]} as never);
    operations({replay:{target, operationId:operation.id, spec:{options:{}}}});
    expect(await screen.findByRole("alert")).toHaveTextContent("dataset has changed");
    expect(getButton("Preview analysis")).toBeDisabled();
    expect(api.catalog).not.toHaveBeenCalled();
    expect(api.execute).not.toHaveBeenCalled();
  },
);

it("leaves a missing explicit target unbound after a default selection", async () => {
  const view = operations();
  await add();
  clickButton("Preview analysis");
  await findButton("Confirm analysis");
  view.rerender(panel({initialTarget: null}));
  expect(await screen.findByRole("alert")).toHaveTextContent("target is unavailable");
  expect(screen.getByLabelText("Analysis target")).toHaveValue("");
  expect(screen.queryByRole("button", {name:"Confirm analysis"})).toBeNull();
});

it("ignores late responses from the previous project even with the same node keys", async () => {
  let reject!: (error: Error) => void;
  vi.mocked(dataApi.fetchDatasetPage).mockImplementationOnce(() => new Promise((_, fail) => { reject = fail; }));
  const view = operations();
  await waitFor(() => expect(dataApi.fetchDatasetPage).toHaveBeenCalledOnce());
  view.rerender(panel({projectRoot:"/other"}));
  await add();
  await act(async () => reject(new Error("Old project")));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(api.catalog).toHaveBeenCalledOnce();
  expect(api.catalog).toHaveBeenCalledWith("/other", expect.objectContaining({node_id:"data"}));
});

it("keeps a completed receipt when refreshing sources fails", async () => {
  vi.mocked(api.execute).mockResolvedValueOnce({...preview, status:"completed"} as never);
  operations();
  await add();
  vi.mocked(dataApi.listDatasets).mockRejectedValueOnce(new Error("Refresh failed"));
  clickButton("Preview analysis");
  await screen.findByRole("alert");
  expect(screen.getByRole("heading", {name:"Completed"})).toBeVisible();
  expect(getButton("Preview analysis")).toBeDisabled();
  expect(api.execute).toHaveBeenCalledOnce();
});

it("keeps a selected model available when unrelated datasets cannot be listed", async () => {
  vi.mocked(dataApi.listDatasets).mockRejectedValueOnce(new Error("Data offline"));
  const model = {kind:"model_node" as const, run_id:"other", node_id:"fitted"};
  operations({models:[{runId:"other", nodeId:"fitted", label:"Fit"}], initialTarget:model});
  await waitFor(() => expect(api.catalog).toHaveBeenCalledWith("/test", model));
  expect(dataApi.fetchDatasetPage).not.toHaveBeenCalled();
  expect(screen.getByRole("alert")).toHaveTextContent("Data offline");
});

it("never refreshes a different project for a late completion", async () => {
  let complete!: () => void;
  vi.mocked(api.execute).mockImplementationOnce(() => new Promise(ok => {
    complete = () => ok({...preview, status:"completed"} as never);
  }));
  const onRefresh = vi.fn();
  const view = operations({onRefresh});
  await add();
  clickButton("Preview analysis");
  view.rerender(panel({projectRoot:"/other", onRefresh}));
  await act(async () => complete());
  expect(onRefresh).not.toHaveBeenCalled();
  expect(screen.queryByRole("heading", {name:"Completed"})).toBeNull();
});

it("keeps a replay disabled if the catalog for its source cannot load", async () => {
  const target = {kind:"dataset_node" as const, run_id:"run", node_id:"data", artifact_id:"input.csv"};
  vi.mocked(api.catalog).mockRejectedValueOnce(new Error("No operations"));
  operations({replay:{target, operationId:operation.id, spec:{options:{}}}});
  expect(await screen.findByRole("alert")).toHaveTextContent("No operations");
  expect(getButton("Preview analysis")).toBeDisabled();
  expect(api.execute).not.toHaveBeenCalled();
});

it("never replaces model actions with a late catalog for a dataset", async () => {
  let release!: () => void;
  vi.mocked(api.catalog).mockImplementationOnce(() => new Promise(resolve => {
    release = () => resolve({operations:[{...operation, name:"First source"}]} as never);
  }));
  operations({models:[{runId:"owner", nodeId:"fitted", label:"Fit"}]});
  await waitFor(() => expect(api.catalog).toHaveBeenCalledOnce());
  changeField("Analysis target", "1");
  await findButton("Example");
  await act(async () => release());
  expect(screen.queryByRole("button",{name:"First source"})).toBeNull();
  expect(getButton("Example")).toBeVisible();
});

it("reads only the chosen dataset and keeps a cleared target unbound", async () => {
  vi.mocked(dataApi.listDatasets).mockResolvedValueOnce(Array.from({length: 40}, (_, n) =>
    ({node_id: String(n), label: String(n), stage: null, parent_stage_id: null})));
  operations();
  await findButton("Example");
  expect(dataApi.fetchDatasetPage).toHaveBeenCalledTimes(1);
  const target = screen.getByLabelText("Analysis target");
  fireEvent.change(target, {target: {value: "31"}});
  await waitFor(() => expect(api.catalog).toHaveBeenLastCalledWith("/test", expect.objectContaining({node_id: "31"})));
  fireEvent.change(target, {target: {value: ""}});
  expect(target).toHaveValue("");
  await waitFor(() => expect(api.catalog).toHaveBeenLastCalledWith("/test", undefined));
  expect(dataApi.fetchDatasetPage).toHaveBeenCalledTimes(2);
});

it("can leave an unreadable dataset and open a working one", async () => {
  vi.mocked(dataApi.listDatasets).mockResolvedValueOnce(["offline","online"].map(node_id =>
    ({node_id, label: node_id, stage: null, parent_stage_id: null})));
  vi.mocked(dataApi.fetchDatasetPage).mockRejectedValueOnce(new Error("Source unavailable"));
  operations();
  expect(await screen.findByRole("alert")).toHaveTextContent("Source unavailable");
  changeField("Analysis target", "1");
  await waitFor(() => expect(api.catalog).toHaveBeenLastCalledWith("/test", expect.objectContaining({node_id: "online"})));
  expect(screen.queryByRole("alert")).toBeNull();
});

it('distinguishes repeated dataset labels and exposes the selected source', async () => {
  vi.mocked(dataApi.listDatasets).mockResolvedValueOnce([{node_id:'recode:first',label:'Recode dataset'},{node_id:'recode:second',label:'Recode dataset'}] as never);
  operations();
  await screen.findByRole('option',{name:'Recode dataset (2)'});
  changeField('Analysis target', '1');
  fireEvent.click(screen.getByText('Source details'));
  expect(screen.getByText('recode:second')).toBeVisible();
  await waitFor(()=>expect(api.catalog).toHaveBeenLastCalledWith('/test',expect.objectContaining({node_id:'recode:second'})));
});

it("groups operations by the catalog's own words and says why one cannot run", async () => {
  vi.mocked(api.catalog).mockResolvedValue({ operations: [
    { ...operation, id: "postestimation.wald", name: "Wald test", blurb: "Jointly test restrictions.", group: "check", group_label: "Check a model", group_order: 4 },
    { ...operation, id: "data.rename", name: "Rename columns", blurb: "Give columns new names.", group: "prepare", group_label: "Prepare data", group_order: 0 },
    { ...operation, id: "model.custom", name: "Custom model", blurb: "Admitted custom models.", group: "advanced", group_label: "Advanced", group_order: 14,
      availability: { status: "unavailable", message: "Needs an admitted notebook option." } },
  ] } as never);
  operations();
  const groups = await screen.findByRole("navigation", { name: "Operation groups" });
  expect([...groups.querySelectorAll("button")].map((b) => b.firstChild?.textContent)).toEqual(["All", "Prepare data", "Check a model", "Advanced"]);
  expect(getButton("Custom model")).toBeDisabled();
  expect(getButton("Custom model")).toHaveAccessibleDescription("Needs an admitted notebook option.");
  changeField("Find an operation", "restrictions");
  expect(getButton("Wald test")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Rename columns" })).toBeNull();
});

it("opens the declared step on the exact target without previewing or executing", async () => {
  operations({ initialOperation: operation.id, initialTarget: {
    kind: "dataset_node", run_id: "run", node_id: "data", artifact_id: "input.csv",
  } });
  await screen.findByLabelText("Step 1.options new field name");
  expect(api.execute).not.toHaveBeenCalled();
  clickButton("Preview analysis");
  await findButton("Confirm analysis");
  expect(vi.mocked(api.execute).mock.calls[0][1]).toMatchObject({
    mode: "preview", target: { run_id: "run", node_id: "data", artifact_id: "input.csv" },
    steps: [{ operation_id: operation.id }],
  });
});

it("respects unavailable operations even when opened by a shortcut", async () => {
  vi.mocked(api.catalog).mockResolvedValue({ operations: [{
    ...operation, availability: { status: "unavailable", message: "Unavailable here" },
  }] } as never);
  operations({ initialOperation: operation.id });
  await screen.findByText("Unavailable here");
  expect(screen.queryByLabelText("Step 1.options new field name")).toBeNull();
  expect(api.execute).not.toHaveBeenCalled();
});
