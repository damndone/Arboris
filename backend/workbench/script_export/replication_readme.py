"""Instructions for replaying the specific language bundle in a clean directory."""
from .plan import ScriptExport, ScriptPlan


def replication_readme(plan: ScriptPlan, exported: ScriptExport, model_versions=None) -> bytes:
    command = {"python": "python3 analysis.py", "r": "Rscript analysis.R",
               "stata": "do analysis.do"}[exported.language]
    packages = ", ".join(exported.required_packages) or "No additional packages declared"
    lines = [
        "# Replicating this analysis", "",
        f"Workbench exporter {plan.workbench_version}. Script format {plan.schema_version}. Run {plan.run_id}.", "",
        "The export source identifies the checkout at export time. Local edits and the original estimation commit "
        "are not established by that reference.", "",
        *(f"- {step} used engine {v['engine'] or 'unrecorded'}, fit policy {v['fit_policy'] or 'unrecorded'}, "
          f"inference policy {v['inference'] or 'unrecorded'}, column rules {v['column_types'] or 'unrecorded'}"
          + (f" and method {v['method']}" if v["method"] else "") + "." for step, v in (model_versions or {}).items()),
        "",
        "## Data and provenance", "",
        "Extract the entire ZIP into a new, empty directory. Keep all filenames unchanged. "
        "The manifest lists each packaged file and its SHA-256 digest. The plan records the "
        "source files, transformation order, model specifications, and expected results. "
        "Consult the data owner for collection methods and redistribution rights.", "",
        "## Environment and execution", "",
        f"Selected language: {exported.language}. Required packages or tools: {packages}.",
        "The package list records requirements without pinning versions.", "",
        "Use the extracted directory as your working directory. "
        + ("In Stata 18 or later run:" if exported.language == "stata" else "Run in a terminal:"), "",
        "```", command, "```", "",
        "## Checking results", "",
        "The script checks input digests and compares its results with the recorded values. "
        "See each step's expected fields in plan.json and the closing self-checks in the script "
        "for the actual comparisons and tolerances. A failed assertion or runtime error means "
        "the replay did not verify. A successful run can finish without printing a results table.", "",
        "| Operation | Replay mode |", "| --- | --- |",
    ]
    lines.extend(f"| {entry.operation} | {entry.status} |" for entry in exported.coverage)
    if any("selection" in step.expected for step in plan.steps):
        lines.extend(["", "Each recorded selection checks the ordered input row numbers, missing values and column "
                      "contents before a later snapshot can run. Calendar dates use days, unzoned clocks keep their "
                      "displayed time and zoned clocks compare instants."])
    if not exported.fully_native:
        lines.extend(["", "Snapshot steps load verified Workbench outputs. Their checks confirm "
                      "the saved results; only native steps independently recompute estimates."])
    return ("\n".join(lines) + "\n").encode("utf-8")
