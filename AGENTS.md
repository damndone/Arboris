# Formal development-line control

Open exactly one formal development line per release version (for example
`v1-8-9`), using only `scripts/devline_control.py start`. Do not open separate
lines for phases, slices, remediations, or reviews inside a version; those are
events on the version's line. The objective file, exact baseline SHA,
boundaries, tests, and known gates must be supplied before implementation
begins. Read the resulting `.agent/devlines/<line_id>/CONTEXT_PACK.md` (the
formal on-disk `context-pack.md`), `.agent/development/global_rules.md`, and
relevant prior retrospectives before implementation; the Context Pack
identifies the exact historical evidence to read.

Do not hand-create or edit `.agent/devlines` files. Use the formal CLI for
append, verification, retrospective generation, and explicit Context Pack
refresh. Correct a frozen affected-path scope only through explicit
`scripts/devline_control.py rescope-context --line <line_id> --affected-path <repo-relative-path>`;
an allowlist expansion/replacement additionally requires explicit repeatable `--allow-path` values.
Never edit a Context Pack or manifest in place. Existing `scripts/devline_memory.py` and legacy `.agent/devlines/*`
records are migration evidence only: do not extend, rewrite, or treat them as
formal FMS evidence.

Use the CLI to append material FAILURE, ERROR, GAP, WASTE, REVIEW, GATE, or
STATE_CHANGE events to the version line's `events.jsonl`. Record decisions and
outcomes that a later version would need, not every intermediate test run.
Before closing the version, verify the event stream and regenerate
`RETROSPECTIVE.md` through the same control.

Formal FMS verification is a process-control gate only; it does not replace
model, containment, browser, performance, or release acceptance evidence.

# Default-path performance and storage (2026-10-20)

- New default-path code must keep elapsed time, peak RSS, and run-directory
  bytes within 1.05 times v1.9.0 on the same workload. A regression blocks
  further feature work until accepted.
- Do not serialize observation rows into JSON, convert large arrays to Python
  lists for processing, or re-read/copy a whole source merely for validation.
  Use registered import digests, versioned array-byte fingerprints and compact
  summaries; explicit observation inspection may use ranges or binary arrays.
- Performance acceptance uses an otherwise test-idle host, fixed shared input
  files with SHA256, fresh workers without data generation, baseline-only noise
  calibration (at least five), then at least five alternating A/B pairs with raw
  measurements and median comparisons; sampling noise must be below 5%.
  Retain failed measurements. Numerical coefficients, standard errors and test
  statistics must remain bit-identical; do not widen reference tolerances.
- Check free disk space before every measurement; below 5 GB, report and do
  not start (user changed the floor from 10 GB on 2026-10-27). Keep one fixed CSV per family under `local/perf-inputs/`, with
  its registered SHA256; the reproducer must not make per-run input copies.
  Product snapshots/uploads remain normal product outputs. Do not patch product
  functions, replace file writes, change configuration or alter the worker
  environment for measurement. Timing/memory observation stays outside product
  functions; traced timings do not certify uninstrumented time limits.
- Only one active benchmark run directory may exist. Before removing it,
  durably journal commit, case, elapsed time, ru_maxrss, optional same-run
  tracemalloc peak, directory bytes, every file's path/size/SHA256 and principal
  numerical results; verify the journal and file count. Keep one verified
  tar.gz representative per family/release, logs and scripts. This cleanup
  authorization applies to benchmark products only, never other data/worktrees.

# Disk discipline for evaluations and measurements (2026-10-31)

- Before blaming files for lost disk, read `sysctl vm.swapusage` and the APFS VM volume: on 2026-10-25 swap, not evaluation data, took 9 GB. Close heavy applications before long runs.
- Evaluation rounds keep every record, but not uncompressed: after a round is graded and reviewed, run `scripts/agent_eval/compact_rounds.py local/agent-eval <rounds still running>`. It verifies by SHA-256 and journals before replacing; provider tapes were 4.7 GB of 15 GB and compress to about 10%. Since 2026-11-03 it also applies APFS transparent compression to JSON/JSONL records of at least 1 MiB (same path and bytes, readers unchanged); on that date it freed 10.2 GB from 12 GB of finished-round records. Copying such a file without `cp -c` stores it uncompressed again.
- Do not copy an unchanged input per task. Clone (`cp -c`) or reference one registered file.
- Start only rounds whose size you have estimated: free space must cover them above the 5 GB floor. A floor is checked per task and pauses or stops; it is never lowered silently.
- Never delete evidence, data or worktrees to make room, including failed runs. Compress losslessly, archive with checksums, or ask.
- Keep one root per round. Finished previews, viewers and observers are stopped; their logs go inside the round root, not loose in `local/`.
- Bytes per run are a measured budget: new default-path code stays within 1.05 times v1.9.0, and a round's growth per task is reported with its results.

# Storage guard: hard limits on `local/` (2026-12-03, user decision)

v1.9.1's `local/` reached 27 GB physical (78 GB by `du`): 289 benchmark
representatives packed the same 1M-row input again and again (15.6 GB holding
2.46 GB of distinct content), and 142 evaluation rounds ran in 30 days, 28 of
them replays of one recording. The rules above existed and were not followed.
These are now enforced by `scripts/storage_guard.py` (a full-gate stage); a
failure blocks the gate and every other task until it is fixed.

- Run `python3 scripts/storage_guard.py --estimate-gb <N>` before starting any
  evaluation round, measurement or benchmark, with N the estimated size of
  what is about to run. If it fails, do not start; fix what it names.
- Start work in an older checkout through the current main copy:
  `python3 /Users/jiayuanren/项目规划/scripts/storage_guard.py --checkout "$PWD" --estimate-gb <N> --run COMMAND [ARG ...]`.
  The launcher checks the target Git worktree before starting the command and
  checks it again after exit. Use it for old full gates too, and for tools that
  do not have their own preflight. Current full gates check before and after
  the suites. An old direct command has no storage protection.
- `local/` of a checkout stays within 10 GB physical. Only the user may raise
  it, by writing `local/STORAGE_BUDGET.json` (`budget_gb`, `approved_by`,
  `date`). Never write that file yourself.
- One representative archive per family and release. A new representative
  replaces the previous one only after the previous one's journal is recorded.
- Archives and run copies never contain a registered input (anything in
  `local/perf-inputs`). Record its SHA-256 and reference it instead.
- Byte-identical files share blocks: clone with `cp -c`, or run
  `storage_guard.py --fix-clones`. Never `cp` an input without `-c`.
- Before a new round, state why it is needed: what changed since the last round
  and which result it can move. Do not rerun a round, or replay a recording,
  to check a change that a unit test or a single task can check. Replays of the
  same recording keep only their scores and differences, not new project copies.
- Measure size with physical bytes (clones once), not `du`, which counts each
  APFS clone in full. Report a round's growth with its results.
- When `local/` is over budget, the order is: compact finished rounds, clone
  duplicates, repack superseded archives into `local/archive-store/`
  (content-addressed, every member verified), and only then ask the user about
  removing anything. Never delete evidence on your own.

# Development and evaluation conventions

- Convert concrete defects into the smallest reusable lint or regression check
  that can catch the class of failure. For cross-layer imports, name the
  public interface to use in the diagnostic. Keep changes to this file for
  user-approved policy changes. Avoid per-case model or tool selection patches.
- Features exposed to the research Agent must also be usable through the
  manual local GUI without an LLM. Both paths use the same validated operations
  and record their lineage. Keep plan, approval, progress, stop, edit, retry
  and recovery visible where they apply.
- Fix and verify against focused offline cases first. Call a live provider
  only within the approved scope. For NVIDIA-free-only work, keep paid usage
  at zero and stop if usage is unknown. Keep holdouts sealed until separately
  authorized. Bind acceptance to the approved candidate, inputs, scorer and
  thresholds, and retain failed or interrupted cases with their status.
- Keep full test and evaluation detail in local evidence and commit concise
  summaries with indexes. For gate and full-suite comparisons, record the
  commit and use `LC_ALL=en_US.UTF-8 LANG=en_US.UTF-8`.
- In Codex, use its built-in browser when a browser is needed. Preserve
  unrelated changes. Push, merge, tag or release, dependency installation, and
  irreversible cleanup require authorization for that action.
