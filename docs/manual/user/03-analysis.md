# Analysis

## Descriptive statistics

Click a dataset node in the **Graph** (*Raw input data*, *Cleaned data*, or one
a transform created) and open **Statistical exploration**:

| Action | Stata equivalent |
|---|---|
| **Summarize** | `summarize` |
| **Summarize detail** | `summarize, detail` — Stata's percentile definition, variance, skewness, kurtosis, the four smallest and largest values |
| **Missing values** | `misstable summarize` |
| **Frequencies** | `tabulate`, with value labels and a row for missing |
| **Correlation** | `pwcorr` |
| **Derived percentile variable** | a grouping variable from a percentile cut (e.g. top quartile) |
| **Scatter plot** | `scatter` |

Choose the **Variables**, optionally **Group by** a variable (for Summarize)
and **Filters (AND)**. **Preview** shows how many rows the
filters keep and the missing-value policy (*variablewise*: each variable uses
its own non-missing values). **Save exploration** stores the result; it
appears under *Statistical exploration* in the **Table** view, laid out as
Stata prints it. **Use filtered context for OLS** fits a regression on exactly
the filtered rows.

Anything here can also be asked of the Agent, which runs it at once — including
grouped *Summarize detail*, which the panel does not offer.

## Tests

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../assets/readme/methods-dark.webp">
  <img alt="Add step panel with 173 operations grouped by purpose" src="../../assets/readme/methods-light.webp" width="100%">
</picture>

Every run computes a standard set of tests on its variables and shows them in
the Table view under *Statistical evidence*: Welch t-tests, ANOVA, chi-square
and Fisher exact tests, Pearson, Spearman and Kendall correlations,
Mann–Whitney and Kruskal–Wallis, with effect sizes (Cohen's d, eta and omega
squared) and assumption checks (Levene, Bartlett, Shapiro–Wilk). These are
computed automatically for context and are *not* counted as tests you ran.

For a specific test — *is the wage difference between men and women
significant?* — ask the Agent. It runs the test at once and answers with the
statistic, the p-value and how many tests have been run on this data so far;
every one of those is recorded and disclosed in the report
([Trust and records](05-trust.md)). The full list of tests and packs, from
power analysis to spatial statistics, is in the
[capability reference](../reference/capabilities.md).

## Models

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../assets/readme/model-dark.webp">
  <img alt="OLS result with clustered standard errors" src="../../assets/readme/model-light.webp" width="100%">
</picture>

The first model is set up when you import data. After that:

- Click the model node (or right-click it and choose **Rerun from here**) to open its **Rerun source with changes**
  panel: the model family, which regressors to keep (untick to drop one), the
  covariance (*robust*, *clustered* with a cluster variable, *unadjusted*),
  weights, and the survey design (strata, PSU, FPC, replicate weights and
  method, the single-PSU policy, subpopulation). **Preview source changes**,
  then confirm: the current run stays as it is and the change becomes a new
  child run. To add a variable that was not in the model, start from the data
  (below) or ask the Agent.
- **Fit a model** on a dataset node lets you choose the outcome and predictors.
  **Run OLS** fits the regression on that dataset — for example on the subset a transform produced.
- **Notebook** plans an analysis from a question: describe what you want to
  find out under **Plan**, and it proposes evidence-backed options (models,
  diagnostics, comparisons) to choose from. Nothing runs until you confirm.
- The **Agent** can fit, change and compare models from a sentence (*add
  experience squared*, *run a logit of union on education and female*); each
  is a proposal you confirm.

A model node shows its specification (*realrinc ~ educ + age + sex*), the
estimated equation, and the **Decisions** Arboris made — *Model type: OLS, y
appears continuous; Standard errors: HC3, system default* — each with its
alternatives. *Review required* marks decisions taken by default that you may
want to confirm or change.

### Dates, text and very large numbers as predictors

- A **date** enters the model as days, as in R. Its coefficient is the change in
  the outcome per day, and the result says so. A column with a time of day is
  refused: compute the hours or days you want first.
- A **text** column with up to 20 different values enters as categories. With
  more, the run stops and asks you to choose its type.
- An **outcome** that holds text such as `<1` is refused, with the values and
  the number of rows, instead of being fitted without those rows.
- A predictor's **unit** does not change the conclusions: GDP in units or in
  billions gives the same p-values and fit. When very large or very small values
  would cost accuracy, Arboris solves the model on a rescaled column, reports
  every number in the original units, and notes it on the run's page.

### Comparing two groups before and after an intervention

With repeated cross-sections, different people can appear in each period.
To estimate an unweighted difference in differences, identify the outcome,
a treated-group indicator (1 for treated, 0 for control) and a post-period
indicator (1 after the intervention, 0 before). Check the sample size and
mean outcome for each of the four combinations. Each needs observations with
a measured outcome.

In **Statistical exploration**, select **Summarize** for the outcome, group by
the treatment indicator and filter to the pre-intervention period. Repeat for
the post-intervention period. The two summaries give the nonmissing count
and mean in each cell. In **Ask**, you can request both summaries and the
interaction model in one proposal. Check that all four steps appear on the
card before confirming.

On the dataset node, open **New variable**, choose **interaction** and use the
two indicators as inputs. Name their product, select **Preview transform**,
then **Confirm transform**. On the new data node, open **Fit a model**.
Choose the outcome and select just the two indicators and their product as
predictors. Select **Run OLS**. In **Table**, the product coefficient gives
the treated group's change in mean outcome minus the control group's change,
in the original outcome units. Compare it with the change calculated from
the four cell means. With only one pre-intervention period, a causal
interpretation needs a study-design argument for parallel trends.

### Checking event periods before using HonestDiD

For a panel, check how the time column measures one period. Both sensitivity
restrictions need consecutive whole event times, including the reference
period just before treatment. An observed year can still lack an effect if
the outcome is missing or the comparison group is absent. A gap or an extra
fractional period can leave the average effect on the treated (ATT) available
while preventing both sensitivity intervals. Check the named columns and the
comparison units. Keep real gaps in the calendar. If they cannot be resolved,
report the identified effects without these intervals.

## Results

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../assets/readme/compare-dark.webp">
  <img alt="Saved estimates from two runs side by side" src="../../assets/readme/compare-light.webp" width="100%">
</picture>

The **Table** view shows, for the selected run:

- **Coefficients** — each term by its variable label, with estimate, standard
  error, p-value and 95% CI, plus n, R² and adjusted R² (or the family's own
  fit statistics); significance-star cutoffs are adjustable where stars are
  shown.
- **Table 1** — N, missing, mean and SD of every variable.
- **Statistical evidence** — the tests above.
- **Post-estimation** — joint F tests, White's test and quadratic turning
  points, when a workflow computed them.
- **Figures** — histograms, density and box plots, a correlation heatmap,
  category counts, scatter plots, residual and Q–Q plots, a coefficient plot,
  residuals and fitted values against each regressor. **Ask AI about this
  figure** explains one from its underlying numbers, not its pixels.
- **Statistical exploration** — the explorations you saved.
- **Export data** — the run's datasets (see [Working with data](02-data.md#export)).

**Download the authoritative result table as XLSX** (the **Result table**
button in the Report tab) exports the numbers exactly as computed.

### Reading a saved fit

Check the method version, fit policy and sample size before comparing runs.
In **Compare saved models side by side**, **Units** counts distinct panel
members and **Rows** counts records. Check the original sample when the
basis is unverified. Equal counts alone cannot establish that two samples
match. Effects for different target groups appear on separate rows.
**Review before reuse** points to checks for earlier results. Verify the original
row count, recorded cleaning, independent predictors, weights and groups where
indicated. A missing record means you need to verify the setting. **Rerun**
keeps the recorded method. Use **New analysis** to fit with the current policy.

With **Fit policy 5**, a refusal names the columns to check. Missing values
can leave no joint observations or make two predictors identical on the rows
used. Choose independent predictors based on the research question. When OLS
can retain the same observations and omit a redundant term, the result names it.

- A logit slope measures a change in log-odds. A probit slope is on the
  probit index. Use predicted probabilities to compare two cases. A derivative
  measures a local change, so use a discrete contrast for a binary predictor.
- For a one-unit ratio, the estimate and both limits refer to the same step.
  A log count model with exposure describes a rate per unit of exposure.
  Read interaction terms jointly with the main effects.
- In ordinal regression, cut points separate adjacent categories. In a
  treatment study, read the reported effect for its stated target group.
- Compare AIC and BIC only on the same observations and outcome with compatible
  likelihoods. A missing criterion can mean the likelihood is unavailable.
- In event plots a pointwise interval covers one event time. The simultaneous
  band covers the series jointly. A point without limits has no reported interval.

## The lineage graph

The **Graph** is the record of an analysis. Each run is a chain of nodes —
*Raw input data → Cleaned data → variables → model* — and every rerun,
transform and fork adds nodes rather than changing any. Click a node for its
detail: what it is, the decisions behind it, its lineage path, **Ask AI about
this node**, **Compare with another node…**, and the actions available on it.
Views: *Horizontal*, *Vertical*, *Fit*, *Fullscreen*; **Runs → View all** lists
every run of the project.

## Reports

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../assets/readme/report-dark.webp">
  <img alt="Report draft with linked numbers" src="../../assets/readme/report-light.webp" width="100%">
</picture>

The **Report** tab drafts a report from a run's evidence. **New** starts one;
type what the report should cover in the box at the top, and choose which
results and figures it may draw on (*Include all* / *Exclude all* per group).
The writer may only use numbers from the evidence it is given, and each
number must carry a citation to its source; a draft that breaks this is
rejected, not shown.

Each report carries the **Analysis path** section — every test, model and data
change behind it, written by Arboris from the ledger, not by the AI; see
[Trust and records](05-trust.md#disclosure-in-reports). **Export** downloads
the report; **More formats** offers HTML, Word and LaTeX (.zip).

### Edit the source of a saved report

In **Write by hand**, choose a saved version under **Evidence**. In **Report review**, select a saved writer version. **Edit source and preview** opens the source editor. Markdown and HTML show a live reading view. On macOS with the local TeX resources installed, LaTeX compiles to PDF as you type. **Show LaTeX preamble** opens the generated definitions above the report body. A compile error retains your edits and the last successful PDF.

Click a cited value to see the saved value, source passage and run. When a registered original model is available, **Open original artifact** opens that record. **Check edited numeric citations** compares a directly bound number with its original display. If you change a comparable number, the compiled PDF shows both values and the original on its first page. Uncited interpretation remains author-written prose.

**Save source revision** stores a new edition. **Download current** exports the text currently in the editor, including unsaved edits. A TeX bundle includes the registered evidence and figures needed to rebuild it. The report's original version remains available in report history.
