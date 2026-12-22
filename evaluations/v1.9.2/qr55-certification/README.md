# QR55 certification (2026-12-17)

User decision, 2026-12-17: "逐题认证（推荐）". Each of the 55 panel tasks was recomputed from its question
and data. The criteria were fixed first, in `CRITERIA.md`, committed before any task was recomputed and
without looking at any Agent result. Only tasks whose reference answer is unique and reproduced stay.
The 26 tasks that fail are not run again.

**Result: 29 of 55 certified.** These 29 form the panel `qr-certified-ask` in
`scripts/agent_eval/retest_panels.py`.

The first pass certified 33. Amendment 1 in `CRITERIA.md` (user decision 2026-12-17, "按两种读法重新认证")
reads "x causes y" both as a direct edge and as a directed path. It removed 222, 239 and 275: every method
selects the reference as a direct edge, but not as a path. The amendment was written after the first
`qr-certified-ask` round, in which the Agent missed 239 and 275, and was applied by rule to all twelve
causal tasks.

Amendment 2 (user decision 2026-12-18, "补规则并移出 070") reads an effect on a binary outcome with no
named scale as a risk difference, a risk ratio and an odds ratio. It removed 070: the risk difference
reproduces the reference 0.006, while the ratio intervals have lengths 0.310 and 0.313 in R and Python alike.
It was written after the deepseek-flash round in which v1.9.2 answered 070 on the risk-ratio scale. It was
applied by rule to all certified tasks; 070 was the only one in scope.

## Files

| File | What it is |
|---|---|
| `CRITERIA.md` | The four criteria and the procedure. |
| `recompute.py` | Python implementation, written from the questions (numpy, pandas, scipy, statsmodels, scikit-learn; DirectLiNGAM implemented directly). |
| `recompute.R` | R implementation, written separately (base R, pcalg 2.7.12, bnlearn 5.3). |
| `python-results.json`, `r-results.json` | Every reading's value. |
| `judge.py` | Applies the criteria mechanically. Every reading a script computes counts as a standard reading. Values are rounded as each question instructs, then QRData's own rule applies (±3%, prefix match). |
| `verdicts.json`, `VERDICTS.md` | Per-task verdict, failed criterion, reason, and all readings. |
| `rescore.py`, `rescore.json` | Recorded panel rounds rescored offline on the certified tasks. |

Reproduce with:

```
python recompute.py local/external/QRData/benchmark/data python-results.json
Rscript recompute.R local/external/QRData/benchmark/data r-results.json
python judge.py local/external/QRData/benchmark/QRData.json python-results.json r-results.json verdicts.json VERDICTS.md
```

## Why tasks were removed

| Criterion failed | Tasks | What happened |
|---|---|---|
| 1 determinate (16) | 103, 104 | New-book prices reproduce the reference; used-book prices, an equally literal reading of "textbook price", do not. |
| | 248 | Options A and B name the same variable twice. |
| | 316, 322, 327 | One standard estimator (IPW) rounds just outside ±3% of the true effect 4.00. |
| | 323, 351 | Most estimators miss the reference. |
| | 354 | log(wage) with hours as a regressor gives 4.35%, against the reference 4.11%. |
| | 356 | The adjustment set is left to the analyst, and the choices give -0.62 to 4.43. |
| | 380 | The question names no period and no convention: before/after crossed with per-restaurant/pooled gives -0.057 to 0.048. |
| | 070 | "The effect" on a binary outcome: only the risk difference gives the reference; the risk ratio and odds ratio do not. |
| | 222, 239, 275 | The reference holds for a direct edge only. Read as a directed path, DirectLiNGAM selects another option and PC selects none. |
| | 403 | The network is disconnected. The question's own definition gives 0, and reachable-only gives 0.033; only unreachable-at-n gives the reference 0.022. |
| 2 reproduced twice (5) | 106, 343, 349, 355, 381 | No standard reading reproduces the reference. |
| 3 supported by the data (5) | 116 | The pair's column R T2 radiculopathy is constant in the data. |
| | 193 | The data leave the pair unoriented, and the options offer no "neither". |
| | 224, 309 | The two methods disagree. |
| | 283 | Both methods find pjnk → P38, while the reference says no causal relationship. |

The 2026-12-12 errata named seven tasks whose references were ambiguous or not reproducible: 106, 323,
343, 349, 351, 355, 381. They named 116 and 283 as lacking evidence, and 193 as not identifiable. All ten
are among the 26 removed. The other 16 were found by this certification.

## Rescored rounds (grader v2, recorded grades, no new runs)

| Round | All 55 | First pass, 33 | 30 | Certified 29 |
|---|---|---|---|---|
| v1.9.1 candidate-de0dfba3 (NVIDIA baseline) | 39 | 28 | 27 | 26 |
| 16 v1.9.2 qr55-ask rounds, 2026-12-09 to 12-16 (NVIDIA) | 37–44 | 26–32 | 25–29 | 24–28 |
| qr55-ask-07d2913fa (NVIDIA) | 42 | 30 | 27 | 26 |
| qr-certified-ask-9bad446e4 (NVIDIA, ran the 33) | – | 31 | 30 | 29 |
| qr-certified-ask30-a8a64d053 (NVIDIA, stopped after 11) | – | – | 11/11 | 11/11 |
| v1.9.2 58eb31e31 on deepseek-flash (ran the 30) | – | – | 29 | 29 |
| v1.9.1 de0dfba3 on deepseek-flash (ran the 30) | – | – | 29 | 28 |

- Scores in a column added after a round ran are selection-affected for that round when the amendment
  removed one of its misses:
  - 9bad446e4 on the 30 and the 29;
  - v1.9.2 on deepseek-flash on the 29.
- The fair deepseek-flash comparison is on the 30 tasks both versions ran: 29 against 29.
- Rounds that ran before an amendment, and did not inform it, are comparable on the reduced set.
- The next round on the 29 is the first unbiased one for v1.9.2.
- Rounds archived on 2026-12-17 were rescored from their `grades-v2.json` members, extracted from
  `local/archive-store/` and checked against each archive's manifest SHA-256. Each round's misses on a
  reduced set equal its misses on the larger set minus the removed tasks.

## Limits

- The readings were chosen when the scripts were written, before either script ran.
- Three defects were fixed after the first run, in code, not in readings or criteria:
  - SciPy's SLSQP stopped at its starting point for the synthetic control.
  - The first R optimiser (softmax with BFGS) stopped short; it was replaced by projected gradient,
    which reaches the same loss as Python, 52.1296.
  - The judge compared 0 and 0.0 as strings.
- Causal-discovery tasks rest on two methods, not on R against Python for one method.
  - Continuous data: pcalg PC (R) and DirectLiNGAM (Python).
  - Discrete data: pcalg PC with G² and bnlearn pc.stable (both R).
  - No Python PC package is installed, and none was installed for this.
- The path reading of bnlearn uses the learned partially directed graph. The edge reading kept its
  committed form, one consistent extension (`cextend`).
