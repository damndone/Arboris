# Backend findings from the UI lane's full study

From: UI lane (`feat/v192-ui-manual-flow`). To: the backend lane.
Found on 2026-12-23 by running one study in the browser: data checks, OLS, 2SLS,
weak-instrument tests, two staggered DID estimators, TWFE, a count model, a logit
and a report. Model: Nemotron 3.5 Super VL on the free NVIDIA API. The data are
synthetic, so the true effects are known. The UI lane changed no backend file.

## F1. Sun–Abraham leaves out never-treated units (wrong numbers)

`backend/workbench/engine/sa_attgt.py` keeps only rows with a finite cohort, so the
units that were never treated do not identify the year effects. Late cells then
become collinear and are dropped, and what remains is biased. The result is
reported as valid with no warning about this.

The reference values have the same fault. `tests/fixtures/sa_did/generate_oracle.R`
codes never-treated units as `NA`; `fixest` drops those rows. `sunab` needs a cohort
value that is outside the sample period, such as 10000.

| Data | True average effect | Now (`NA`) | Never treated = 10000 |
|---|---|---|---|
| `panel_balanced.csv` | 0.8 + 0.5 per year since treatment | 0.1649 (630 of 840 rows) | 1.5892 (840 rows) |
| `panel_unbalanced.csv` | same | 0.1655 | 1.6290 |
| `panel_collinear.csv` | see the generator | 0.0605 | 1.7128 |
| Study data | 0.0805 | 0.0153 (2191 of 3908 rows) | 0.0902 (3908 rows) |

On the study data Callaway–Sant'Anna gives 0.0873 and TWFE 0.0818. An independent
dummy-variable regression that keeps every unit gives 0.0902.

Reproduce (R 4, `fixest` 0.14.1):

```r
library(fixest)
d <- read.csv("tests/fixtures/sa_did/panel_balanced.csv")
for (never in c(NA, 10000)) {
  d$g <- ifelse(is.na(d$cohort), never, d$cohort)
  print(summary(feols(y ~ sunab(g, year) | id + year, d), agg = "att"))
}
```

- Every release since v1.5.8 is affected, and so are honest-DID bounds built on
  this estimator.
- The fix changes default-path numbers, so it needs the user's decision and a
  version label (AGENTS.md section 3).
- Done when: the oracle is regenerated with an out-of-range cohort, checked against
  a second implementation, and a test compares the estimate with the known effect
  of the simulated panel.

## F2. Negative binomial does not converge when a regressor is on a large scale

With `year` from 2016 to 2023 the fit stops with `NB_NOT_CONVERGED`. With
`year - 2016`, the same model converges. statsmodels with its default tolerance
converges on both and gives −0.2873 for training (true value −0.25).
The cause is `method="bfgs"` with a tight gradient tolerance on unscaled columns
(`backend/workbench/econometrics/count_models.py`, `fit_negative_binomial`).

- Done when: the fit does not depend on a regressor's origin or unit, or the
  refusal names the column and the change that would help.

## F3. One failed step discards the others

Seven independent models went in one approved `operation.multi_step`. Six could
be estimated and one did not converge. All seven were marked failed and the user
was told "Nothing it would have produced exists", yet four completed runs stayed
on disk and in the project.

- Done when: independent steps keep their results, only the failed step and those
  that depend on it are marked failed, and the message matches what is on disk.

## F4. "Auto within approved plan" still asks for approved steps

After "Approve and run plan", the first three steps, which match the plan's
requirements exactly, stopped for confirmation with "this step is not in the
approved plan". In `backend/workbench/agent/orchestration_permissions.py` this
reason also covers a failed parameter check: "Check parameters" returned "No exact
operation proposal is bound to this step" for all eleven steps.

- Do not loosen the permission. Bind the approved steps, or say what is missing.

## F5. Messages

- `exog does not have full column rank … you can set check_rank=False` reaches the
  user from linearmodels. The cause was that the treatment column was also listed
  as a control. Name the column; do not suggest switching the check off.
- `update_plan` reports missing fields one at a time and does not say that the whole
  plan must be sent again. GLM 5.3 Flash sent only the corrected field three times
  and was stopped by the repeated-call limit.
- A model that the provider has retired (HTTP 410) or does not offer to this account
  (404) gives "check the selected model in Settings". Say that it is retired.
- Fixed reply texts mix Chinese and English within one conversation.

## F6. Start screen

- The default project folder is now the repository checkout itself, so a project
  created from the start screen lands inside it.
- The launcher reply returns no token usage. The start screen shows an estimate.

## F7. The final answer cites a warning that does not exist

The answer says the negative binomial "triggered a family mismatch notice" because
`sick_days` is continuous. No tool output or saved result in the project contains
such a notice; the first mention is the model's own reasoning. `sick_days` holds
whole numbers from 0 (25 distinct values), so a count model fits. The coefficients
in the answer that were compared with the saved results do match.

- Done when: a warning named in an answer must resolve to a recorded one, or the
  answer marks it as not verified.

## F8. The time trend figure is meaningless for a panel

`_plot_time_trend` in `backend/workbench/visualization.py` sorts by time and joins
every row. With 500 workers per year it draws vertical bars joined by lines between
arbitrary workers. This affects every run with an entity and a time column.

- Done when: repeated times are summarised (for example the mean per period), with
  the summary named on the axis.

## F9. Report draft, plan progress and script export

- The manual report draft writes `C(Q('region'))[T.2]`; Tables shows "region: 2".
  Its abstract opens with region indicators because no focus role is recorded
  (`backend/workbench/report_research.py`), not with the training effect.
- The plan stays at "3/11 completed steps". Failed steps that later succeeded in
  new proposals keep the status `failed` (`ols_edu`, `iv_edu`, `cs_did`, `nb_sick`,
  `logit_prom`).
- `GET /runs/{id}/script-export/targets` answers 422 "Selected model requires a
  rerun after its data changed" for the first OLS run (`b5052282`). The study only
  added an aggregate table and a new recoded variable to that run. Check whether an
  added dataset should block the export of a model that does not use it.

## F10. Compare refuses to plan on any run made from a transformed dataset

Planning on run `fac80994` ends in `NOTEBOOK_PLAN_REFUSED`. The raw artifact of such
a run is `cleaned_dataset.parquet`, and `_read_source` in
`backend/workbench/notebook/evidence.py` calls `read_frame_bounded`, which raises
`ValueError unsupported file type: .parquet`. Profile, quality, sample and time index
all return `INSPECTION_FAILED`, so the planner has no evidence. Run `b5052282`, whose
source is a `.dta` file, reads normally (3908 rows, 18 columns).

- Done when: the four inspections read a parquet source under the same row and byte
  bounds, and the refusal event records the reason, which it now leaves out.
- Parquet is kept out of the public upload reader on purpose. Reuse the checks in
  `_read_verified_dataset_parquet` (`backend/workbench/ingestion.py`: digest pinned to
  the run upload, `dataset_source` binding, row count read from metadata first) instead
  of adding `.parquet` to `read_frame_bounded`.
  `services/notebook_source_materialization.py` calls the same reader.

## F11. The AI report does not finish within the server's deadline

"Generate report" on run `76f9505e` (72 facts, 4 figures, Nemotron 3.5 Super VL on the
free NVIDIA API) was refused after 300 seconds with `LLM_REPORT_DEADLINE_EXCEEDED`.
Nothing of the draft is kept. The UI lane added a stop button, a running time and a
readable message; stopping only ends the wait in the browser, and whether the server
then drops the model call was not checked.

- Done when: a draft that runs out of time keeps the finished sections or streams
  them, and a stopped request ends the model call.

## F12. The graph reports two sample sizes for one model

The model node of run `76f9505e` (negative binomial) says `n=3908` in `summary` and in
`stats.n_observations`, while its card and `model_results` say 3,796, the sample the
model used. `cs_did` shows 3908 against 500 units in the same way. The step panel prints
the first number under the model's name, so the reader sees a wrong sample size.

- Done when: `summary` and `stats` take the size of the estimation sample from the model
  result, and rows and units are named apart where a model counts units.

## F13. The run list leaves out the instrumented variable

`GET /runs` returns `x` without the endogenous regressor of an `iv_2sls` run
(`f5c4e784`: `exper, female, union, …`, no `educ`). Home, Runs and Timeline therefore
print a formula that lacks the variable the analysis is about.

- Done when: `/runs` also returns the declared focal or instrumented variables, by role,
  without a check on the model family.

## F14. The numeric check rejects correct descriptive statistics

Asked about the Histograms figure of run `76f9505e` (Nemotron 3.5 Super VL, free NVIDIA
API, 2026-12-25), the Agent quoted `educ` mean 13.44 and SD 2.056, `exper` 10.81 and
4.805, `female` 0.466 and 0.4989. All six equal the Descriptive statistics table of the
same run. The reply still ends with "these numbers do not match any computed result; do
not rely on them", and names coefficient values of the same variables as the closest
results. The message is built by `unverified_note` in
`backend/workbench/agent/numeric_grounding.py`; why the descriptive values were not
matched was not traced.

- Done when: a number read from a saved descriptive or figure summary in the turn counts
  as evidence for that variable, and a wrong mean is still reported.

## F15. The Agent cannot read the numbers behind every figure

Figures on Tables now ask the Agent instead of `/llm/chat`, so the answer is part of the
conversation. The Agent's readers cover less than the figure packet did:

- `inspect_artifact_preview` showed 8 of 19 columns for that histogram. `sick_days`, the
  outcome and the first panel of the figure, was missing, and the answer said so.
- `inspect_project_model_figure_evidence` covers residual and QQ figures only.
- Nothing reads the rows of `ts.chart.*`, so the ARMA-GARCH charts keep their inline
  answer.

The turn took 3 min 51 s and 14 steps, most of them looking for the figure.

- Done when: one declared reader takes `run_id` and `artifact_id` and returns the same
  bounded numeric source as the figure context endpoint, under the same data-sharing
  policy, for every figure including `ts.chart.*`.
