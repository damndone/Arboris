import "@testing-library/jest-dom/vitest";
import {render, screen} from "@testing-library/react";
import {expect, it} from "vitest";
import type {ModelResult} from "../api";
import {EngineProvenanceNotice, MethodNotices, parseEngineProvenance} from "./EngineProvenanceNotice";

const digest = "a".repeat(64);

it("shows the recorded native engine without mistaking its name for fallback", () => {
  render(<EngineProvenanceNotice modelId="iv_1" value={{requested: "fast", used: "arboris-engine",
    bit_identical_to_reference: false, build_identity_sha256: digest,
    build: {binary: "/private/bin"}, compiler: {path: "/private/compiler"}}}/>);
  expect(screen.getByText("Requested engine: fast")).toBeInTheDocument();
  expect(screen.getByRole("complementary", {name: "Estimation engine for iv_1"})).toHaveTextContent("Model: iv_1");
  expect(screen.getByText("Actual engine: arboris-engine")).toBeInTheDocument();
  expect(screen.getByText("Bit-identical to reference: no")).toBeInTheDocument();
  expect(screen.getByText(digest)).toBeInTheDocument();
  expect(screen.queryByText(/fallback/i)).not.toBeInTheDocument();
  expect(document.body.textContent).not.toContain("/private/");
});

it("does not infer a fallback's bit identity or build hash", () => {
  render(<EngineProvenanceNotice modelId="iv_1" value={{requested: "fast", used: "reference", reason: "missing binary"}}/>);
  expect(screen.getByText("Actual engine: reference")).toBeInTheDocument();
  expect(screen.getByText("missing binary")).toBeInTheDocument();
  expect(screen.queryByText(/Bit-identical/)).not.toBeInTheDocument();
  expect(screen.queryByText(/Build identity SHA256/)).not.toBeInTheDocument();
});

it("parses the unknown public boundary once and copies only bounded facts", () => {
  expect(parseEngineProvenance({requested: "fast", used: "reference", reason: "r".repeat(900),
    bit_identical_to_reference: "false", build_identity_sha256: "invalid", build: {compiler: "secret"}})).toEqual({
    requested: "fast", used: "reference", reason: "r".repeat(500) + "…",
  });
  expect(parseEngineProvenance(undefined)).toBeNull();
  expect(parseEngineProvenance({requested: "fast"})).toBeNull();
  expect(parseEngineProvenance([])).toBeNull();
});

it("adds no visible receipt to an absent/default provenance", () => {
  const {container} = render(<EngineProvenanceNotice modelId="iv_1" value={undefined}/>);
  expect(container).toBeEmptyDOMElement();
});

it("shows the same read-only review when a saved fit predates method versions", () => {
  const saved = {model_id: "count_1", fit_review: [
    {code: "rank", message: "Check the x, z dependence before using either slope."},
    {code: "ratio_unit", message: "Verify the ratio unit."},
  ]};
  render(<MethodNotices models={[saved, {model_id: "other"}] as unknown as ModelResult[]}/>);
  const panel = screen.getByRole("region", {name: "Review saved analysis for count_1"});
  expect(panel).toHaveTextContent("x, z");
  expect(panel).toHaveTextContent("Verify the ratio unit.");
  expect(panel).toHaveTextContent("New analysis");
  expect(panel).toHaveTextContent("Rerun");
  expect(screen.queryByRole("region", {name: /for other/})).toBeNull();
});

it("ignores malformed review fields and preserves a real method notice", () => {
  const model = {model_id: "old", fit_review: [null, {message: ["invalid"]}, {}], method_notice: "Check the original method."};
  render(<MethodNotices models={[model] as unknown as ModelResult[]}/>);
  expect(screen.getByText(model.method_notice)).toBeInTheDocument();
  expect(screen.queryByText(/invalid/)).toBeNull();
  expect(screen.queryByText(/New analysis/)).toBeNull();
});
