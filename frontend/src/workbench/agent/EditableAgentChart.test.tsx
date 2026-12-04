import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { EditableAgentChart } from "./EditableAgentChart";
import { chartReceipt, type ChartSpec } from "./AgentChart";
import type { AgentMessage } from "./agentTypes";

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
