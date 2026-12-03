# Arboris — project rules for coding agents

This file is the single source of project rules for every agent working in this
repository (Codex, Claude and their subagents). It applies to Arboris only; do
not copy these rules into user-level or system-level instruction files.

- Rules are short and stated once. Where a script enforces a rule, it is named in
  brackets. Background and history live in the linked documents, not here.
- Changing this file is a user decision. `scripts/lint_rules.py` pins its
  SHA-256, so an edit fails lint until the user approves it and the pin is
  updated in the same change.
- A new lesson from a defect becomes a lint rule or a regression test whose
  message says the fix. It does not become a new paragraph here.
- An older worktree reads its own branch's copy of this file. Before starting
  work in one, merge `main` into it, or run main's tools against it (see
  Storage).
- Talk to the user in Chinese. Code, comments, commit messages and this file are
  in English.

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

- Each release version has its own worktree, `.worktrees/workbench-vX.Y.Z`,
  created from `origin/main` before any document or code for that version is
  written. Never put one version's work into another version's folder.
- A small fix (a post-release hotfix, a few-line bug) is folded into the
  current version. Do not cut a separate patch version for it.
- Each version has exactly one formal development line, opened with
  `scripts/devline_control.py start` once the objective, the exact baseline SHA,
  the boundaries, the tests and the known gates are approved. Phases, slices,
  remediations and reviews are events on that line, not new lines.
- Before implementing, read `.agent/devlines/<line_id>/CONTEXT_PACK.md`,
  `.agent/development/global_rules.md`, the relevant prior retrospectives, and
  the accepted ADRs in `docs/superpowers/specs/`. ADR-PD-001, the parallel
  development protocol, is binding. A deviation from an ADR is written down
  with the user's approval, never made silently.
- Never hand-edit `.agent/devlines`. Append material FAILURE, ERROR, GAP,
  WASTE, REVIEW, GATE and STATE_CHANGE events to the line's `events.jsonl`
  through the CLI, and record what a later version needs to know, not every
  test run. Correct a frozen scope only with
  `scripts/devline_control.py rescope-context --line <line_id> --affected-path <path>`
  (an allowlist change also needs explicit `--allow-path` values). Before closing, verify the event stream and
  regenerate `RETROSPECTIVE.md` with the same CLI. Legacy
  `scripts/devline_memory.py` records are migration evidence only. Devline
  verification is a process gate; it never replaces product, numerical,
  browser, performance or release evidence.
- Parallel lanes each get their own worktree, started from the same locked
  base. Two writers never change the same file at the same time. Feature
  branches never merge straight into `main`.
- Work handed to Codex goes through a JSON task ledger in
  `docs/superpowers/handoffs/`, giving each task's allowed paths and "done when"
  checks. The receiver changes only `progress` and names the task id in each
  commit subject. Other people's commits in that branch are marked
  `(outside-handoff)`. The handoff ends with the output of
  `scripts/handoff_check.py check <ledger>` [enforced by handoff_check.py].
- Shared dependencies: link a new worktree with
  `bash scripts/link-shared-deps.sh <worktree>`, then run
  `scripts/check_dev_env.py`. Never run `npm install` or `pip install -e` inside
  a worktree; a new package is installed once, in the main checkout [gate
  preflight, check_dev_env.py].
- Worktree retention: `workbench-v1.8.8-final` is permanent and locked. Keep the
  five most recent versions as live worktrees; before retiring any other
  worktree, tag its HEAD `archive/worktree/<name>` and push the tag. Ask the user
  before removing a worktree or clearing its caches.
- A merged branch is deleted locally and remotely only after its tip is tagged
  `archive/branch-tip/<name>` and that tag is on the remote. A local-only branch
  is tagged `archive/local-only/<name>`. Branches whose history holds secret
  values use `refs/private/<name>` instead and are never pushed [pre-push
  hook, `scripts/install_git_hooks.py`].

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
  bit-identical is not connected to the default path. The two approved
  exceptions apply only to new analyses and always carry a version label:
  - a versioned inference policy (an approved change of default method, such
    as HC1 to HC3), and
  - numerical engine v2 (Rust) as the default for new analyses, with engine v1
    (the v1.9.1 Python path) kept unchanged.

  In both cases, saved results and reruns on the old version stay
  bit-identical. The new version gets its own golden suite, its correctness
  rests on external evidence (NIST, high-precision references, Stata and R,
  simulation), the UI and reports name the version, and the user can switch
  back.
- Statistical conventions are settled against at least two independent
  reference implementations (for example Stata and R), across the full
  settings grid, not just until a threshold passes. When two approaches are
  possible, take the more rigorous one even if it is more work.
- Reports state what is released, what is in development and what is only
  registered, separately. They never claim an unmet threshold.
- Product UI strings are in English. The light / auto / dark theme switch must
  not regress. Every control must work (no decorative controls), and layouts
  must work from a phone to a large desktop.

## 4. Engineering and review

- Defects become the smallest reusable lint rule (`scripts/lint_rules.py`, or
  the ESLint `RESTRICTED_IMPORTS` table) or regression test that catches their
  class. The message names the fix, for example which public interface to
  import instead [tests/test_lint_rules.py].
- Code explains itself through names and tests; keep docstrings and avoid
  explanatory comments.
- Before committing, review in three steps. Implement with tests. Audit the
  test coverage (unit, integration, empty, error and edge states, regression
  risk). Then do an adversarial review (hidden bugs, failure paths,
  performance, security, duplication). Commit only when every finding is
  resolved.
- Preserve traceability: keep failed attempts, raw logs (redacted copies in
  Git, originals in ignored `local/`, mode 0600) and SHA mappings. Rewrite
  history only on a new ref; never alter the original branch.
- Run the full gate only on an idle machine: no other gate, test suite or dev
  server (`scripts/gate.sh` refuses to run alongside one). Stop previews when
  done. A truncated log that ends in a bare exit 1 means the process was
  killed. Investigate it; do not simply rerun.
- For gate and full-suite comparisons, record the commit and run with
  `LC_ALL=en_US.UTF-8 LANG=en_US.UTF-8`.

## 5. Acceptance

- Every scope item has a browser-level user scenario (for example: in the UI,
  ask X in Chinese and see Y within Z seconds) and an explicit performance
  budget. Process closure (devline, contracts, gates) supports acceptance but
  does not replace it.
- Before asking the user to approve something, demonstrate the current
  product. A demo runs for real, in the view the user is watching. Seeded data
  is for layout only and must be labelled as such. Say where any test ran.
- Visual acceptance uses rendered geometry at representative viewports. DOM or
  unit checks alone do not close it.
- Use the agent's own built-in browser when a browser is needed.

## 6. Releases

- Freeze at one commit SHA. After the freeze, the release branch accepts only
  blocking-defect fixes, release documents and devline records. Hard gates
  count only on a clean checkout of the frozen SHA, in its own worktree.
- Hard gates (deterministic) must pass: full backend and frontend suites,
  `tsc`, ESLint, `scripts/lint_rules.py`, native build identity, API types,
  manual, repository evidence budget, devline verify, and the host full gate
  with golden, invariant and snapshot suites at zero drift. Soft indicators
  (completion rates, tokens, requests, latency, memory) are reported as
  measured and must not be worse than the previous release.
- Release notes contain only evidenced claims. An unmet pre-registered
  threshold is stated as unmet.
- Once the user approves the release: squash-merge, tag, push, create the
  GitHub Release from `docs/releases/vX.Y.Z-release-notes.md`, add its link to
  `docs/history/versions.md`, and run the closing ritual in
  `docs/superpowers/README.md` (archive specs, plans and handoffs, roll the
  BACKLOG, delete merged branches as in section 2). Then ask the user whether to
  clear the version's caches.
- Document lifecycle: one live handoff, one rolling `followups/BACKLOG.md`,
  long-lived `roadmap/`. Everything else is write-once history. Before creating
  a new document, check whether it belongs in an existing category
  (`docs/superpowers/README.md`).

## 7. Evaluation

- Live evaluations use the free NVIDIA API by default. Paid APIs (DeepSeek
  included) are used only when the user explicitly asks for them in that
  request. Keep paid usage at zero otherwise, and stop if usage cannot be read
  [scripts/agent_eval/budget.py].
- Evaluation has three tiers:
  1. every change: replay recorded tapes (`scripts/agent_eval/replay_round.py`,
     zero calls);
  2. affected tasks only: live runs of the tasks the change can move;
  3. full sets (QRData 55, development, holdout, external): only at milestones
     or release candidates.

  Replays measure how new code judges old calls. Behaviour under new prompts
  needs live runs of the affected tasks.
- Respect the provider rate limit (free NVIDIA: at most 40 requests per
  minute). Back off on rate-limit and connection errors and account for them
  separately. Resume interrupted rounds without repeating completed tasks.
- Holdout sets stay sealed until the user separately authorizes them
  [scripts/agent_eval/heldout_admission.py]. Acceptance binds to the approved
  candidate, inputs, grader and thresholds. Never change frozen evaluation
  files or thresholds. Keep failed and interrupted cases, with their status,
  apart from wrong answers.
- Fix and verify against focused offline cases first.

## 8. Performance

- New default-path code keeps elapsed time, peak RSS and run-directory bytes
  within 1.05 times v1.9.0 on the same workload. A regression blocks further
  feature work until the user accepts it.
- Judge with alternating A/B pairs on fixed inputs (registered SHA-256, fresh
  workers, no data generation). Take the bootstrap 95% confidence interval of
  the candidate/baseline ratio:
  - upper bound at or below 1.05: pass;
  - lower bound above 1.05: regression, which blocks;
  - interval straddling 1.05: undecided, reported in the release notes.

  Python allocation peak (tracemalloc) and bytes written are deterministic
  and are judged directly.
- Measure only on an idle host. Check free memory, the memory compressor and
  swap first, and wait if they are not idle. Keep failed measurements. Do not
  patch product functions, replace file writes, or change configuration or the
  worker environment in order to measure. Observation stays outside product
  functions, and traced timings do not certify untraced time limits.
- Do not serialize observation rows to JSON, convert large arrays to Python
  lists, or re-read or copy a whole source for validation. Use registered import
  digests, versioned array-byte fingerprints and compact summaries.

## 9. Storage and evidence

These rules are enforced by `scripts/storage_guard.py`, which runs before and
after the full gate. A failure blocks the gate and any run until it is fixed.

- Before any evaluation round, measurement or benchmark, run
  `python3 scripts/storage_guard.py --estimate-gb <N>`. In an older checkout,
  run main's copy:
  `python3 /Users/jiayuanren/项目规划/scripts/storage_guard.py --checkout "$PWD" --estimate-gb <N> --run COMMAND [ARG ...]`.
  On FAIL, do not start. A direct command without the guard has no protection.
- State why each new round is needed: what changed since the last one, and
  which result it can move. Do not rerun a round, or replay a recording, to
  check what a unit test or a single task can check. Repeated replays of one
  recording keep only scores and differences.
- `local/` of a checkout stays within 10 GB physical. Only the user raises it,
  by writing `local/STORAGE_BUDGET.json`. Free space minus the estimate stays
  above 5 GB; the floor is never lowered silently.
- Keep one fixed input per family under `local/perf-inputs/`, with its
  registered SHA-256. Never copy an input per run or per task: reference it or
  clone it with `cp -c`. Byte-identical files share blocks
  (`storage_guard.py --fix-clones`).
- Only one active benchmark run directory may exist. Before removing it,
  journal the commit, case, elapsed time, ru_maxrss, directory bytes, every
  file's path, size and SHA-256, and the principal results, then verify the
  journal. This is the only removal authorized without asking, and it covers
  benchmark run directories only. Keep one representative archive per family
  and release. It never contains a registered input; record the input's
  SHA-256 instead. Test evidence in `local/test-evidence/` keeps the last three
  runs per category, and failed runs forever [tests/evidence_retention.py].
- After a round is graded, compact it:
  `scripts/agent_eval/compact_rounds.py local/agent-eval <rounds still running>`.
  It verifies before replacing. Copying a compressed file without `cp -c`
  stores it uncompressed again.
- Keep one root per round. Stop finished previews, viewers and observers, and
  keep their logs inside the round root.
- Measure physical bytes (each APFS clone counted once), not `du`, and report a
  round's growth with its results. When disk drops suddenly, check
  `sysctl vm.swapusage` and the VM volume before blaming files.
- Never delete evidence, data or worktrees to make room, failed runs included.
  When over budget, in this order: compact, clone, repack superseded archives
  into `local/archive-store/` (content-addressed, every member verified), and
  only then ask the user.
- Large raw evidence stays in ignored `local/`. Git keeps concise summaries,
  manifests and SHA-256 [scripts/repo_evidence_budget.py]. Evaluation scripts
  and small evidence go in `evaluations/<version>/`; written reports go in
  `docs/superpowers/evaluations/`.

## 10. Related repositories

The website (`local/sites/arboris-website`, repository
`damndone/arboris-website`) has its own `AGENTS.md`. Its changes go through a
PR, tests and a Cloudflare preview, and merge only with the user's approval.
