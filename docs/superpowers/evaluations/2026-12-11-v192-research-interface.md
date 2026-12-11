# Research interfaces, scoped evaluation and recovery, 2026-12-11

Development branch `v192-agent-reads`, start `b3699a15`, product candidate `34dc6fd01e303616170bfbf58e15956b10a73a54`. No change to main, the integration checkout, model thresholds, dependencies, inference policies, frozen evaluator or the release. Backend tree `a1ae9f239ddfd6b7607e21d7ae417b5c9579b8d2`. Frontend tree `ba61f31ad7a115075ea64566c7d7c40d3f203c1a`. The [task ledger](../handoffs/2026-12-11-v192-research-interface-tasks.json) tracks this extension. Earlier B1–B7 actions and release obligations remain separate.

## What changed

- One declaration maps each research design to the existing workflow operations. Workbench still owns computations, source fingerprints, model and artifact creation, confirmation, permission checks, saved results and recovery. No statistical engine, package or new numerical tolerance was introduced. Python orchestrates the existing implementations, evaluates the same scalar contrast check used for delivery and formats an existing covariance result.
- In Analyze → Research a user can preview a two-group two-period comparison, a group mean test, a first-stage diagnostic, or a binary response comparison. The last three use ordinary step artifacts. The first has a separate checked result summary. The Agent can express source and intent in one tool call after inspecting a dataset. The existing two-period playbook and fit-reference route use the same compiler. The compact call is optional. No benchmark-specific dispatch or inference of treatment assignment from labels.
- For a two-by-two design the user supplies the outcome, group, period, treated level and post level. Only the unique opposite levels can be inferred, with the same complete-case mask and all four cells present. Fewer than 30 complete observations under the default modeling minimum yields an explicit descriptive-only preview. For a fit, verify registered cells and lineage, exact specification, sample counts, interaction coefficient and kernel before presenting results. Conventional unadjusted OLS uncertainty depends on independence and homoskedasticity. Two periods cannot verify parallel trends. Aggregate cells, repeated units and clustered shocks require different inferential choices.
- [Local MCP server and client](../../manual/user/07-mcp.md) expose declaration discovery, scoped preview and status. A server is bound to one selected dataset. A request ID can be reviewed in Analyze. Results and confirmation credentials stay local to Workbench. The shipped client launches the bundled stdio server. This does not add arbitrary remote server trust or external result delivery.
- Negated causal choices, explicitly named multi-outcome ATT/ATE/ATC targets, and unrelated historical group summaries have focused regression tests. Decimal-only pooled-share suspicion needs a matching named numerator in the current exchange. Explicit calculations remain checked. No blanket withdrawal check disabled. Natural-language coverage remains limited to explicit patterns.
- Removed duplicate initial compilation while preserving the separate confirmation check and source/type drift checks. Reused artifact index reads within one manual response. Removed redundant child definitions where the same JSON Schema constraint is already imposed by the parent. A verified contrast, when available and within the receipt budget, takes priority over verbose step artifacts in the model message. Model attention checks are still collected from every step.

## Direct checks and scope

The candidate adds 1,910 lines and removes 130 from the starting checkout. Of the additions, 417 are tests and 369 are generated types or documents. Net implementation growth is 1,002 lines by that partition. This is an interface and compatibility change with real maintenance cost. The large v1.9.2 branch was not mass-deleted. Existing features and evidence remain available.

The compact UTF-8 representation of the model-facing run_operation schema (json.dumps, ensure_ascii=False, separators comma and colon) fell from 23,321 to 21,504 bytes using the same OperationRegistry. Reconstruct with the two revisions of agent/toolsets.py and _model_run_schema(_run_schema(OperationRegistry().proposal_tool_schema())). The 1,817-byte saving concerns one descriptor. A larger number of turns can easily erase it.

Local offline checks included 44 research, fit-reference, prefetch and receipt cases, an overlapping 33-case manual and request projection group, targeted refit, historical verification and schema checks, and the I4 targeted accuracy group (88 cases including 9 originally failing regressions). Frontend developer checks covered 18 targeted Vitest cases, ESLint and TypeScript. Counts overlap. Test logs include the Starlette client deprecation warning and statistical-library warnings on synthetic data. No host full gate. No claim of zero drift across the complete release suite.

The first MCP transport tests used an injected preview. Integrated tests launched the actual stdio subprocess, submitted the design, rejected a changed fingerprint, confirmed through the shared HTTP route, and fetched terminal status without returning approval credentials or numerical results. Manual and Agent bindings matched. The 4- and 16-row synthetic designs stayed descriptive. An initial 16-row failure exposed the late modeling-minimum refusal. No threshold changed.

Browser check used the Codex in-app browser and local Vite/API services with synthetic 32-row data only. The initial source fixture had no full run manifest. The standalone real panel verified manual binding, preview, approval and results. The first MCP request predated the column-type pin and was correctly rejected as stale. A complete imported project then verified the full app's Analyze → Research → Review MCP preview → Confirm analysis path on Raw input data. The result showed DID 7, OLS 6.999999999999986 and unadjusted SE 1.7320508075688776 with evidence. Initially, the artifact list made the standalone panel 3,960 pixels wide. After f3d870a0, standalone and full result panels had equal client and scroll widths at both 390×844 and 1440×900. Full app panel widths were 379 and 629 respectively. Previews stopped. Logs and synthetic project remain in ignored local/research-ui. The initial default recovery scan logged stale project bindings before the service was replaced with an isolated home. No live user project was submitted.

The refit test now checks the first unread full receipt against the actual child operation, old head and model address. Separate tests exercise the compact confirmed receipt and restoration. The simulation test reconstructs the seven-file 994d0e48 producer manifest and rejects a different sampler, mixed revisions and resume. The proposed separate verifier allowlist in 3a005b6d was left out of integration. Production still rejects different source hashes even if only comments changed. No new simulation evidence was generated.

## Replay and performance caveats

The first sandboxed run could not create local recovery entries. Its empty tool streams are unusable. With local recovery access, replay-research-34dc6fd0-resume aligned all 13 results and three refusals in one trace. The other aligned the first result and refused the recorded fit reference on the second. The historical reference began d77f0186 while the fresh session issued 2179cb3a. The recorder remaps named IDs but does not map that 64-hex command-bound token. Total refusals changed from 4 to 5 in two tapes. This remains an open replay gap, never a reason to weaken live approval binding. The real fresh-reference path is tested separately. Both replay directories and their reports are retained under local/agent-eval.

perf_host after previews stopped reported 5.9 GiB available, 9.0 GiB compressed, 6.8 GiB swap. No local timing, RSS or run-directory comparison is certified. Run registered alternating pairs at idle before accepting local performance. Keep release numerics and the 1.05 criterion unchanged. No held-out or dev18 launch, no paid usage.

## Fixed panel


The live NVIDIA free-route fixed panel qr55-ask-34dc6fd0-20261211 used one clean product tree and grader v2. All 55 final records ran, had a verdict, and showed the delivery marker. These are separate checks. The marker is not an independent review of analysis quality. One interrupted connection was archived and resumed without repeating completed tasks. No paid route. Provider billing metadata remains unknown. The registry reached full coverage while three tasks were still pending, so the final grades and records were checked independently.

| Final records | v1.9.1 de0dfba3 | previous 728c0bfe | research 34dc6fd0 |
|---|---:|---:|---:|
| Correct | 39/55 | 43/55 | 47/55 |
| Outside known exploration | 21/25 | 21/25 | 21/25 |
| Other questions | 18/30 | 22/30 | 26/30 |
| Answered requests | 292 | 313 | 279 |
| HTTP 429 | 0 | 138 | 18 |
| Input tokens | 11,276,696 | 12,539,443 | 10,564,242 |
| Output tokens | 138,507 | 152,892 | 129,367 |
| Failed tools / replies | 26/226 | 33/249 | 28/217 |
| Withdrawn drafts | 7 | 9 | 6 |
| Median task seconds | 43.5 | 223.2 | 56.6 |
| Median answered provider request seconds | 9.566 | 26.723 | 9.319 |

The 298 launch-ledger requests include 279 answered, 18 throttled and one connection failure. Final records exclude that stopped attempt. Checkout local grew from 2.54 to 2.73 GB on the storage guard (rounded). The 25-question comparison excludes known explorations across checkouts and the earlier standalone case, following the prior [mechanism audit](2026-12-11-v192-agent-mechanism-audit.md). This repeatedly viewed panel is not a sealed holdout. On those 25 the release, previous and research versions respectively used 114/112/97 answered calls, 4,097,304/4,224,950/3,541,513 input tokens and 8/83, 5/87, 2/72 failed tool replies. Median task times were 35.4/190.2/34.4 seconds.

Across all 55 there were nine gains and one loss versus release and four gains without losses versus the previous panel. All four gains are in previously explored items. This single run does not establish causation, generalization or local speed. Total prompt plus completion tokens fell by 6.3% versus release. The total attempted requests, tool failure fraction and median task time still exceed release values.

The raw provider stream includes the new intent property in 279 of 279 answered requests, but zero of 99 run_operation calls used it. One used the existing two-period playbook. Direct schema visibility provides no evidence of adoption. Thirteen of 28 refusals cite missing columns. The model first read the data schema and then requested an operation contract in ten affected tasks. In the inspected traces, the next payload discarded the column names from the schema receipt. This suggests keeping a compact list of exact names through contract discovery. Never silently substitute the nearest name.

**Blocking review finding after the panel.** The custom compact research line in this candidate lacks the normal workflow-result marker. The generic workbench state classification may fail to enforce the stricter evidence policy on derived values. Keep this candidate out of release and add explicit guarded handling before further live use. No private user analysis went into this panel. The baseline handoff checker reports historical B4/B5 log drift and does not recognize identifiers introduced by later ledgers. The new ledger covers the research work, without rewriting old evidence.

Reproduction files under ignored local/handoff/2026-12-11-v192-research-interface include metrics.py, adoption.py, results.txt and adoption.txt. Run metrics with PYTHONPATH=backend:scripts. The recordings are under local/agent-eval/panel-qr55-34dc6fd0-20261211. The earlier checkouts and release recording remain in place.
