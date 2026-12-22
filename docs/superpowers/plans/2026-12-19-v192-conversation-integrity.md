# v1.9.2 — conversation design and analysis integrity (handoff 2026-12-19)

Task ledger: `docs/superpowers/handoffs/2026-12-19-v192-conversation-integrity-tasks.json`.
Worktree `.worktrees/workbench-v1.9.2`, branch `workbench-v1.9.2`, devline `v1-9-2`.
Base: `14aabd80a` (nothing pushed).

## What the user asked

The Agent panel should keep one conversation that follows the person across
pages and selections: splitting conversations per node leaves the Agent knowing
less in each. The user's original reason for isolating chains still has to be
met: the Agent must not mix one chain's numbers with another's, and must not pick
the chain whose result is most significant.

## Findings (verified in code, 2026-12-19)

- The panel keys a conversation by project + run + node fingerprint (+ page
  focus kind) in `frontend/src/workbench/agent/AgentSurfaceContext.tsx`
  (`baseStorageKey`, `storageKey`). A selected node uses a chain session (node
  context, chain tools, no project overview). Nothing selected uses the project
  (main) session (project overview refreshed each turn by `_refresh_main_context`).
- A scope switch drops only the page's stream. The turn keeps running on the
  server (`turn_runtime.run_owned`), and returning to it replays its events.
- The main session lacks 15 chain tools: export_analysis_script,
  export_dataset, inspect_analysis_loop_context, inspect_artifact_preview,
  inspect_completed_operations, inspect_design_advisories, inspect_diagnostics,
  inspect_notebook_workflow_results, inspect_operation_artifact,
  inspect_repeated_measures_recipe, inspect_result_summary,
  inspect_statistical_evidence, inspect_time_series_summary,
  save_report_version, submit_analysis_loop_intent.
- Both evaluation runners create chain sessions (`scripts/agent_eval/runner.py`,
  `public_qr_turns.py`). Every panel score so far measures the chain path.
- `inferential_tests_run_this_session` (`orchestration_permissions.py`) counts
  per conversation. Isolating conversations therefore hides forking: twenty
  chains on one dataset in twenty conversations each read as "one test".
- Focus in a session is written once, at creation, as `workbench_agent_focus`.
  Turns cannot update it today.

## Design

1. Count and disclose integrity by data, not by conversation: a project-wide
   test count per source digest, report disclosure of sibling chains, and a
   primary chain fixed before results are read (U01–U03).
2. Use one full toolset with an explicit active chain. Writes go only to the
   active chain. Reads elsewhere are tagged with their run, and numbers are
   checked against the run they are attributed to (U04–U05).
3. Key one conversation per project in the panel. Focus and the bounded
   overview are appended each turn in chronological order, so the provider's
   prefix cache stays valid (U06).
4. Measure before switching the default. Changing `runner.py` is a frozen-file
   change and needs the user's approval (U07).

## Open question for the user

Commit `788d05a71` added a table-row number check (`numeric_grounding_terms.py`)
at the user's explicit request of 2026-12-19. The 2026-12-17 direction in the
audit ledger says not to add answer-correcting checks. Ask the user which one
stands before extending it in U05.
