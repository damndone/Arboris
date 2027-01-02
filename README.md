<div align="center">

**English** · [简体中文](README.zh-CN.md)

# Arboris

**Research, made clear.**

Statistics on your computer. Every number traceable.

[![Latest release](https://img.shields.io/github/v/release/damndone/Arboris?label=latest&color=2f6feb)](https://github.com/damndone/Arboris/releases/latest)
[![v1.9.2.2 Beta](https://img.shields.io/badge/beta-v1.9.2.2-9a6700)](https://github.com/damndone/Arboris/releases/tag/v1.9.2.2)
[![License: AGPL-3.0-only](https://img.shields.io/badge/license-AGPL--3.0--only-blue)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776ab)](#requirements)
[![Node.js](https://img.shields.io/badge/node-20.19%2B-5fa04e)](#requirements)

[![Website](https://img.shields.io/badge/Website-arboris--ai.pages.dev-1f2328?style=for-the-badge)](https://arboris-ai.pages.dev/)
[![中文官网](https://img.shields.io/badge/%E4%B8%AD%E6%96%87%E5%AE%98%E7%BD%91-zh-1f2328?style=for-the-badge)](https://arboris-ai.pages.dev/zh/)
[![Manual](https://img.shields.io/badge/Manual-docs%2Fmanual-1f2328?style=for-the-badge)](docs/manual/README.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/map-dark.webp">
  <img alt="Arboris Analysis view: one 3,200-row panel branching into six models, each linked to its result" src="docs/assets/readme/map-light.webp" width="100%">
</picture>

<sub>One dataset, six models, one map. Real runs of v1.9.2.1 on simulated data.</sub>

</div>

**Which version should I use?** `main` now includes [v1.9.2.2 Beta](docs/releases/v1.9.2.2-release-notes.md).
[v1.9.2.1](https://github.com/damndone/Arboris/releases/tag/v1.9.2.1) remains the latest non-Beta release.
See [validation and limitations](#how-results-are-validated) before using either version for published work.

## What is Arboris?

A general-purpose statistics tool that runs on your own computer. Open a CSV, Excel, Parquet, SQLite, SPSS or Stata
file, then work by hand, step by step on the map, or by asking the Agent in English or Chinese.
All three use the same engine, and no capability is Agent-only.

| | |
|---|---|
| **Numbers you can trust** | The engine computes the statistics, not the model. A number in a reply that matches no result is flagged. |
| **Every step recorded** | Changes add steps; nothing is overwritten. Reports cite the source of each number. |
| **No significance chasing** | Dropping observations or switching specifications *to reach* significance is refused and logged. |
| **Your data stays local** | Requests go only to the AI provider you configure and to external tools you approve. By default the provider sees names, labels, summaries and results, not rows. |

## What changed in the Beta?

- **Import and compare.** Open a Parquet file or choose a table in a SQLite database. Compare saved
  models in **Tables → Compare**. The top-level **Plans** tab compares analysis plans.
- **Check the statistical settings.** Eligible new cross-sectional OLS fits default to HC3.
  Logit, probit and Poisson now use supported survey designs. Check the sample and standard errors
  before comparing conclusions across versions.
- **Revisit earlier findings.** If your work involved long numeric IDs, complex surveys, staggered
  treatment or repeated measures, start with the [review checklist](docs/releases/v1.9.2.2-release-notes.md).
  Back up the project before opening it. In a copy, import the original data with **New analysis**.
  **Rerun** keeps the saved rules and can reproduce an earlier error.

## See it

<table>
<tr>
<td width="50%" valign="top">
<b>Agent: three estimates, one answer</b>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/agent-dark.webp">
  <img alt="Agent panel comparing the training effect from OLS, fixed effects and Callaway–Sant'Anna in one table" src="docs/assets/readme/agent-light.webp" width="100%">
</picture>
</td>
<td width="50%" valign="top">
<b>Add step: 173 operations, one search away</b>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/methods-dark.webp">
  <img alt="Add step panel with 173 operations grouped by purpose" src="docs/assets/readme/methods-light.webp" width="100%">
</picture>
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>Data: preview the change, keep the original</b>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/data-dark.webp">
  <img alt="Data view computing a new variable, with a preview before it is applied" src="docs/assets/readme/data-light.webp" width="100%">
</picture>
</td>
<td width="50%" valign="top">
<b>Model: estimates, intervals and checks</b>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/model-dark.webp">
  <img alt="OLS result with clustered standard errors, a coefficient table and an interval plot" src="docs/assets/readme/model-light.webp" width="100%">
</picture>
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>Charts: diagnostics already drawn</b>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/charts-dark.webp">
  <img alt="Residual, Q-Q and coefficient plots of the same run" src="docs/assets/readme/charts-light.webp" width="100%">
</picture>
</td>
<td width="50%" valign="top">
<b>Compare: models side by side</b>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/compare-dark.webp">
  <img alt="OLS and panel fixed-effects estimates side by side, each citing its source run" src="docs/assets/readme/compare-light.webp" width="100%">
</picture>
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>Report: every number links to its result</b>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/report-dark.webp">
  <img alt="Report draft whose coefficients and intervals link to the saved result" src="docs/assets/readme/report-light.webp" width="100%">
</picture>
</td>
<td width="50%" valign="top">
<b>Time series: ARMA–GARCH with rolling validation</b>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/timeseries-dark.webp">
  <img alt="ARMA–GARCH result with the selected orders and the status of each check" src="docs/assets/readme/timeseries-light.webp" width="100%">
</picture>
</td>
</tr>
</table>

<details>
<summary>Reproduce these screens</summary>

The panel is [`examples/datasets/wage_panel.dta`](examples/datasets/wage_panel.dta): 400 simulated workers
over 2016–2023. After the [install](#quick-start):

```bash
.venv/bin/workbench create ~/arboris-projects training
P=~/arboris-projects/training; D=examples/datasets/wage_panel.dta
.venv/bin/workbench run $P $D log_wage --model-type ols --x educ --x exper --x female --x trained --covariance clustered --entity-col worker_id
.venv/bin/workbench run $P $D log_wage --model-type panel_ols --x hours --x trained --entity-col worker_id --time-col year --covariance clustered
.venv/bin/workbench run $P $D log_wage --model-type iv_2sls --x exper --x female --iv-endog educ --iv-instruments near_college
.venv/bin/workbench run $P $D log_wage --model-type cs_did --entity-col worker_id --time-col year --did-cohort-col first_trained --cs-control-group never --honest-did
.venv/bin/workbench run $P $D promoted --model-type logit --x educ --x exper --x female --x trained
.venv/bin/workbench run $P $D sick_days --model-type negative_binomial --x educ --x female --x trained
```

The time-series screen uses the bundled VIX series with its blank dates removed. The Agent conversation is
real, on NVIDIA's free API with `nvidia/nemotron-3.5-super-vl-120b-a12b`; another run may word it differently.

</details>

## Features

| | |
|---|---|
| **Data** | Read and write `.sav`/`.zsav`, `.dta`, `.xlsx` and `.csv` with labels and metadata. Read Parquet and SQLite. Filter, recode, compute, merge, append, reshape, aggregate, deduplicate, fill missing values. |
| **Descriptives and tests** | Summaries, frequencies, correlations, t-tests, ANOVA with post-hoc tests, chi-square, Fisher, nonparametric tests, reliability, effect sizes, power, bootstrap, permutation, multiple-comparison adjustment. |
| **Models** | OLS, logit, probit, Poisson, negative binomial, GLM, ordinal, multinomial, quantile, zero-inflated, hurdle, panel fixed and random effects, mixed effects, IV/2SLS, GMM, Cox, ANOVA/ANCOVA/MANOVA. |
| **Inference** | Robust, clustered, Newey–West and survey-design standard errors; weights; multiple imputation; Wald and LR tests, `lincom`, `nlcom`, marginal effects; collinearity, separation and weak-instrument checks. |
| **Causal** | DiD from TWFE and event studies to Callaway–Sant'Anna, Sun–Abraham and de Chaisemartin–D'Haultfœuille, Honest-DiD, matching, synthetic control. |
| **Time series** | ARIMA/SARIMA, ETS, ARMA–GARCH, VAR/VECM, unit-root and cointegration tests. |
| **Multivariate and prediction** | PCA, factor analysis, clustering, survival curves, meta-analysis, ROC, spatial statistics, lasso, ridge, random forests. |
| **Reports** | Trace figures to their source runs. Export HTML, Word, LaTeX or a print-ready page for PDF. **Analysis → Reproduce** lists the scripts available for the run. |
| **Agent** | A visible, editable plan and three modes: *Review every step*, *Run read-only analyses*, *Auto within approved plan*. Editing raw data, export and sending data out always need your approval. |

The full list, generated from the code: [capability reference](docs/manual/reference/capabilities.md).
The Agent's numeric check can miss a wrong number or flag a right one; check important conclusions against the
result tables.

## Quick start

### Requirements

| | Version | Needed for |
|---|---|---|
| Python | 3.11 or newer | the backend and the `workbench` CLI |
| Node.js | 20.19 or newer (22.13+, 24) | the web interface |
| Rust and Cargo | 1.89 or newer | the local journal and MCP runtime on macOS or Linux |
| C++ compiler | any recent | optional numerical cores |
| macOS | — | the default launcher, which runs a macOS sandbox check |

These steps were checked on macOS (Apple silicon) with Python 3.14 and Node.js 24.

### 1. Install

The commands below pin the Beta. To install the previous release, replace `v1.9.2.2` with `v1.9.2.1`.
Omitting `--branch` follows the development branch, which changes over time.

```bash
git clone --branch v1.9.2.2 https://github.com/damndone/Arboris.git
cd Arboris
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cargo fetch --locked --manifest-path native/research/Cargo.toml
.venv/bin/python native/research/build.py
(cd frontend && npm ci)
```

Optional — build the native (Rust and C++) numerical cores. Analyses that have a Python reference run
without them:

```bash
.venv/bin/python scripts/build_native.py
```

### 2. Start

From the repository root:

```bash
.venv/bin/python scripts/run_local_demo.py
```

It starts the backend and the web interface together. Open the address printed after **Arboris ready**
(**http://127.0.0.1:5173** by default); Ctrl+C stops both. The backend answers only this computer.

To run them in two terminals instead, use `./scripts/run-local-contained.sh` and
`cd frontend && npm run dev`.

Not on macOS? Start the backend with
`.venv/bin/uvicorn workbench.api:app --host 127.0.0.1 --port 8000` and the web interface with
`cd frontend && npm run dev` (untested off macOS).
In that profile sandboxed code execution and linear mixed models are refused; everything else runs.

### 3. Your first analysis (in the GUI)

1. **New project** — enter a *Name* and a *Location* (an absolute path), then **Create project**.
2. **Import data** — choose `examples/datasets/iv_returns_to_schooling.csv` from the repository
   (300 rows, simulated), then **Save table**.
3. **Model** — *Model type* **OLS (linear)**, *Dependent variable* `wage`, *Regressors* `educ, age`,
   then **Save model**.
4. Choose **Run → Validate and run**. In **Tables**, find the `educ` row. With the Beta defaults,
   the estimate is **1.042861** and the HC3 standard error is **0.037073** (300 observations).

### 4. Or from the command line

The CLI calls the same services as the GUI and the Agent, and its runs appear in the same Analysis view:

```bash
.venv/bin/workbench create ~/arboris-projects demo
.venv/bin/workbench run ~/arboris-projects/demo examples/datasets/iv_returns_to_schooling.csv wage --x educ --x age
.venv/bin/workbench run ~/arboris-projects/demo examples/datasets/iv_returns_to_schooling.csv wage \
    --model-type iv_2sls --x age --iv-endog educ --iv-instruments dist --iv-instruments momeduc
```

The first run fits the same OLS model. The second uses `dist` and `momeduc` as instruments for
`educ` and estimates its coefficient as **0.518544**. Each run prints its ID. Open
`runs/<run id>/reports/report.html` in the project to inspect the report. Use `workbench models`
to list the models and `workbench --help` to see all commands.

### 5. Turn on the Agent (optional)

Open **Settings** (the gear, top right) and add a provider: a name, an OpenAI-compatible base URL, an
API key and a model. The Agent appears in the right-hand panel; ask it something like
*"Is the return to education robust to using distance to college as an instrument?"*

More in the manual: [Getting started](docs/manual/user/01-getting-started.md) ·
[Working with data](docs/manual/user/02-data.md) · [Analysis](docs/manual/user/03-analysis.md) ·
[The Agent](docs/manual/user/04-agent.md).

## How results are validated

**v1.9.2.2 Beta.** The [comparison report](docs/superpowers/evaluations/2027-01-01-v192-beta.md)
covers 129 numerical comparisons with R and Stata. In six synthetic projects created with v1.9.2.1,
81 files from processing, tests and model fits matched byte for byte on rerun. Opening **Tables** can
still add plots and update an index. See the [project checks](docs/superpowers/evaluations/2027-01-01-v192-beta-repairs.md).

**Two checks remain open.** After the final performance fixes, 1,633 targeted tests passed.
The full suite was not rerun on that revision (Y93). Measurements under load did not establish
that the performance limits were met (Y94). The Beta and its inclusion in `main` carry both risks.

**v1.9.2.1.** Its release checks passed with 18,996 backend tests, 2,534 frontend tests and
23 zero-drift checks. The [release notes](docs/releases/v1.9.2.1-release-notes.md) cover 60 skipped
tests and the circumstances in which earlier results need review.

## Status

| | |
|---|---|
| **[v1.9.2.2 Beta](docs/releases/v1.9.2.2-release-notes.md)** (2027-01-01) | Prerelease with corrections to data import, estimation and tests. The Agent checks which run supplied a reported number. Eligible OLS and Poisson fits can opt into the experimental Rust v2 estimator. |
| **[v1.9.2.1](docs/releases/v1.9.2.1-release-notes.md)** (2026-12-22) | Latest non-Beta release. Introduced shared research checks and improved Agent recovery and reproducible replay. |
| **In development** | The next phase of the Rust migration will use the Beta as its baseline. Formal Agent comparisons and wider statistical validation remain open. |
| **Planned** | A research pack for quantitative finance: factor research and strategy validation. See the [roadmap notes](docs/superpowers/roadmap/). |

Every version: [release notes](docs/releases/) · [GitHub Releases](https://github.com/damndone/Arboris/releases) ·
[history and archives](docs/history/README.md).

## Documentation

- [User manual](docs/manual/README.md) — getting started, data, analysis, the Agent, trust and records.
- [Developer handbook](docs/manual/README.md#for-people-extending-arboris) — architecture, extending,
  testing and release.
- [Trust and records](docs/manual/user/05-trust.md) — the analysis ledger, data sharing with AI
  providers, accuracy evidence.

## Running locally: the security model

- The backend accepts only loopback host names and requests whose `Origin` is the UI
  (`http://localhost:5173` by default, which also covers `127.0.0.1` and `[::1]` on that port).
  Another web page cannot drive or read it. Refusals return `403` and are logged to
  `~/.workbench/egress_audit.jsonl`.
- To use another UI port or host name, allow it explicitly:
  `WORKBENCH_ALLOWED_ORIGINS=http://localhost:5190` or `WORKBENCH_ALLOWED_HOSTS=workbench.test`.
- One worker only: the backend refuses `WORKBENCH_WORKERS` or `WEB_CONCURRENCY` other than `1`.

## Development

```bash
.venv/bin/python -m pytest                     # backend suite
(cd frontend && npm test && npm run typecheck)  # frontend tests and types
python3 scripts/lint_rules.py                   # project lint rules
bash scripts/gate.sh --full                     # the full release gate
```

Start with [CONTRIBUTING.md](CONTRIBUTING.md); the full project rules, for people and coding agents, are in
[`AGENTS.md`](AGENTS.md). Report security problems as described in [SECURITY.md](SECURITY.md).

| Path | Contents |
|---|---|
| `backend/workbench/` | Engine, model packs, contracts, HTTP layer, Agent |
| `frontend/src/` | React UI: data editor, Analysis view, results, Agent panel, reports |
| `native/` | Rust and C++ numerical cores |
| `tests/` | Backend suite, reference oracles, golden and invariant snapshots |
| `docs/manual/` | User manual and developer handbook |
| `docs/releases/` | Release notes, one per version |
| `examples/datasets/` | Small sample datasets used above |

## License

Copyright (C) 2026 damndone.

Arboris is free software, licensed under the [GNU Affero General Public License, version 3 only](LICENSE)
(AGPL-3.0-only). You may use, study, change and share it. If you distribute a modified version, or let
others use one over a network, you must offer them its complete source code under the same license.

For a commercial license without these terms, contact the author through
[GitHub](https://github.com/damndone).
