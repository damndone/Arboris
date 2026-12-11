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

## Cross-checkout audit and timing breakdown

The measurement registry alone misses an exploratory run of qrdata.364 in workbench-v1.9.2/local/agent-eval/exploratory-qr55-checks-20261204. Excluding it leaves 22/26 on both trees. Also exclude qrdata.368, previously exercised in standalone v192-a02-qr368-* live attempts, even though those attempts did not deliver a scored answer. This conservative sensitivity check leaves the same 21 correct answers and four errors on both trees. Neither set measures generalization independently.

| Remaining 25, final records | v1.9.1 | 728c0bfe |
|---|---:|---:|
| Correct | 21 | 21 |
| Answered / 429 | 114 / 0 | 112 / 54 |
| Input / output tokens | 4,097,304 / 42,479 | 4,224,950 / 42,469 |
| Failed tools / replies | 8/83 | 5/87 |
| Median task seconds | 35.4 | 190.2 |

On all 55, raw invalid_tool_arguments fell from 15 to 4 and OperationValidationError rose from 8 to 26. Three other tool failures occurred in each run. The handoff's format category uses a different grouping. Count unsuccessful plan saves separately because the tool envelope still returns success.

Sum wall_s over final grades, elapsed_s over provider tape rows by status, and for each 429 subtract its end from the following request start within the same task. All 138 next requests had identical request_sha256. These are accumulated task seconds with overlapping workers, not duration of the panel.

| Seconds | v1.9.1 | 728c0bfe |
|---|---:|---:|
| Answered calls | 3,524.46 | 10,090.93 |
| Calls returning 429 | 0 | 2,179.41 |
| Interval after 429 until retry | 0 | 3,364.03 |
| Remaining time including local work and other waits | 51.04 | 127.52 |
| Total | 3,575.50 | 15,761.90 |

The 45 throttled tasks had median wall time 55.0 vs 252.1 seconds. The same ten tasks without throttling still went from 33.35 to 68.05 seconds with 37 vs 35 answered calls. Rate limits alone cannot explain the difference. These data do not separate model generation from provider queueing or certify Workbench runtime. Frozen external, tasks, dgps, heldout, judge and runner files under scripts/agent_eval were unchanged between 7db14825 and ba0a6e76. No finding in the examined scoring and request paths establishes intent.

## Offline verification of B5 at 0ccf8ae4

Replayed the three affected Ask tapes from 728c0bfe before and after the change. All 51 tool effects aligned on both passes, including the same seven refusals. Fixed tapes cannot choose a correction. The updated replies supplied three validated object patches and one direction to use the arithmetic tool directly. No rejected call was executed automatically. Tests exercise resubmission, ambiguous input, a two-step proposal under one confirmation and a bounded loop on unsuccessful plan saves. A live comparison is outstanding.

Retain the failed first sandbox attempt separately. The baseline used a checkout-local recovery directory. After the storage guard stopped the last candidate task, identical content was cloned and only that task resumed. See local/agent-eval/replay-b5-{baseline,after,after-resume} and local/handoff/2026-12-11-v192-agent-accuracy/{B4,B5}. The narrower B4 tests overlap the B5 suite. The latter passed 4,476 tests with three skips and one documented deselection. No new live requests.
