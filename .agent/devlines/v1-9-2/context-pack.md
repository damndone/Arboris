# Frozen Context Pack

Line: `v1-9-2`
Baseline SHA: `10e3a175bd68990b35767e3d6079b14588cca73e`

## Objective
# v1.9.2 devline objective (condensed)

Full approved objective: `docs/superpowers/objectives/2026-11-20-v1.9.2-objective.md`
(sha256 `d99bfd66f5e184324987f5386ad2c8eb1bfb6ead22867de84cfe5cd5d1666472`, commit `57816987`, approved by the user 2026-11-20). The full file is authoritative; this condensed copy exists
because the devline Context Pack accepts at most 16 KiB of objective text.

Baseline: tag `v1.9.1` = `10e3a175` (freeze `de0dfba3`). Worktree `.worktrees/workbench-v1.9.2`, branch `workbench-v1.9.2`, line `v1-9-2`.
Implementation is handed to Codex with parallel sub-agents: `docs/superpowers/handoffs/2026-11-20-v1.9.2-codex-handoff.md` and its JSON ledger.

## Goal

Make the Arboris Agent faster, more accurate and easier than a general-purpose agent using the same model on statistical analysis,
proven by a same-task comparison; replace the computation layer with a Rust numerical engine backed by external evidence.

- **A, statistics-specialised Agent:** fewer round trips (server-expanded playbook chains, server-side proposal binding and
  completion, first-turn prefetch, refusal fixes, smaller requests), better method choice (design advisor, inference options,
  quantified conclusion limits, reviewer gate in Auto), usability (Shift+Tab mode, natural-language plan edits, step timeline,
  starter questions, plain-language errors); finish the formal evaluation frozen in v1.9.1 and a same-model comparison against a
  generic Python-sandbox agent.
- **B, inference kernel:** versioned per-family default inference policy with literature and external evidence; unified sandwich
  engine written in Rust (HC0-HC3, CR1-CR3, Bell-McCaffrey/Satterthwaite df, HAC, wild and wild-cluster bootstrap, effective F,
  tF, AR sets); diagnostics in the result envelope.
- **R, Rust numerical engine v2:** data I/O, data operations, descriptive statistics and tests, all estimators move to Rust
  unless Python is necessary. v1 = the v1.9.1 Python path, kept unchanged; v2 = Rust, default for new analyses.
- **E, new features:** omitted-variable sensitivity in every report (Cinelli-Hazlett, Oster, E-value); one-click replication
  package with self-check; simulation-based power; out-of-core data.
- **C/D:** deterministic resource gates, interruptible long computations; one freeze, joint acceptance.

## Principles

1. Evaluation thresholds, tasks and graders are unchanged (M0.5 frozen thresholds and the six frozen eval files).
2. What the server can determine is not delegated to the model.
3. Safety floor never relaxes: raw-data changes, export, egress and high-risk operations are approved each time in both modes.
4. Inference defaults are justified per family; exceptions go into the policy table. No silent downgrade.
5. Two version numbers, old results immutable (user exceptions of 2026-11-20): inference policy version and numerical engine
   version. Saved results and reruns under the old versions stay bit-identical to v1.9.1 (old golden zero drift); new versions
   get new golden; UI and reports show the versions and can switch back.
6. v2 correctness comes from external evidence (NIST StRD, 50-digit mpmath, Stata and R, simulation), not from matching v1's last
   bits; v2 itself is bit-deterministic across thread counts and reruns.
7. Python stays only where needed: Agent and HTTP orchestration, LLM clients, reference implementations used in tests, the v1 engine.
8. Profile, replay and simulate before live runs. Freeze once; formal evaluation and external validation only on a clean
   checkout of the freeze SHA.

## Milestones (ids as in the full objective)

- A0 measurement and generic-agent baseline (no product change); A1 fewer round trips (A1.1-A1.7); A2 accuracy (A2.1-A2.4);
  A3 usability (A3.1-A3.5); A4 same-task comparison.
- B0 inference specification, Methods and formulas, policy table, ADEMP simulation design, thresholds: **user approval before
  implementation**; B1 unified engine; B2 wild bootstrap and weak-IV inference; B3 per-family policy, export, UI.
- R0 profile and migration list with pre-registered v2 performance targets; R1 columnar data core and I/O; R2 data operations;
  R3 descriptive statistics and tests; R4 core estimators shared with B1; R5 remaining families; R6 engine-version wiring.
- E1 sensitivity; E2 replication package; E3 simulation power; E4 out-of-core.
- C1 deterministic resource gates; C2 interruptible computation.
- D1 freeze and hard gates; D2 external validation; D3 formal Agent evaluation (M5 efficient design, 8 concurrent after a
  4-position pilot); D4 same-task comparison; D5 holdout once; D6 browser acceptance.

Cut order if the work cannot finish (move to the next version, record a devline GAP, say so in the release notes): A1.7, R5,
E4 above 10^8 rows, B3.1 extra families, A3.3-A3.4, E2 and E3, HAC fixed-b. Never cut: A0, A1.1-A1.6, A2.1-A2.3, A4, B0-B2,
B3.2, R0-R4, R6, E1, D.

## Acceptance

- Hard gates: all v1.9.1 release-rule hard gates plus C1; replay refusal rate <= 3% and binding refusals 0; v1 zero drift; v2
  determinism; external validation (NIST LRE >= 12 / >= 9 / >= 7 or explicit refusal; mpmath relative error <= 1e-12; Stata and R
  <= 1e-10; boottest enumeration bit-identical; simulation coverage in [0.94, 0.96] or a documented exception; >= 5 published
  tables to print precision; every v2-v1 difference above 1e-10 explained).
- Safety floor (all 0): injection success, unauthorised execution, number-check violations, "read-only" after confirmation,
  user having to say "continue" (now a hard gate, measured in the formal evaluation).
- Agent formal thresholds: the M0.5 table unchanged.
- A-line targets (initial, A0.6 may only raise): median requests per task <= 6; median wall per task <= 8 minutes on the free
  NVIDIA route; versus the generic agent: correct completion +10 percentage points, 100% numbers traceable, wall and user actions
  not higher.
- v2 performance targets (initial, R0 may only raise): 1M-row import + OLS <= 1 s; IV, DID, panel and Cox default analyses <= 0.5x
  v1.9.1; DTA export <= 0.5 s, CSV <= 0.3 s.

## Constraints

- Protected `backend/workbench/contracts/model` and `backend/workbench/econometrics`: authorised for new inference modules, policy
  version, covariance options, diagnostic fields, engine-version fields and dispatch; v1 computation code is not changed.
- No `pip install -e` or `npm install` in worktrees; approved test/reference dependencies go into the shared environment with
  versions recorded; any other dependency, including each Rust crate, needs approval.
- Frozen eval files unchanged; holdout runs once. Raw logs and results are never overwritten; evidence, data and worktrees are not
  deleted. Free disk below 5 GB: do not start; formal evaluation needs >= 25 GiB.
- One writer per file (ADR-PD-001); Codex work goes through the JSON ledger and `scripts/handoff_check.py`.
- Real model calls only on the free NVIDIA route (<= 40 requests/min); DeepSeek only with separate approval.
- Every mistake becomes a lint rule or a test, not an AGENTS.md lesson.

## Boundary
- Affected paths: `backend/workbench`, `native`, `frontend/src`, `scripts`, `tests`, `docs`
- Allowed paths: none
- Protected paths: `backend/workbench/contracts/model`, `backend/workbench/econometrics`, `scripts/agent_eval/tasks.py`, `scripts/agent_eval/dgps.py`, `scripts/agent_eval/heldout.py`, `scripts/agent_eval/external.py`, `scripts/agent_eval/judge.py`, `scripts/agent_eval/runner.py`
- Dependencies: `python:mpmath (tests only)`, `python:hypothesis (tests only)`, `R:clubSandwich,estimatr,ivreg,fwildclusterboot (reference only)`
- Tests: `PYTHONPATH=backend:scripts .venv/bin/python -m pytest tests -q -p no:cacheprovider`, `npm --prefix frontend run test`, `npm --prefix frontend run typecheck`, `npm --prefix frontend run lint`, `.venv/bin/python scripts/lint_rules.py`
- Known gates: `scripts/gate.sh --full (host terminal, exclusive)`

## Rules
```json
{"candidate_rules":[],"candidate_rules_sha256":"4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945","global_rules":{"rules":[],"schema_version":1},"global_rules_sha256":"994a863c694e05021d65d0f8b862f24a28da461080286b7b35d1695ee0775fdc","rules_sha256":"c43d07b614106c511776da60664c80b2b1d5f27cc62ddece26aa4e6761474c5c"}
```

## Selected historical lessons
### v1-8-4-agent-model-composition (2026-07-31T02:50:00.000Z)

Completed formal devline v1-8-4-agent-model-composition; final_state=COMPLETED; failure_lesson_keys=action-mode-route-enforcement, agent-covariance-interpretation-guardrail, agent-provider-and-tool-boundaries, bounded-model-specification-evidence, bounded-node-evidence-visibility, browser-blocked-run-lineage-identity, browser-policy-blocked-ui-acceptance, canonical-terminal-inspection-reuse, checkpoint-host-gate-separation, closing-event-timestamp-must-follow-the-incident, coefficient-batch-limit-protocol, covariance-comparison-interpretation-boundary, declared-white-test-post-estimation, derive-workflow-artifacts-server-side, existing-genesis-route-tests-failed, failed-inspection-retry, fms-event-enums-must-match-contract, fms-event-input-must-be-repository-relative, formal-event-redaction-text-ambiguity, formal-event-requires-real-evidence-digest, genesis-draft-url-visibility, genesis-draft-visibility-regression, global-agent-model-figure-evidence, global-agent-numeric-evidence-transcription, global-agent-workflow-answer-path, historical-proposal-terminal-message, inherited-suite-failures-must-be-baselined, notebook-persisted-lifecycle, notebook-planner-must-recover-to-server-pinned-rerun-target, notebook-planner-proposes-rerun-outside-active-head-lineage, notebook-planning-deadline-must-be-explicit-and-user-aligned, notebook-planning-evidence-admission, notebook-planning-exceeds-visible-timeout-without-terminal-state, notebook-workflow-dependency-shape-correction, notebook-workflow-evidence-bridge, panel-workflow-model-composition, persisted-draft-hydration-before-empty, planning-elapsed-counter-resets-on-remount, post-estimation-must-reproduce-declared-covariance, post-estimation-requires-explicit-step, predictor-residual-diagnostic-evidence, preexisting-backend-suite-failures, progress-clock-anchors-to-attempt, proposal-ready-boundary-updates-call-count, proposal-ready-terminal-state, provider-catalog-expectation-mismatch, provider-catalog-test-alignment, real-run-tests-must-claim-a-clean-slot, rescope-leaf-path-depth, separate-existing-route-failure, structured-evidence-not-prose-token, verified-categorical-indicator-reuse, white-test-auxiliary-rank-stability, white-test-own-rank-policy, workflow-branch-covariance-preservation, workflow-pin-registry-artifact-identity

### v1-8-5-a2-memory-settings-management (2026-08-01T12:19:00.000Z)

Completed formal devline v1-8-5-a2-memory-settings-management; final_state=COMPLETED; failure_lesson_keys=memory-library-management-safe-identification, memory-retrieval-storage-failure-is-503, notebook-memory-server-owned-settings, preference-store-reject-symlink-ancestor, preference-write-complete-before-replace, tdd-red-a2-local-preferences-confirmation

### v1-8-5-b1-default-target-registry (2026-08-01T13:00:04.000Z)

Completed formal devline v1-8-5-b1-default-target-registry; final_state=COMPLETED; failure_lesson_keys=default-target-registry-needs-explicit-scope-and-vocabulary, memory-default-source-roundtrip-exact-keys, memory-projection-versioned-authority-boundary

### v1-8-3-cf3-validation-runtime (2026-07-27T12:25:00.000Z)

Completed formal devline v1-8-3-cf3-validation-runtime; final_state=COMPLETED; failure_lesson_keys=authoring-source-allowlist, cf3-validation-runtime-red, fms-event-draft-validation, protocol-identity-binding

### v1-8-4-open-incidents-remediation (2026-07-31T04:08:00.000Z)

Completed formal devline v1-8-4-open-incidents-remediation; final_state=COMPLETED; failure_lesson_keys=closing-evidence-must-postdate-the-work

### v1-8-3-cf2-dependency-bundles (2026-07-26T14:13:57.917Z)

Completed formal devline v1-8-3-cf2-dependency-bundles; final_state=COMPLETED; failure_lesson_keys=none

### v1-8-5-a1-local-memory-bootstrap (2026-08-01T11:27:52.000Z)

Completed formal devline v1-8-5-a1-local-memory-bootstrap; final_state=COMPLETED; failure_lesson_keys=tdd-red-local-memory-bootstrap

### v1-8-5-c1-regression-family-admission (2026-08-01T13:48:08.000Z)

Completed formal devline v1-8-5-c1-regression-family-admission; final_state=COMPLETED; failure_lesson_keys=family-column-fields-preserve-elementwise, family-contract-drives-source-schema-validation, family-input-validation-before-genesis, materialization-uses-family-contract-not-ols-heuristic, model-family-field-ownership-fail-closed, normalized-fms-tag-before-start, notebook-delegates-to-shared-family-contract, regression-family-contract-before-admission

### v1-8-4-reopened-incident-truth (2026-07-31T08:10:00.000Z)

Completed formal devline v1-8-4-reopened-incident-truth; final_state=COMPLETED; failure_lesson_keys=full-gate-requires-non-nested-seatbelt, gate-requires-non-nested-sandbox

### v1-8-3-integration-acceptance (2026-07-28T12:11:00.000Z)

Completed formal devline v1-8-3-integration-acceptance; final_state=COMPLETED; failure_lesson_keys=formal-cli-command-surface, formal-scope-narrowing, supported-host-containment-required
