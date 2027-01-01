import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { CrossRunTable } from "./CrossRunTable";
const fetchDetail=vi.hoisted(()=>vi.fn());
vi.mock("../../api",()=>({fetchRunDetail:fetchDetail}));
it("keeps the same model id distinct across saved runs",async()=>{
 fetchDetail.mockImplementation(async(_root:string,id:string)=>({model_results:[{model_id:"ols_1",model_type:"OLS",nobs:80,coefficients:{x:{estimate:id==='run_a'?1:2,std_error:.1,p_value:.0001,ci_lower:.8,ci_upper:2.2}}}]}));
 render(<CrossRunTable projectRoot="/project" runIds={['run_a','run_b']}/>);
 fireEvent.click(screen.getByText('Compare saved models side by side'));
 fireEvent.click(screen.getByLabelText('Include run run_a')); 
 fireEvent.click(screen.getByLabelText('Include run run_b'));
 expect(await screen.findByText(/OLS · a/)).toBeInTheDocument();
 expect(await screen.findByText(/OLS · b/)).toBeInTheDocument();
 expect(screen.getByText('source: run_a:ols_1.x')).toBeInTheDocument();
 expect(screen.getByText('source: run_b:ols_1.x')).toBeInTheDocument();
 expect(screen.queryByText(/Method version/)).toBeNull();
 expect(fetchDetail).toHaveBeenCalledWith('/project', 'run_a');
 expect(fetchDetail).toHaveBeenCalledWith('/project', 'run_b');
});

it("names the run behind each method version", async () => {
  fetchDetail.mockImplementation(async (_root: string, id: string) => ({ model_results: [{
    model_id: "sa_did_1", model_type: "sa_did", coefficients: {}, method_version: id === "run_a" ? 1 : 2,
    ...(id === "run_a" ? { method_notice: "Never-treated units were excluded." } : { always_treated_excluded: 0 }) }] }));
  render(<CrossRunTable projectRoot="/project" runIds={["run_a", "run_b"]} />);
  fireEvent.click(screen.getByText("Compare saved models side by side"));
  fireEvent.click(screen.getByLabelText("Include run run_a"));
  fireEvent.click(screen.getByLabelText("Include run run_b"));
  expect(await screen.findByLabelText("Method for run_a:sa_did_1"))
    .toHaveTextContent("sa_did · a: Method version 1Never-treated units were excluded.");
  expect(screen.getByLabelText("Method for run_b:sa_did_1"))
    .toHaveTextContent("sa_did · b: Method version 2Always-treated units excluded: 0");
});

it("keeps group counts and difference tests scoped to their originating run", async () => {
 const model = {model_id:"m",model_type:"OLS",coefficients:{x:{estimate:1,std_error:.1,p_value:.02}}};
 fetchDetail.mockImplementation(async (_root:string,id:string) => ({model_results:id === 'groups' ? ['a','b'].map(key=>({...model,model_id:key,by_group:{column:"arm",key,n_groups:2,difference_tests:{status:"estimated",tests:[{label:"Within run",statistic:3,df_num:1,df_den:20,p_value:.03,distribution:"F"}]}}})):[model]}));
 render(<CrossRunTable projectRoot="/project" runIds={['groups','plain']}/>);
 fireEvent.click(screen.getByText('Compare saved models side by side'));
 fireEvent.click(screen.getByLabelText('Include run groups'));
 fireEvent.click(screen.getByLabelText('Include run plain'));
 expect(await screen.findByRole('note',{name:'Group evidence for groups'})).toHaveTextContent('2 of 2 groups');
 expect(screen.queryByText(/3 of 2 groups/)).toBeNull();
 expect(screen.getByRole('note',{name:'Group evidence for groups'})).toHaveTextContent('Within run');
});

it("loads only the first two run identities when the completed workflow comparison opens", async () => {
  fetchDetail.mockClear().mockResolvedValue({ model_results: [] });
  render(<CrossRunTable projectRoot="/project" runIds={["first", "second", "third"]} compareFirstPair />);
  expect(fetchDetail).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Compare saved models side by side"));
  await waitFor(() => expect(fetchDetail).toHaveBeenCalledTimes(2));
  expect(fetchDetail.mock.calls.map(args => args[1])).toEqual(["first", "second"]);
  expect(screen.getByLabelText("Include run third")).not.toBeChecked();
});

it("shows each model's sample and fit, and says when the samples differ", async () => {
  const fits: Record<string, object> = { a: { nobs: 346, r_squared: 0.37354 }, b: { nobs: 12337, r_squared: 0.5424 }, c: { nobs: 346 } };
  fetchDetail.mockImplementation(async (_root: string, id: string) => ({ model_results: [
    { model_id: "ols_1", model_type: "OLS", coefficients: { x: { estimate: 1, std_error: 0.1, p_value: 0.02 } }, ...fits[id] }] }));
  render(<CrossRunTable projectRoot="/project" runIds={["a", "b", "c"]} />);
  fireEvent.click(screen.getByText("Compare saved models side by side"));
  for (const id of ["a", "b"]) fireEvent.click(screen.getByLabelText(`Include run ${id}`));
  expect(await screen.findByRole("row", { name: "Observations 346 12,337" })).toBeVisible();
  expect(screen.getByRole("row", { name: "R² 0.3735 0.5424" })).toBeVisible();
  expect(screen.getByRole("note")).toHaveTextContent("These models were estimated on different samples.");
  fireEvent.click(screen.getByLabelText("Include run b"));
  fireEvent.click(screen.getByLabelText("Include run c"));
  expect(await screen.findByRole("row", { name: "R² 0.3735 —" })).toBeVisible();
  expect(screen.queryByRole("note")).toBeNull();
});
