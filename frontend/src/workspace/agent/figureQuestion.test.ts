import { describe, expect, it } from "vitest";
import { figureQuestion, figureReference } from "./figureQuestion";

const figure = { artifactId: "residuals_vs_educ", runId: "20261223_230229_439309_76f9505e" };

describe("a question about a figure", () => {
  it("names the figure so the conversation can show it", () => {
    for (const withImage of [false, true]) expect(figureReference(figureQuestion("Residuals", figure, withImage))).toEqual(figure);
  });

  it("mentions an attached image only when there is one", () => {
    expect(figureQuestion("Residuals", figure, false)).not.toContain("image");
    expect(figureQuestion("Residuals", figure, true)).toContain("image");
  });

  it("ignores ordinary text and anything that is not a plain identifier", () => {
    for (const text of ["Explain the result", "Figure: a · run b\nmore", "Figure: ../../x · run r", "Figure: a · run ../r", "Figure: a b · run r"]) {
      expect(figureReference(text)).toBeNull();
    }
  });
});
