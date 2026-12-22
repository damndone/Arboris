# QR55 task certification: criteria fixed before any recomputation

Date: 2026-12-17. User decision: "逐题认证（推荐）". Keep only tasks whose answer is unique and
reproduced. Remove the rest from the panel and never test them again.

These criteria were written before any task was recomputed. They do not use any Agent round, grade or
transcript. The previously published errata (2026-12-12) are evidence about the reference answers,
not about the Agent. They are listed only so the result can be checked against them.

## Inputs

- Question: the QRData item's `data_description` plus its `question` (QRData.json at the pinned
  checkout in `local/external/QRData`).
- Data: the item's single data file.
- Reference: the item's `answer`.
- Grader: QRData's own rule, as frozen grader v2 applies it.
  - Numeric answers pass inside ±3% of the reference (a reference ending in % is divided by 100).
  - Multiple choice passes on a prefix match.

## A task is certified only when all four hold

1. **Determinate.** The question, its data description and the data fix one computation: the
   estimand, the sample, the variable definitions, and the method where the question names one.
   - Where the question leaves a choice, every standard choice must give an answer the grader accepts.
     Examples of choices: the estimator for an effect on observational data, which covariates to
     adjust for, the causal-discovery algorithm, the rounding of an intermediate step.
   - One accepted reading is not enough. If two standard readings disagree beyond the tolerance, the
     task is ambiguous.
2. **Reproduced twice, independently.** Two implementations reproduce the reference under the grader
   rule.
   - One is in R and one in Python (numpy / pandas / scipy / statsmodels, or a direct formula).
   - Each is written from the question alone.
   - The Workbench and the Agent are not used.
3. **Supported by the data.** A "which is more likely" causal question is certified only when the
   data support the reference relation.
   - The reference may come from domain knowledge or a simulator's graph (Sachs flow cytometry, the
     neuropathic pain simulator, the Arctic sea ice study). A known truth the data cannot recover is
     not an answer an analyst can reach.
   - The test: two standard methods both select the reference option on the given data.
     - Continuous data: pcalg PC (Gaussian CI test, alpha 0.05) and DirectLiNGAM (Python
       `lingam`, or a direct implementation if the package is absent).
     - Discrete data: pcalg PC with a G² test and bnlearn `pc.stable`.
   - The options map to graph features:
     - "x causes y" is a directed edge x → y;
     - "no causal relationship" is no edge between the pair;
     - "double sided" is never selectable from an acyclic graph, so such an answer fails.
   - Both methods must agree with the reference. Disagreement or an undirected edge means not
     certified.
4. **Self-contained.** The answer does not rest on facts outside the question and the data.
   Examples of outside facts: a textbook's unstated convention, a sample filter given only in the
   source chapter, a number given only in the source text.
   - Definitional questions (is a variable numerical or categorical, which error type applies, are
     outcomes disjoint) count as self-contained when the definition plus the data give one answer.

## Procedure

1. One script per implementation language computes every task and writes its value.
   - `evaluations/v1.9.2/qr55-certification/recompute.R`
   - `evaluations/v1.9.2/qr55-certification/recompute.py`
2. For each task a table records:
   - the reading(s) considered, the R value and the Python value, and the reference;
   - pass or fail on each criterion, and the verdict (certified, or the failed criterion and why).
3. Every value is recorded, including those that agree with the reference only by coincidence.
4. The certified tasks become a new panel, `qr-certified-ask`.
   - Changing `scripts/agent_eval/retest_panels.py` is a user decision, which the user made
     2026-12-17. The lint pin on that file is updated in the same change and recorded in
     `decisions.md`.
   - `qr55-ask` stays defined for history.
5. Old panel rounds are rescored offline on the certified subset from their recorded grades. No new
   live run is needed for that.
6. No task is repaired to pass.
   - A question is not reworded and a reference is not replaced: that would be grading against an
     answer key we wrote.
   - The errata's clarified versions are not used.

## Amendment 1 (2026-12-17): two readings of "x causes y"

User decision 2026-12-17: "按两种读法重新认证". Written before the path reading was computed for any task.

Why: criterion 3 mapped "x causes y" to a directed edge only. "x causes y" has a second standard reading:
x is a cause of y, directly or through other measured variables. Criterion 1 requires every standard
reading to give the reference, so the path reading must be checked too.

Disclosure: this amendment was made after the first `qr-certified-ask` round. In that round the Agent
missed two causal tasks, 239 and 275. The amendment therefore applies by rule to every causal task in
QR55, not to those two. Both the 33-task score and the re-certified score are reported.

The rule:

- Each causal method is read twice on the graph it estimated.
  - **Edge reading**, unchanged: "x causes y" is a directed edge x → y; "no causal relationship" is no
    edge between the pair.
  - **Path reading**: "x causes y" is a directed path from x to y; "no causal relationship" is no
    directed path in either direction.
- On a partially directed graph (PC), the path reading uses only definite information.
  - "x causes y" needs a path of directed edges x → … → y.
  - "No causal relationship" needs no path from x to y, nor from y to x, that could be directed, where
    a path may use directed edges in their direction and undirected edges either way.
  - Anything else selects no option.
- A causal task is certified only when every method under both readings selects the reference option.
- A task already removed stays removed: adding a reading cannot restore it.

## Amendment 2 (2026-12-18): the scale of an effect on a binary outcome

User decision 2026-12-18: "补规则并移出 070". Written before the ratio readings were computed for any task.

Why: a question that asks for "the effect" of a treatment on a binary outcome, without naming a scale,
has three standard readings for two-arm counts:

- the risk difference;
- the risk ratio;
- the odds ratio.

The first pass computed only the risk difference. Criterion 1 requires every standard reading to give
the reference. Criterion 4 forbids relying on a textbook's unstated convention.

Disclosure: this amendment was made after the deepseek-flash rounds of 2026-12-17, in which v1.9.2
answered 070 on the risk-ratio scale. It applies by rule to every certified task, and both the 30-task
and the re-certified scores are reported.

The rule:

- A task is in scope when its question asks for an effect, or an interval or test for an effect, of a
  treatment on a binary outcome and names no scale ("difference", "ratio", "odds").
- A question about an average treatment effect on a continuous outcome is a difference by definition
  and is out of scope.
- An in-scope task gets three readings, each computed in R and Python:
  - the risk difference with its Wald interval;
  - the risk ratio with its log-scale Wald interval;
  - the odds ratio with its log-scale Wald interval.
- It is certified only when all three give the reference.
- Scan of the 30 certified questions: only 070 is in scope.
