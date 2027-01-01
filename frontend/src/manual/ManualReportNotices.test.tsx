import "@testing-library/jest-dom/vitest";
import {readFileSync} from "node:fs";
import {ReportReadingView} from "./ReportEvidence";
import {cleanup, fireEvent, render, screen, within} from "@testing-library/react";
import {afterEach, expect, it, vi} from "vitest";
import {ManualReportPanel} from "./ManualReportPanel";
import * as api from "./manualApi";

vi.mock("./manualApi", async original => ({
  ...await original<typeof api>(),
  reportDraft: vi.fn(),
  reportHistory: vi.fn(async () => ({reports: []})),
}));

afterEach(cleanup);

it("keeps the fit review in both modes of the offline manual writer, outside the author's text", async () => {
  const review = "Check the original odds ratio.";
  vi.mocked(api.reportDraft).mockResolvedValueOnce({
    run_id: "run", title: "Report", text: "Saved findings", facts: [], figures: [], limitations: [],
    method_notices: [{model_id: "one", model_type: "binary", fit_review: [{code: "odds", message: review}]},
      {model_id: "two", model_type: "ordinal", method_version: 2, fit_policy_version: 5}],
  } as never);
  render(<ManualReportPanel projectRoot="/project" runId="run" />);
  const reading = await screen.findByRole("region", {name: "Report reading view"});
  expect(await within(reading).findByText("Saved findings")).toBeVisible();
  expect(within(reading).queryByText(review)).toBeNull();
  const notice = screen.getByRole("region", {name: "Review saved analysis for one"});
  expect(notice).toHaveTextContent(review);
  expect(screen.getByLabelText("Method for two")).toHaveTextContent("Fit policy 5");
  fireEvent.click(screen.getByRole("button", {name: "Edit text"}));
  expect(notice).toBeVisible();
  expect(screen.getByDisplayValue("Saved findings")).toBeVisible();
});

it("wraps a long cited explanation with the prose and keeps the number attached to its source", () => {
  const css = readFileSync("src/report/report.css", "utf8");
  const style = document.createElement("style");
  style.textContent = css;
  document.head.append(style);
  try {
    const value = "What is known about the saved method and the uncertainty of this coefficient.";
    const fact = {id: "f_method", field: "model/method_notice", value, label: "Method"} as api.Draft["facts"][number];
    render(<ReportReadingView text={"- [[v:f_method]]\n\n| Estimate |\n| --- |\n| [[v:f_beta]] |"}
      facts={[fact, {...fact, id: "f_beta", field: "coefficient/x/estimate", value: 1.25}]}/>);
    const button = screen.getByRole("button", {name: value});
    expect(getComputedStyle(button).whiteSpace).not.toBe("nowrap");
    expect(getComputedStyle(button).maxWidth).toBe("100%");
    expect(screen.getByRole("table")).toHaveTextContent("1.25");
  } finally {
    style.remove();
  }
});
