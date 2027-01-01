import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Capabilities } from "../capabilities/types";
import { CovarianceSelect, covarianceDefault } from "./CovarianceSelect";

const capabilities = {
  covariance_options: [{ key: "robust", label: "Robust", default: true }, { key: "hc3", label: "Robust (HC3)" }],
  model_types: [
    { key: "ols", label: "OLS", group: "Linear", description: "", params: [{
      key: "covariance", kind: "select", label: "Covariance", value: "hc3",
      options: [{ value: "robust", label: "Robust (HC1)" }, { value: "hc3", label: "Robust (HC3)" }],
    }] },
    { key: "iv_2sls", label: "IV", group: "IV", description: "", params: [{
      key: "covariance", kind: "select", label: "Covariance", value: "robust", options: ["robust"],
    }] },
  ],
} as unknown as Capabilities;

describe("CovarianceSelect", () => {
  it("starts a new OLS model at HC3 and names both robust estimators", () => {
    render(<CovarianceSelect capabilities={capabilities} modelType="ols" value="" onChange={() => {}} />);
    expect(screen.getByLabelText("covariance")).toHaveValue("hc3");
    expect(screen.getAllByRole("option").map((option) => option.textContent)).toEqual(["Robust (HC1)", "Robust (HC3)"]);
  });

  it("leaves another family's default and choices alone", () => {
    render(<CovarianceSelect capabilities={capabilities} modelType="iv_2sls" value="" onChange={() => {}} />);
    expect(covarianceDefault(capabilities, "iv_2sls")).toBe("robust");
    expect(screen.getAllByRole("option").map((option) => option.textContent)).toEqual(["Robust"]);
  });
});
