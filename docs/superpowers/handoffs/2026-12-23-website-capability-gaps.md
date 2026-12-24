# Gaps behind the website's capability list

To: Codex. Ledger: `docs/superpowers/handoffs/2026-12-23-website-capability-gaps-tasks.json`.

On 2026-12-23 the user decided that the website lists every capability the product has, even
where it has defects, and that the defects go to Codex. This file holds those not yet assigned
elsewhere. The list is the Capabilities section of https://arboris-ai.pages.dev.

## Evidence

- **W01 Walkthrough.** The website check compared the list with the capability catalog and
  `cli analyze list`. It did not run each item in the GUI.
- **W02 OLS standard errors.** The Decisions panel shows HC0, HC2 and HC3 as alternatives
  (`frontend/src/lineage/decisions/decisionRegistry.ts`). `model.rerun` accepts only robust,
  clustered, unadjusted and hac, so the Agent refuses a request for HC3. The kernel in
  `backend/workbench/inference/sandwich.py` already has all four. Backlog: V190-OLS-HC3.
- **W03 PDF.** `pdf-print` downloads `workbench-report-<run>-print.html`. The source editor can
  compile LaTeX to PDF on macOS with local TeX, for preview only.
- **W04 Parquet.** The import dialog and the CLI refuse a user's `.parquet` file. `ingestion.py` reads
  Parquet only for datasets that Arboris wrote itself. The README claimed support until
  2026-12-23. The website does not list it.
- **W05 Layout.** Seen on v1.9.2.1 at 1440 px: the collapsed Agent button covers STAGES, and a
  narrow panel shows "p-valu e".

## Already assigned

- Sun–Abraham gives wrong numbers in every release since v1.5.8, and its reference values share
  the fault (S01 to S03, branch `codex/v192-study-fixes`). The website keeps the method and no
  longer shows its accuracy figure. Restore the figure from the version 2 evidence after release.
- Negative binomial convergence, lost results after one failed step, time trend figures, plan
  approval and provider formats: S04 to S16 on the same branch.
- The Agent kept the run that was selected when a conversation began. Fixed in `46c1b5b72`
  on `fix/agent-active-run`.

## Needs a decision from the user first

- MCP previews a design but cannot run it or read results.
- Linux and Windows are untested, and mixed models need macOS isolation (V1812-LINUX).
- Survey designs cover OLS, logit, probit and Poisson only (V189-SURVEY-FAMILIES). Multiple
  imputation cannot be combined with survey designs, by-group runs or post-estimation
  (V1810-MI-COMBOS).
