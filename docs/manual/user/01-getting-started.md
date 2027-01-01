# Getting started

## Starting Arboris

Start the local backend and web interface together from the project checkout.

```bash
.venv/bin/python scripts/run_local_demo.py
```

Open the loopback URL printed after **Arboris ready**. The launcher verifies
both processes and checks the API through the frontend port. Keep the terminal
open during the demo. Ctrl+C stops both servers. To choose other ports, pass
`--api-port 8190 --ui-port 5190`. The backend can also run on its own with
`./scripts/run-local-contained.sh`.

`run-local-contained.sh` starts the backend in the profile that allows
sandboxed code (`code.execute`) and linear mixed models; the plain
`uvicorn workbench.api:app` start refuses both. To use the Agent, configure a
language-model provider under **Settings** (the gear at the top right): a
provider name, its base URL, an API key and a model. Without one, everything
except the Agent and AI-written text works.

## Projects

A project is a folder: your imported data, every run, and the project's
records (the Agent's conversations, the analysis ledger, the data-sharing
policy) live inside it. Nothing is stored anywhere else.

**Home → New project** asks for a *Name* and a *Location* (an absolute path the
backend can reach, e.g. `/Users/you/research`); the project is created as a
folder inside that location and opens straight into the import
step. **Home** lists recent projects. Opening Arboris again takes you back to
the last one. If a project folder has been moved or deleted, you get *Run not
found* with **Back to Home**, which shows the project as stale with a
**Remove** button (removing it from the list leaves files on disk alone).

## Importing data

**New analysis** in the top bar (or **Import data** in a project with no
analyses yet) opens the **New analysis** card in the middle of the page. Each
analysis is a new chain on the project's graph, and this card sets up its
first steps. It has four steps, done in order.

**1. Data file.** Choose a file:

| Format | What comes with it |
|---|---|
| CSV (`.csv`) | values only |
| Excel (`.xlsx`) | values; choose the sheet in step 2 |
| Parquet (`.parquet`, `.pq`) | values and column types |
| SQLite (`.sqlite`, `.sqlite3`, `.db`) | values; choose the table in step 2 |
| SPSS (`.sav`, `.zsav`) | variable labels, value labels, user-missing codes, measurement levels |
| Stata (`.dta`) | variable labels, value labels |

The card reports the rows and columns found, and shows one card per variable
with its type, number of distinct values, mean and standard deviation. For
SPSS and Stata files, the codes the file declares as missing (in the GSS,
−100 "inapplicable", −99 "no answer", −98 "don't know" ...) are left out of
those figures, so the cards describe answers, not codes. The original file is
copied into the project and never changed.

Parquet and SQLite files are read exactly: text such as `007` stays text, dates
stay dates, and decimal amounts become ordinary numbers. In a SQLite column that
mixes text and numbers, every value becomes text. A column that cannot be kept
exactly (binary data, lists, or whole numbers beyond 2⁵³ beside missing values)
is refused by name. So is a database in write-ahead-log mode, whose newest rows may be in a separate
`-wal` file: close the programs that use it and run `PRAGMA journal_mode=DELETE`
first. Tables are offered; views are not.

A model prepares a Parquet or SQLite table as it does any other file: a text or date
column whose values all read as numbers becomes numeric. The *Cleaned data* step
lists every converted column. The dataset in the Data panel keeps the original
values.

**2. Table.** For Excel, the sheet; for SQLite, the table. *Transpose* is for a
CSV, Excel, SPSS or Stata file stored sideways (variables in rows). **Save table**.

**3. Model.** The first analysis of the project:

- *Model type* — **Auto (infer from y)** picks OLS for a continuous outcome,
  logit for a binary one, Poisson for counts, and multinomial or ordinal logit
  for categories. Or choose one of 22 families directly: OLS, logit,
  probit, Poisson, negative binomial, GLMs, panel OLS, linear mixed effects,
  IV/2SLS, four difference-in-differences estimators, ANOVA/ANCOVA,
  multinomial and ordinal logit, quantile regression, Cox, ARMA-GARCH, ETS.
- *Impute missing values (MICE)* — off by default: rows missing a model
  variable are dropped (complete cases), which the run reports. Consider it
  when more than 5–10% of rows would be dropped.
- *Frequency*, *Analysis* and *Sampling weight* — a sampling weight also needs
  a survey design (strata, PSU, FPC or replicate weights); without one the run
  is refused rather than guessed.
- *Covariance* — *Robust (HC3)* (the default for a new OLS analysis, Stata's
  `vce(hc3)`), *Robust (HC1)* (`vce(robust)`), *Clustered*, *Unadjusted* (what
  `regress` reports without options) or *Newey-West (HAC)*. An analysis saved
  before v1.9.2 keeps the standard errors it was run with, also when you rerun it.
- *Dependent variable (y)* and *Regressors (x)* — pick y from the list, then
  type the regressors or tick **x** on the variable cards. Choosing y fills x
  with every other variable; clear it and list the ones you want.

**Save model**, then **4. Run → Validate and run**. The run appears in the
**Runs** list on the left and in the graph; the **Logs** tab at the bottom
shows each stage as it completes.

Rows are never removed silently. Identical rows are kept — in survey data they
are different people — and the run tells you how many there are; declared
missing codes are treated as missing and reported per variable.

## The workbench

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../assets/readme/map-dark.webp">
  <img alt="Analysis view with one dataset and six models" src="../../assets/readme/map-light.webp" width="100%">
</picture>

| Tab | What it shows |
|---|---|
| **Home** | Recent projects, a new project, and a box to ask the Agent. |
| **Data** | The Data View and Variable View of a dataset, with transforms, export and AI sharing settings. See [Working with data](02-data.md). |
| **Analysis** | The lineage graph: every stage of every run as a node. Click a node for its details and the actions on it. |
| **Tables** | Coefficients, Table 1, saved models side by side, statistical evidence and table export. |
| **Report** | The report writer, the analysis path, and exports (HTML, Word, LaTeX, PDF). |
| **Plans** | Plan an analysis in words; Arboris proposes evidence-backed options and nothing runs until you confirm. |

The **Agent** is the panel on the right. At the bottom: **Timeline**, **Runs**,
**Logs** and **Activity**. At the top right:
**New analysis** (a new chain on the graph, starting from a data file) and
**Add step** (continue from the selected node: a cleaning step, a test, a
model or a post-estimation). To change a step and run it again, click its node
and use **Rerun source with changes**, or right-click it and choose **Rerun
from here**.
