# Gaps found while preparing the example data

To: Codex. Ledger: `docs/superpowers/handoffs/2026-12-24-example-data-gaps-tasks.json`. It continues the task ids of
the `2026-12-23-website-capability-gaps` ledger on `fix/agent-active-run`.

- **W06 SPSS ids.** Seen on v1.9.2.1: SPSS stores numbers as floating point, so OLS clustered by
  `worker_id` from a `.sav` file stops with `OLS_CLUSTER_TYPE_UNSUPPORTED`. The same data in `.dta`
  runs. The refusal is in `backend/workbench/econometrics/ols_contract.py`.
- **W07 VIX example.** `examples/datasets/VIXCLS.csv` has blank dates. ARMA-GARCH stops with
  `VALUE_PARSE_FAILED: value column contains missing entries` and offers no way on.
