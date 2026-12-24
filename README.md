<div align="center">

**English** · [简体中文](README.zh-CN.md)

# Arboris

**A local-first, general-purpose tool for statistical data analysis: easy to start with, a built-in
AI Agent, every step traceable back to the data, and every capability available by hand in the GUI.**

[![Release](https://img.shields.io/github/v/release/damndone/Arboris?label=release&color=2f6feb)](https://github.com/damndone/Arboris/releases/latest)
[![License: AGPL-3.0-only](https://img.shields.io/badge/license-AGPL--3.0--only-blue)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776ab)](#requirements)
[![Node.js](https://img.shields.io/badge/node-20.19%2B-5fa04e)](#requirements)

[![Website](https://img.shields.io/badge/Website-arboris--ai.pages.dev-1f2328?style=for-the-badge)](https://arboris-ai.pages.dev/)
[![中文官网](https://img.shields.io/badge/%E4%B8%AD%E6%96%87%E5%AE%98%E7%BD%91-zh-1f2328?style=for-the-badge)](https://arboris-ai.pages.dev/zh/)
[![Manual](https://img.shields.io/badge/Manual-docs%2Fmanual-1f2328?style=for-the-badge)](docs/manual/README.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/graph-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme/graph-light.webp">
  <img alt="Arboris Analysis view: a CSV import, cleaned data, an OLS model and an IV/2SLS model, each with its result" src="docs/assets/readme/graph-light.webp" width="100%">
</picture>

<sub>The <b>Analysis</b> view after the Quick start below: each step of the project, connected from data to result — one import, one OLS run from the GUI and one IV/2SLS run from the CLI,
on the bundled <code>examples/datasets/iv_returns_to_schooling.csv</code> (simulated data). Captured from a local run of v1.9.2.1.</sub>

</div>

---

## What is Arboris?

Arboris is a general-purpose statistical data analysis tool that runs on your own computer. Open a
CSV, Excel, SPSS or Stata file, then work in three equivalent ways:

- **By hand** — menus, a data editor and result tables, designed to be easy to start with.
- **Step by step in the Analysis view** — every import, cleaning step, model and report appears as a
  connected step, so you can see where each result came from, inspect it, rerun it or branch from it.
- **With the Agent** — ask in Chinese or English. The model plans and explains; a deterministic engine
  computes the statistics.

No capability is Agent-only. Without an AI provider, everything except the Agent and AI-written text works.

| | |
|---|---|
| **Numbers you can trust** | Statistics come from the engine, not the model. A number in a reply that matches no result is flagged, with the closest result beside it. |
| **Every step recorded** | Changes add nodes; nothing is overwritten. Reports cite the source of each number. |
| **No significance chasing** | Dropping observations or switching specifications *to reach* significance is refused and logged. |
| **Your data stays local** | Requests go only to the AI provider you configure and, with your approval each time, to external tools you connect. By default the provider sees names, labels, summaries and results, not rows. |

## Features

**Data** — read and write `.sav`/`.zsav`, `.dta`, `.xlsx` and `.csv`. SPSS and Stata files keep their
labels and the metadata each format carries. Filter, recode, merge, append, reshape, aggregate,
deduplicate; each step is a node.

**Descriptives and tests** — `summarize`, frequencies, correlations, t-tests, ANOVA with post-hoc
tests, chi-square, Fisher, nonparametric tests, effect sizes, power, bootstrap and permutation,
multiple-comparison adjustment.

**Models** — OLS, logit, probit, Poisson, negative binomial, GLMs, ordinal and multinomial logit,
quantile, zero-inflated and hurdle, panel fixed/random effects, mixed effects, IV/2SLS and GMM, Cox,
ANOVA/ANCOVA/MANOVA. Robust, clustered, Newey–West and survey-design standard errors; weights; multiple
imputation.

**Post-estimation** — Wald and LR tests, `lincom`, `nlcom`, marginal effects, collinearity,
separation and weak-instrument checks.

**Causal inference** — DiD from TWFE and event studies to Callaway–Sant'Anna, Sun–Abraham and
de Chaisemartin–D'Haultfœuille, Honest-DiD sensitivity, matching, synthetic control.

**Time series and more** — ARIMA/SARIMA, ETS, ARMA–GARCH, VAR/VECM, unit-root and cointegration tests,
PCA, factor analysis, clustering, survival curves, meta-analysis, ROC, spatial statistics, lasso,
ridge and random forests.

**Reports** — drafted from a run's evidence, every number cited, exported to HTML, Word, LaTeX or PDF.
Every analysis exports as a reproducible script.

**Agent** — a visible, editable plan. Three modes: *Review every step*,
*Run read-only analyses* or *Auto within approved plan*. Editing raw data, export and sending data
out are approved one at a time in every mode. Steer, interrupt or rewind at any point; turns survive a restart.

The full list, generated from the code: [capability reference](docs/manual/reference/capabilities.md).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/tables-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme/tables-light.webp">
  <img alt="Arboris Tables view: OLS and IV/2SLS estimates of the same coefficients side by side, each citing its source run, above the coefficient table and Table 1" src="docs/assets/readme/tables-light.webp" width="100%">
</picture>

<sub>Tables view of the same project: saved estimates compared side by side, each with its source.</sub>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/agent-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme/agent-light.webp">
  <img alt="Arboris Agent panel: the summary of a weak-instrument test, a numeric check listing four numbers that match no result, and the approved step" src="docs/assets/readme/agent-light.webp" width="100%">
</picture>

<sub>A real Agent conversation on the same project: compare <code>educ</code> across the OLS and IV runs, then check instrument
strength. In <i>Review every step</i> mode the Agent proposed the first-stage and weak-instrument tests, which ran after approval
(partial F = 103.39). It then divided coefficients by standard errors itself; the numeric check flagged those four t-ratios because no
result contains them. Model: <code>nvidia/nemotron-3.5-super-vl-120b-a12b</code> on NVIDIA's free API.</sub>

The numeric check can miss a wrong number or flag a right one. Check important conclusions against the result tables.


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

```bash
git clone https://github.com/damndone/Arboris.git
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
4. **Run → Validate and run.** The run appears in the Analysis view; open **Tables** for the
   coefficients (`educ` ≈ 1.043 with robust HC1 errors).

### 4. Or from the command line

The CLI calls the same services as the GUI and the Agent, and its runs appear in the same Analysis view:

```bash
.venv/bin/workbench create ~/arboris-projects demo
.venv/bin/workbench run ~/arboris-projects/demo examples/datasets/iv_returns_to_schooling.csv wage --x educ --x age
.venv/bin/workbench run ~/arboris-projects/demo examples/datasets/iv_returns_to_schooling.csv wage \
    --model-type iv_2sls --x age --iv-endog educ --iv-instruments dist --iv-instruments momeduc
```

Each `run` prints its run id; the report is at `runs/<run id>/reports/report.html` inside the
project. `workbench models` lists every model, and `workbench --help` lists every command.

### 5. Turn on the Agent (optional)

Open **Settings** (the gear, top right) and add a provider: a name, an OpenAI-compatible base URL, an
API key and a model. The Agent appears in the right-hand panel; ask it something like
*"Is the return to education robust to using distance to college as an instrument?"*

More in the manual: [Getting started](docs/manual/user/01-getting-started.md) ·
[Working with data](docs/manual/user/02-data.md) · [Analysis](docs/manual/user/03-analysis.md) ·
[The Agent](docs/manual/user/04-agent.md).

## How results are validated

The v1.9.2.1 release checks passed on a clean checkout. All 23 golden, invariant and snapshot checks
matched the default numerical path exactly. The suite passed 18,996 backend tests and 2,534 frontend
tests, plus TypeScript and ESLint. The [release notes](docs/releases/v1.9.2.1-release-notes.md)
list 60 skipped tests and the outstanding external statistical comparisons.

## Status

| | |
|---|---|
| **Released v1.9.2.1** (2026-12-22) | This milestone shares research operation checks across entry points and improves Agent recovery, result attribution and reproducible replay. [Release notes](docs/releases/v1.9.2.1-release-notes.md) |
| **In development** | Formal Agent comparisons, wider external validation of inference policies and broader Rust engine coverage. Saved analyses retain their original numerical path. |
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
