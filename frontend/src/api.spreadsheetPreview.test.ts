// CSV and Excel are previewed by the server with the reader the run imports them
// with (2026-11-06 risk review, finding 4: the in-browser parser, xlsx 0.18.5, had
// known vulnerabilities and typed files differently from the import). The parsing
// itself is tested against the import in tests/test_upload_preview_tabular.py.
import { afterEach, describe, expect, it, vi } from "vitest";

import { previewFile } from "./api";

function serverPreview(body: Record<string, unknown>) {
  const fetchMock = vi.fn().mockResolvedValue(
    new Response(JSON.stringify({ labels: {}, sheet_names: [], selected_sheet: null, ...body }), {
      status: 200, headers: { "Content-Type": "application/json" },
    }),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("previewFile for spreadsheets", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("asks the server for a CSV and describes the columns it returns", async () => {
    const fetchMock = serverPreview({
      columns: ["outcome", "treatment", "revenue", "firm_id"],
      column_types: { outcome: "number", treatment: "number", revenue: "number", firm_id: "text" },
      rows: [
        { outcome: 10, treatment: 1, revenue: 100, firm_id: "a" },
        { outcome: 12, treatment: 0, revenue: 120, firm_id: "b" },
        { outcome: 15, treatment: 1, revenue: 150, firm_id: "c" },
      ],
      total_rows: 3,
    });
    const preview = await previewFile(new File(["ignored"], "sample.csv"), undefined, undefined, "/project");
    expect(String(fetchMock.mock.calls[0][0])).toContain("/uploads/preview");
    expect(preview.rowCount).toBe(3);
    expect(preview.suggestedY).toBe("outcome");
    expect(preview.suggestedX).toEqual(["treatment", "revenue"]);
    expect(preview.columns.find((column) => column.name === "firm_id")).toMatchObject({ dtype: "string", suggestedRole: "id" });
  });

  it("leaves the outcome for the user when no column name signals one", async () => {
    serverPreview({
      columns: ["worker_id", "educ", "log_wage"],
      column_types: { worker_id: "number", educ: "number", log_wage: "number" },
      rows: [{ worker_id: 1, educ: 12, log_wage: 2.1 }, { worker_id: 1, educ: 12, log_wage: 2.2 }, { worker_id: 2, educ: 16, log_wage: 2.9 }],
      total_rows: 3,
    });
    const preview = await previewFile(new File(["ignored"], "panel.csv"), undefined, undefined, "/project");
    expect(preview.suggestedY).toBeNull();
    expect(preview.suggestedX).toEqual([]);
    expect(preview.excludedColumns.map((column) => column.name)).toEqual(["worker_id"]);
  });

  it("sends the chosen sheet and transpose, and shows the workbook's sheets", async () => {
    const fetchMock = serverPreview({
      columns: ["x", "y"], column_types: { x: "number", y: "number" }, rows: [{ x: 1, y: 2 }, { x: 3, y: 4 }, { x: 5, y: 6 }], total_rows: 3,
      sheet_names: ["First", "Second"], selected_sheet: "Second",
    });
    const preview = await previewFile(new File(["ignored"], "book.xlsx"), "Second", true, "/project");
    const form = fetchMock.mock.calls[0][1].body as FormData;
    expect(form.get("sheet_name")).toBe("Second");
    expect(form.get("transpose")).toBe("true");
    expect(form.get("project_root")).toBe("/project");
    expect(preview.sheetNames).toEqual(["First", "Second"]);
    expect(preview.selectedSheet).toBe("Second");
    expect(preview.rowCount).toBe(3);
  });

  it("reports the whole file's row count, not the sampled rows", async () => {
    serverPreview({ columns: ["a"], column_types: { a: "number" }, rows: [{ a: 1 }, { a: 2 }], total_rows: 6000 });
    const preview = await previewFile(new File(["ignored"], "big.csv"), undefined, undefined, "/project");
    expect(preview.rowCount).toBe(6000);
  });

  it("shows the type the analysis will use, not a guess from the characters", async () => {
    serverPreview({
      columns: ["outcome", "zip", "visited", "size"],
      column_types: { outcome: "number", zip: "text", visited: "date", size: "number" },
      rows: [{ outcome: 1, zip: "00501", visited: "2020-01-02", size: "1.5" }, { outcome: 2, zip: "10001", visited: "2020-02-03", size: "2.5" }],
      total_rows: 2,
    });
    const preview = await previewFile(new File(["ignored"], "codes.csv"), undefined, undefined, "/project");
    expect(preview.columns.map((column) => column.dtype)).toEqual(["numeric", "string", "datetime", "numeric"]);
    expect(preview.columns[1].mean).toBeUndefined();
    expect(preview.columns[3].mean).toBe(2);
    expect(preview.suggestedX).toEqual(["size"]);
  });

  it("parses nothing in the browser without a project", async () => {
    const fetchMock = serverPreview({ columns: [], rows: [], total_rows: 0 });
    await expect(previewFile(new File(["a,b\n1,2\n"], "wages.csv"))).rejects.toThrow(/open project/);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
