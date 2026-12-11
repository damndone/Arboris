# Agent mechanism audit, 2026-12-11 (B4)

The release and the latest panel get exactly the same 22 of the 27 questions outside the measurement checkout's exploratory registry right. The four extra correct answers all come from the other 28. This partition is retrospective. Repeated full panels also informed development, so even the 27 are not a sealed holdout.

| Final task records only, Ask | v1.9.1 de0dfba3 | 728c0bfe |
|---|---:|---:|
| Frozen answers correct | 39/55 | 43/55 |
| Explored | 17/28 | 21/28 |
| Answered calls / HTTP 429 | 292 / 0 | 313 / 138 |
| Input / output tokens | 11,276,696 / 138,507 | 12,539,443 / 152,892 |
| Median task / answered call, seconds | 43.5 / 9.57 | 223.2 / 26.72 |
| Tool failures / replies | 26/226 | 33/249 |
| Additional unsaved plan errors inside successful replies | 2 | 3 |
| Confirmations requested | 70 | 75 |

The two dates have different service conditions. The observed provider latency and rate limits contribute to elapsed time. This comparison cannot isolate transport, generation, queuing and local processing, or estimate same-build variance. Archived interrupted attempts are excluded from both columns. The grader diff from 7db14825 separates failed, throttled and answered calls and leaves answer matching intact. The additional 179 commits include the handoff itself. The earlier ledger's path violations remain historical findings.

## Reproducible accounting

Read the 14 panel-qr55-* folders in v192-agent-measure/local/agent-eval and the release candidate-de0dfba3-qr55-20261120 in workbench-v1.9.1/local/agent-eval. Each has 55 final grades in qr55/qrdata40/ask. Join by task directory, use retest_panels.py tuned in the measurement checkout, grade the withdrawn assistant content using qrdata_correct with the recorded answer and question type, and compare to grades-v2.json. Count subsequent assistant messages through the next draft without tool calls. These counts describe observed follow-up, not a causal estimate of saved requests. The same question may have several revisions. A draft missing the required answer line can fail even if its analysis is sound.

| Revision key in 770 candidate records | Withdrawals | Already right, stayed right | Wrong to right | Wrong to wrong | Following assistant messages |
|---|---:|---:|---:|---:|---:|
| numeric_check | 119 | 84 | 1 | 34 | 297 |
| option_check | 41 | 27 | 0 | 14 | 41 |
| period_check | 6 | 0 | 1 | 5 | 11 |
| proportion_check | 2 | 0 | 0 | 2 | 4 |
| causal_choice_check | 9 | 1 | 8 | 0 | 14 |
| convention_field_check | 4 | 2 | 1 | 1 | 4 |
| convention_check | 1 | 0 | 0 | 1 | 6 |

No right-to-wrong frozen grade was observed in these withdrawn drafts. A false alarm on a calculation can still leave an already incorrect overall answer incorrect. The prior numeric and option changes are consistent with these data. Retain the causal check pending independent validation. For B1 propose annotations for proportions and disclose the one period recovery before changing period behavior. Both changes require approval.

## Other mechanisms

Counts below use tool message content, custom messages and the actual successful provider requests. Only withdrawals expose an alternative draft for paired grading. Other effects and marginal costs are unidentified unless a separate call was observed. Counts overlap.

| Mechanism | Observations across the 14 candidate panels | Disposition |
|---|---|---|
| argument_repair and envelope examples | 33 tool messages with example_arguments_patch in 30 task runs. 33 broken JSON diagnostics in 18 runs. | Keep validated suggestions. Give the exact correction for a surplus terminal delimiter. |
| validation_followups | 10 replies naming a step belonging to an earlier proposal in 7 runs. | Keep lineage guidance. |
| delivery_gap | 381 answered request bodies in 39 runs carried the partial delivery note, including repeated history. | Check history cost before expanding. |
| fit_attention | 60 receipt messages in 57 runs, 55 answered request bodies in 52 runs contained the fit-check line. | Keep existing checks on the receipt. No dedicated call. |
| REPLAY_LIMIT and idle stop | 79 already_answered_this_turn messages in 45 runs. All 3 idle wrap-ups reported 8 steps. No distinctly early termination established. | Keep loop limits. A stop at 8 does not identify its trigger. |
| branch_spec, result_payloads, workflow_contract_parts/vocabulary | Shared specification reconstruction, payload traversal and field mapping have no independent activation counter. No explicit “used as that.” alias note in tool replies. | No isolated grade or request cost can be inferred. Retain shared validation and parsing. |
| update_plan and preparation | 59 unsaved errors in 49 runs. Four unknown-operation messages, one naming calculate. 159 prepare requests in 82 runs. Of 125 replies marked prepared, 120 lacked plan_step_id. | Direct Ask submissions and batched dependent steps deserve priority. Preserve explicit preflight and Auto approval. |

The most frequent problem is a preflight that cannot name an executable plan step. Missing a plan step can be intentional. Do not count all 120 as recoverable calls. Of 295 run requests with text changes, many are already decoded correctly. Retain strict validation. The active tool declaration and the actual proposal response are the two surfaces to test, since edits to unused compact guide text never reached this provider.
