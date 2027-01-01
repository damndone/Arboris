# Arboris — project rules for coding agents

This file is the single source of project rules for every agent working in this
repository (Codex, Claude and their subagents). It applies to Arboris only; do
not copy these rules into user-level or system-level instruction files.

- Rules are short and stated once. Where a script enforces a rule, it is named in
  brackets. Procedures live in `docs/superpowers/README.md`; the user's
  decisions, with dates and reasons, live in `docs/superpowers/decisions.md`.
- Changing this file is a user decision. `scripts/lint_rules.py` pins its
  SHA-256, so an edit fails lint until the user approves it and the pin is
  updated in the same change. Record the decision in `decisions.md` too.
- A new lesson from a defect becomes a lint rule or a regression test whose
  message says the fix. It does not become a new paragraph here.
- Every checkout follows main's copy of this file. The gate, the storage guard
  and every round preflight refuse a checkout whose AGENTS.md is behind main;
  merge `main` first. Frozen baselines (HEAD at a `v*` or `archive/worktree/*`
  tag) are exempt [scripts/rules_sync.py].
- Talk to the user in Chinese. Code, commit messages and this file are in
  English.

## 1. Authority: what needs the user

- Do without asking: tests, lint, documentation, replays, lossless compression,
  reversible code fixes inside the approved scope, and fixes that make a safety
  check more accurate (report what changed).
- Ask first, every time: loosening a gate, threshold, permission or egress
  control; spending money (paid model APIs included); push, PR merge, tag,
  release or dependency installation; deleting data, evidence, branches or
  worktrees; editing this file or `local/STORAGE_BUDGET.json`.
- A reversible decision that blocks progress goes on the decision list with a
  recommendation and a deadline. If there is no reply by then, act on the
  recommendation and list it in the next report.
- An approval covers the action it names, not later ones of the same kind.
  Preserve unrelated changes in any checkout you touch.

## 2. Versions, worktrees and parallel work

- Keep every development worktree, including feature, fix, parallel, QA and
  integration worktrees, under `.worktrees/<name>` in the primary project
  checkout. Verify the path and branch with `git worktree list --porcelain`
  before starting. If a tool created a new checkout elsewhere, relocate it
  with `git worktree move` and verify it before doing any work.
- One version, one worktree: `.worktrees/workbench-vX.Y.Z`, created from
  `origin/main` before any document or code for it. Small fixes fold into the
  current version; there are no separate patch versions.
- One version, one formal development line, opened with
  `scripts/devline_control.py start` once the objective, exact baseline SHA,
  boundaries, tests and known gates are approved. Before implementing, read
  `.agent/devlines/<line_id>/CONTEXT_PACK.md`,
  `.agent/development/global_rules.md`, the relevant retrospectives and the
  accepted ADRs in `docs/superpowers/specs/` (ADR-PD-001, parallel
  development, is binding).
- Never hand-edit `.agent/devlines`. Append material FAILURE, ERROR, GAP,
  WASTE, REVIEW, GATE and STATE_CHANGE events to the line's `events.jsonl`
  through the CLI; correct a frozen scope only with
  `scripts/devline_control.py rescope-context --line <line_id> --affected-path <path>`
  (plus explicit `--allow-path` values for an allowlist change). Verify and
  regenerate `RETROSPECTIVE.md` before closing. Legacy `scripts/devline_memory.py`
  records are migration evidence only. Devline verification is a process gate,
  never product, numerical, browser, performance or release evidence.
- Parallel lanes each get their own worktree from the same locked base; two
  writers never change the same file at once; feature branches never merge
  straight into `main`.
- Keep handoff documents, task ledgers, contracts, check scripts, fixtures
  and reproduction instructions in the repository. Use relative paths and
  Git to locate checkouts. Another agent must be able to resume from the
  project alone, without a private agent directory, chat or absolute path
  tied to one machine. Keep raw evidence in the checkout's `local/` (§10).
- Agent handoffs use a JSON task ledger in `docs/superpowers/handoffs/`
  with allowed paths and "done when" checks [lint `project-handoff-paths`].
  End with the output of `scripts/handoff_check.py check <ledger>`.
- Worktrees share the main checkout's dependencies
  (`scripts/link-shared-deps.sh`); never run `npm install` or `pip install -e`
  in a worktree [gate preflight, check_dev_env.py].
- Retention: `workbench-v1.8.8-final` is permanent; keep the five most recent
  versions live; tag before retiring a worktree or deleting a branch
  (`archive/worktree/*`, `archive/branch-tip/*`, `archive/local-only/*`, and
  `refs/private/*` for histories with secrets) [pre-push hook]. Ask before
  removing a worktree or clearing caches. Procedures: README §3–§5.

## 3. Product invariants

- Accuracy and safety are the foundation. Ease of use and AI features never
  trade them away.
- Manual-first: every capability works in the local GUI without a model or
  network. The Agent, the CLI and the GUI call the same declared operation,
  validation and lineage. No capability is Agent-only. Plan, approval,
  progress, stop, edit, retry and recovery stay visible where they apply.
- Composable by declaration: behaviour follows from the properties a model or
  operation declares. Shared code never branches on model-family literals
  (such as `"ols_1"` or `family in ("logit",)`), never hard-codes a workflow,
  and never patches a single case or task. Fix the general rule.
- No significance chasing: dropping observations, redefining variables or
  choosing specifications in order to reach significance is refused
  structurally, not by prompt, and is recorded in the analysis ledger.
- No silent degradation: when a method cannot be computed, refuse explicitly,
  name the cause (and the observations involved), and offer the alternatives.
- Default-path numbers are bit-identical across releases (coefficients,
  standard errors, test statistics; golden, invariant and snapshot suites at
  zero drift). Never widen a reference tolerance. A faster engine that is not
  bit-identical is not connected to the default path. Three approved
  exceptions apply only to new analyses and always carry a version label: a
  versioned inference policy (such as HC1 to HC3); numerical engine v2 (Rust) as
  the default for new analyses with engine v1 (the v1.9.1 Python path)
  unchanged; and a versioned column-type rule and a versioned rescaled fit, for
  new analyses only.
  Saved results and reruns on the old version stay bit-identical; the new
  version has its own golden suite, rests on external evidence (NIST,
  high-precision references, Stata and R, simulation), is named in the UI and
  reports, and can be switched back.
- Statistical conventions are settled against at least two independent
  reference implementations (for example Stata and R), across the full
  settings grid. When two approaches are possible, take the more rigorous one.
- Reports state what is released, what is in development and what is only
  registered, separately. They never claim an unmet threshold.
- Every change makes three experiences better together and breaks no existing
  feature: the user's, the developer's and the AI Agent's. A change that helps
  one by hurting another is redesigned. The PR description and release notes
  state the effect on each.

## 4. Interface

- Product UI strings are in English. The light / auto / dark theme switch must
  not regress. Every control works (no decorative controls). Layouts work from
  a phone to a large desktop.
- Show only what the user acts on or reads. Remove slogans, explanatory text
  and secondary labels. If the interface is unclear without them, the layout is
  wrong: redesign it instead of adding words.

## 5. Engineering and review

- New code is Rust, or C++ inside an existing C++ native module, unless another
  language is necessary: TypeScript for the frontend; Python only for glue to
  Python-only libraries, the HTTP layer, orchestration and tests. Anything on a
  performance path (numerics, data I/O, parsing, million-row work) is native.
  A new Python or TypeScript module that computes says in its PR why it cannot
  be native. Native code on the default path follows the bit-identical rule.
  A new toolchain or crate dependency needs approval like any dependency.
- No comments in code. If code needs explaining, rename the variable or
  function, or add a test that shows the behaviour. Docstrings, doc comments
  (`///`, `//!`, `/** */`) and tool directives (`# noqa`, `// @ts-expect-error`,
  `// SAFETY:`) are allowed. Existing comments form a baseline that only
  shrinks [lint `no-comments`, `scripts/lint_baselines/comments.json`; lower it
  with `python3 scripts/lint_rules.py --tighten-comment-baseline`].
- Defects become the smallest reusable lint rule (`scripts/lint_rules.py`, or
  the ESLint `RESTRICTED_IMPORTS` table) or regression test that catches their
  class. The message names the fix [tests/test_lint_rules.py].
- Before committing, review in three steps: implement with tests; audit the
  test coverage (unit, integration, empty, error and edge states, regression
  risk); then review adversarially (hidden bugs, failure paths, performance,
  security, duplication). Commit only when every finding is resolved.
- Preserve traceability: keep failed attempts, raw logs (redacted copies in
  Git, originals in ignored `local/`, mode 0600) and SHA mappings. Rewrite
  history only on a new ref; never alter the original branch.
- Run the full gate only on an idle machine and stop previews when done
  [`scripts/gate.sh` refuses to run alongside another suite]. A truncated log
  ending in a bare exit 1 means the process was killed: investigate, do not
  rerun. Record the commit and use `LC_ALL=en_US.UTF-8 LANG=en_US.UTF-8` for
  gate and full-suite comparisons.

## 6. Acceptance

- Every scope item has a browser-level user scenario (in the UI, ask X in
  Chinese and see Y within Z seconds) and an explicit performance budget.
  Process closure (devline, contracts, gates) supports acceptance but does not
  replace it.
- Before asking the user to approve something, demonstrate the current
  product. A demo runs for real, in the view the user is watching. Seeded data
  is for layout only and is labelled. Say where any test ran.
- Visual acceptance uses rendered geometry at representative viewports. DOM or
  unit checks alone do not close it. Use the agent's own built-in browser.

## 7. Releases

- Freeze at one commit SHA. After the freeze, accept only blocking-defect
  fixes, release documents and devline records. Hard gates count only on a
  clean checkout of the frozen SHA in its own worktree.
- Hard gates (deterministic) must pass: full backend and frontend suites,
  `tsc`, ESLint, `scripts/lint_rules.py`, native build identity, API types,
  manual, repository evidence budget, devline verify, and the host full gate
  with golden, invariant and snapshot suites at zero drift. Soft indicators
  (completion rates, tokens, requests, latency, memory) are reported as
  measured and must not be worse than the previous release.
- Release notes contain only evidenced claims; an unmet pre-registered
  threshold is stated as unmet.
- Once the user approves the release: squash-merge, tag, push, create the
  GitHub Release from `docs/releases/vX.Y.Z-release-notes.md`, link it in
  `docs/history/versions.md`, run the closing ritual (README §4), and ask the
  user whether to clear the version's caches.
- Document lifecycle: one live handoff, one rolling `followups/BACKLOG.md`,
  long-lived `roadmap/` and `decisions.md`; everything else is write-once
  history. Check README before creating a new kind of document.

## 8. Evaluation

- Live evaluations use the free NVIDIA API. Paid APIs (DeepSeek included) run
  only when the user asks for them in that request; the round then records the
  user's words [`--paid-approval`, round registry]. Keep paid usage at zero
  otherwise, and stop if usage cannot be read [scripts/agent_eval/budget.py].
- Every round registers before its first task: what changed since the compared
  round, which result it can move, and the compared round. An identical repeat
  (same product tree and diff, tasks, mode, suite, model, replay source) needs
  a stated reason [scripts/agent_eval/round_registry.py,
  `local/agent-eval/ROUND_REGISTRY.jsonl`]. Do not run a round for what a unit
  test or a single task can check.
- Three tiers: every change replays recorded tapes
  (`scripts/agent_eval/replay_round.py`, zero calls); every wave of Agent
  changes runs the fixed panel `qr55-ask`, and each milestone `dev18-ask` and
  `dev18-auto` [scripts/agent_eval/retest_panels.py]; holdout, external and
  the full development set run only at release candidates.
- Only a complete panel round on one product tree, run with the frozen runner
  and grader and set beside the previous release's round on the same panel,
  shows that the Agent improved [round registry `--panel`,
  `retest_panels.py coverage`]. Any other live round states
  `--exploratory-reason`: it locates defects and never counts as progress.
  Offline replays and scripted providers show that the toolchain works, not
  that the model chooses better [lint `live-eval-registers-round`].
- Report the frozen grader's verdict on the answer separately from delivery
  and completion checks; no driver or check turns an answer into an ungraded
  one. Report tasks touched by exploratory rounds apart from the panel score
  (`retest_panels.py tuned`), and fix the general rule a task exposed, never
  the task [lint `no-evaluation-task-literals`].
- Agent status reports put the latest panel score next to the previous
  release's, and list work outside the approved task ledger separately.
- Respect the provider rate limit (free NVIDIA: at most 40 requests per
  minute); back off on rate-limit and connection errors and count them
  separately; resume interrupted rounds without repeating completed tasks.
- Holdout sets stay sealed until the user separately authorizes them
  [scripts/agent_eval/heldout_admission.py]. Acceptance binds to the approved
  candidate, inputs, grader and thresholds. Never change frozen evaluation
  files or thresholds [lint `frozen-evaluation-files`]. Keep failed and interrupted cases, with their status,
  apart from wrong answers. Fix and verify against focused offline cases first.

## 9. Performance

- New default-path code keeps elapsed time, peak RSS and run-directory bytes
  within 1.05 times the previous release (now v1.9.1) on the same workload. A
  regression blocks further feature work until the user accepts it.
- Judge with alternating A/B pairs on fixed inputs (registered SHA-256, fresh
  workers, no data generation) by the bootstrap 95% confidence interval of the
  candidate/baseline ratio: upper bound at or below 1.05 passes; lower bound
  above 1.05 is a regression; an interval straddling 1.05 is undecided and
  reported. Python allocation peak (tracemalloc) and bytes written are
  deterministic and judged directly. Keep failed measurements.
- Measure only on an idle host: no other suite or run, at least 6 GiB
  available memory, at most 2 GiB in the memory compressor and 4 GiB of swap
  [scripts/perf_host.py; `python3 scripts/perf_host.py` shows the state].
- Do not patch product functions, replace file writes, or change configuration
  or the worker environment to measure. Observation stays outside product
  functions; traced timings do not certify untraced limits.
- Do not serialize observation rows to JSON, convert large arrays to Python
  lists, or re-read or copy a whole source for validation. Use registered import
  digests, versioned array-byte fingerprints and compact summaries.
- Reuse validated frames and diagnostics within a check. Compare complete
  samples with native buffers or bounded batches, without per-row Python
  containers [lint `sample-buffer-retention`]. Report process peak RSS
  separately from host compression, swap and disk allocation.

## 10. Storage and evidence

These rules are enforced by `scripts/storage_guard.py`, which runs before and
after the full gate and before every evaluation round and measurement. A
failure blocks the gate and any run until it is fixed.

- Before any round, measurement or benchmark, run
  `python3 scripts/storage_guard.py --estimate-gb <N>`. In an older checkout,
  run main's copy:
  `python3 "$(git rev-parse --path-format=absolute --git-common-dir)/../scripts/storage_guard.py" --checkout "$PWD" --estimate-gb <N> --run COMMAND [ARG ...]`.
  On FAIL, do not start. A direct command without the guard has no protection.
- `local/` of a checkout stays within 10 GB physical. Only the user raises it,
  by writing `local/STORAGE_BUDGET.json`. Free space minus the estimate stays
  above 5 GB; the floor is never lowered silently.
- Keep one fixed input per family under `local/perf-inputs/` with its
  registered SHA-256. Never copy an input per run or task: reference it or
  clone it with `cp -c`. Byte-identical files share blocks
  (`storage_guard.py --fix-clones`).
- Only one active benchmark run directory may exist. Before removing it,
  journal the commit, case, elapsed time, ru_maxrss, directory bytes, every
  file's path, size and SHA-256 and the principal results, then verify the
  journal. This is the only removal authorized without asking, and it covers
  benchmark run directories only. Keep one representative archive per family
  and release, without registered inputs (record their SHA-256). Test evidence
  in `local/test-evidence/` keeps the last three runs per category and failed
  runs forever [tests/evidence_retention.py].
- After a round is graded, compact it:
  `scripts/agent_eval/compact_rounds.py local/agent-eval <rounds still running>`.
  Copying a compressed file without `cp -c` stores it uncompressed again. Keep
  one root per round; stop finished previews, viewers and observers and keep
  their logs inside the round root.
- After a replay worker exits, share verified inputs across closed projects,
  including small digest-named uploads, before compacting the task. Keep
  independent writes, identity checks, failure evidence and a recovery index
  [lint `replay-input-retention`, storage guard `replay-inputs`]. Audit
  aggregate physical allocation with `scripts/storage_guard.py --inventory`.
  Retiring expanded outputs requires approval and verified restoration.
- Measure physical bytes (each APFS clone counted once), not `du`, and report a
  round's growth with its results. When disk drops suddenly, check
  `sysctl vm.swapusage` and the VM volume before blaming files.
- Never delete evidence, data or worktrees to make room, failed runs included.
  When over budget: compact, clone, repack superseded archives into
  `local/archive-store/` (content-addressed, every member verified), and only
  then ask the user.
- Large raw evidence stays in ignored `local/`; Git keeps concise summaries,
  manifests and SHA-256 [scripts/repo_evidence_budget.py]. Evaluation scripts
  and small evidence go in `evaluations/<version>/`; written reports go in
  `docs/superpowers/evaluations/`.

## 11. Related repositories

The website (`local/sites/arboris-website`, repository
`damndone/arboris-website`) has its own `AGENTS.md`. Its changes go through a
PR, tests and a Cloudflare preview, and merge only with the user's approval.
