import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AgentChart, chartReceipt, shownChart, type ChartSpec } from "./AgentChart";
import { EditableAgentChart } from "./EditableAgentChart";
import type { AgentMessage } from "./agentTypes";

const chart: ChartSpec = { kind: "coefficients", title: "Return to education", reference: 0, points: [
  { label: "IV", y: 0.328, low: 0.286, high: 0.371 }, { label: "OLS", y: 0.172, low: 0.15, high: 0.19 }] };
const tool = (content: unknown, name = "show_chart") =>
  ({ role: "tool", name, content: JSON.stringify(content), entry_id: "t" }) as unknown as AgentMessage;

describe("AgentChart", () => {
  it("reads only a successful show_chart result", () => {
    expect(shownChart(tool({ ok: true, output: { chart } }))).toEqual(chart);
    expect(shownChart(tool({ ok: false, output: { chart } }))).toBeNull();
    expect(shownChart(tool({ ok: true, output: { chart } }, "calculate"))).toBeNull();
    expect(shownChart(tool({ ok: true, output: { chart: { ...chart, points: [] } } }))).toBeNull();
  });

  it("names a point on hover and keyboard focus, and keeps a data table", () => {
    render(<AgentChart chart={chart} />);
    const [first, second] = screen.getAllByLabelText(/IV|OLS/).filter((node) => node.tagName.toLowerCase() === "rect");
    fireEvent.mouseEnter(first);
    expect(screen.getByTestId("agent-chart-readout")).toHaveTextContent("IV: 0.328 [0.286, 0.371]");
    fireEvent.focus(second);
    expect(screen.getByTestId("agent-chart-readout")).toHaveTextContent("OLS: 0.172");
    expect(screen.getByRole("table")).toBeInTheDocument();
  });

  it.each(["bar", "line", "scatter"] as const)("draws %s and a legend for two series", (kind) => {
    render(<AgentChart chart={{ kind, title: "T", points: [
      { label: "a", x: 1, series: "A", y: 2 }, { label: "b", x: 2, series: "A", y: 3 },
      { label: "a", x: 1, series: "B", y: 1 }, { label: "b", x: 2, series: "B", y: -1 }] }} />);
    expect(screen.getByRole("img", { name: "T" })).toBeInTheDocument();
    expect(screen.getByText("B")).toBeInTheDocument();
  });
});

describe("EditableAgentChart", () => {
  afterEach(() => vi.unstubAllGlobals());
  const chart: ChartSpec = {kind: "bar", title: "Effects", reference: 0, points: [{label: "A", y: 0.13}]};
  const props = {chart, projectRoot: "/My project", sessionId: "s", disabled: false, pinned: false};

  it("patches only the selected chart, retaining data, axes, and its bookmark through reopen", async () => {
    const appearance = {size: "large", palette: "colorblind"};
    const fetch = vi.fn().mockResolvedValue(Response.json({chart_id: "b", chart_revision: "r1", appearance}));
    vi.stubGlobal("fetch", fetch);
    const pin = vi.fn();
    const view = render(<><EditableAgentChart {...props} entryId="a" revision="a" />
      <EditableAgentChart {...props} entryId="b" revision="b" onPin={pin} /></>);
    const [a, b] = screen.getAllByRole("img");
    const original = a.outerHTML;
    const labels = b.textContent;
    const editor = within(b.closest("[data-chart-entry]") as HTMLElement);
    fireEvent.click(editor.getByText("Edit chart appearance"));
    fireEvent.change(editor.getByRole("textbox"), {target: {value: "使用大尺寸"}});
    fireEvent.click(editor.getByText("Apply to this chart"));
    await waitFor(() => expect(b.getAttribute("height")).not.toBe(a.getAttribute("height")));
    expect(fetch).toHaveBeenCalledTimes(1);
    const [url, request] = fetch.mock.calls[0];
    expect(new URL(url, "http://localhost").pathname).toMatch(/\/s\/charts\/b\/appearance$/);
    expect(new URL(url, "http://localhost").searchParams.get("project_root")).toBe("/My project");
    expect(request.method).toBe("PATCH");
    expect(JSON.parse(request.body)).toEqual({expected_revision:"b", instruction:"使用大尺寸"});
    expect(a.outerHTML).toBe(original);
    expect(b.textContent).toBe(labels);
    expect(b.querySelector("rect[fill]")).toHaveAttribute("fill", "var(--chart-cb-1)");
    fireEvent.click(editor.getByText("Pin chart"));
    expect(pin).toHaveBeenCalledWith("b", "Effects");
    const savedSvg = b.outerHTML;
    view.unmount();
    const receipt = chartReceipt({role:"tool", name:"show_chart", entry_id:"b", content:JSON.stringify({
      ok:true, output:{shown:true, chart:{...chart, appearance}, chart_revision:"r1"}
    })} as AgentMessage)!;
    render(<EditableAgentChart {...props} {...receipt} entryId="b" pinned onUnpin={vi.fn()} />);
    expect(screen.getByRole("img").outerHTML).toBe(savedSvg);
    expect(screen.getByText("Unpin chart")).toBeInTheDocument();
    fetch.mockResolvedValueOnce(Response.json({detail:"Choose a palette or size."}, {status:422}));
    fireEvent.click(screen.getByText("Edit chart appearance"));
    fireEvent.change(screen.getByRole("textbox"), {target:{value:"Change the model"}});
    fireEvent.click(screen.getByText("Apply to this chart"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Choose a palette or size.");
    expect(JSON.parse(fetch.mock.calls[1][1].body).expected_revision).toBe("r1");
    expect(screen.getByRole("img").outerHTML).toBe(savedSvg);
    expect(fetch).toHaveBeenCalledTimes(2);
  });
});
