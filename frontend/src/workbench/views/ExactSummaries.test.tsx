import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { previewFile } from "../../api";
import { parseExactJson } from "../../exactIntegers";
import { ColumnRolePicker, formatColumnMeta } from "../../runForm/ColumnRolePicker";
import { normalizeTableOne } from "./tableViewData";
import { TableOnePreview } from "./TableViewTables";

describe("Exact summaries across upload and results", () => {
  afterEach(() => vi.unstubAllGlobals());

  it.each(["9007199254740993", "-36028797018963969", "9223372036854775813", '"36028797018963968.5"'])(
    "renders the stored mean of %s without another numeric conversion",
    (mean) => {
      const rows = normalizeTableOne(parseExactJson(`[{"column":"v","mean":${mean},"std":0.8211}]`));
      render(<TableOnePreview rows={rows} />);
      expect(screen.getByText(mean.replace(/"/g, ""))).toBeInTheDocument();
    },
  );

  it("ignores nonnumeric content and missing means", () => {
    for (const mean of ["invalid", "NaN", "Infinity", "1e999", null, true, {}]) {
      expect(normalizeTableOne([{column: "v", mean}])[0].mean).toBeNull();
    }
  });

  it("keeps the exact server mean and standard deviation of the sample", async () => {
    const body = `{"columns":["v"],"column_types":{"v":"number"},"labels":{},"total_rows":8000,
      "rows":[{"v":36028797018963968},{"v":36028797018963969},{"v":null}],
      "sample_summary":{"v":{"mean":"36028797018963968.5","std":0.7071067811865476,"obs":2,"unique":2}}}`;
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(body)));
    const result = await previewFile(new File(["v"], "sample.csv"), undefined, undefined, "/project");
    const [column] = result.columns;
    expect(column.mean).toBe("36028797018963968.5");
    expect(column.std).toBe(Math.sqrt(.5));
    expect(column.uniqueCount).toBe(2);
    expect(column.missingRate).toBe(1/3);
    expect(result.rowCount).toBe(8000);
    expect(result.sampleRows).toBe(3);
    render(
      <ColumnRolePicker columns={result.columns} y="" xColumns={[]} onY={vi.fn()} onX={vi.fn()}
        totalRows={result.rowCount} sampleRows={result.sampleRows} />,
    );
    expect(screen.getByText("First 3 of 8,000 rows")).toBeInTheDocument();
    expect(result.previewRows[1].v).toBe("36028797018963969");
    expect(formatColumnMeta(column)).toContain("mean 36028797018963968.5 / std 0.71");
  });

  it("refuses an old preview when a numeric column cannot be summarized safely", async () => {
    const body = `{"columns":["v"],"column_types":{"v":"number"},"labels":{},"total_rows":2,
      "rows":[{"v":36028797018963968},{"v":36028797018963969}]}`;
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(body)));
    await expect(previewFile(new File(["v"], "wide.csv"), undefined, undefined, "/project"))
      .rejects.toThrow(/v.*summary.*reopen/i);
  });

  it("shows positive dispersion even below the default precision", () => {
    const text = formatColumnMeta({name:"x", dtype:"numeric", uniqueCount:2, missingRate:0, suggestedRole:"x", mean:0, std:.00001});
    expect(text).toContain("std 1e-5");
  });

  it("does not present an unavailable sample standard deviation as zero", () => {
    expect(formatColumnMeta({name:"x", dtype:"numeric", uniqueCount:1, missingRate:0, suggestedRole:"x", mean:2})).toContain("std —");
  });
});
