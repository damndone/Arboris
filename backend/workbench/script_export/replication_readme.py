"""Instructions for replaying the specific language bundle in a clean directory."""
from .plan import ScriptExport, ScriptPlan


def replication_readme(plan: ScriptPlan, exported: ScriptExport) -> bytes:
    command = {"python": "python3 analysis.py", "r": "Rscript analysis.R",
               "stata": "do analysis.do"}[exported.language]
    packages = ", ".join(exported.required_packages) or "No additional packages declared"
    lines = [
        "# Replicating this analysis", "",
        f"Workbench version: {plan.workbench_version}. Run: {plan.run_id}.", "",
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
    if not exported.fully_native:
        lines.extend(["", "Snapshot steps load verified Workbench outputs. Their checks confirm "
                      "the saved results; only native steps independently recompute estimates."])
    return ("\n".join(lines) + "\n").encode("utf-8")
