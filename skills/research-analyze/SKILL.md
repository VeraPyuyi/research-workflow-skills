---
name: research-analyze
description: Use when research results need aggregation, uncertainty analysis, fair comparison, ablation or sensitivity analysis, or claim-evidence mapping; or when an existing paper needs a contribution audit, stronger explanatory contributions, theory-versus-experiment prioritization, or next-round research planning.
---

# Analyze Evidence and Strengthen Contributions

Read the [shared contract](../research-navigate/references/workflow-contract.md)
and applicable [domain references](../research-navigate/references/domains/index.md).
Read [model routing](../research-navigate/references/model-routing.md) only when dispatching work to more than one model;
then use it for native
analysis branches and independent review, and the
[reuse and simplification audit](../research-navigate/references/reuse-and-simplification.md)
when prior results may simplify current mathematics, code, experiments or claims.
Optional [evidence comparison and Jev](../research-navigate/references/decision-support.md) may assist a genuine
candidate choice; it is advisory and never decides a gate.

## Choose the requested depth

Keep a bounded calculation or interpretation focused on its supplied evidence.
For paper-wide contribution improvement, explanatory framing, theoretical value,
or further research planning, read the
[contribution audit](references/contribution-audit.md). Use that mode to examine
strengths and gaps across project evidence and produce an actionable next round.
Pure prose editing belongs to research-write; independent scientific criticism
belongs to research-review.
When the requested outcome includes a paper-facing display or results subsection,
read [evidence presentation](references/evidence-presentation.md). Plan from the
question and comparison to the claim, denominator and display; separate
presentation repair from missing analysis or evidence.

## Analyze the actual record

For a project's next-round or contribution audit, use
[research-focus](../research-focus/SKILL.md) to compare the current argument and
cumulative pivots with the stable theme. Distinguish an important narrower or
negative conclusion from an easier substitute problem. Preserve uncertainty:
neither on-theme relevance nor explanatory wording proves a mechanism.

1. Before aggregating, run `research-navigate/scripts/check_records.py check
   --milestone M3`: the protocol and evaluator locks must still match, and every
   used attempt must be completed and measured. Inspect the approved protocol,
   raw records, versions, selection rules and run manifest. Reconcile every attempt and explain missingness/exclusions before
   aggregation. Preserve original records.
2. Match comparison conditions, units, task/split/seed identities and resource
   budgets. Flag protocol or baseline mismatches before attributing differences
   to the proposed method.
3. Compute appropriate summaries and uncertainty for the sampling design. Distinguish
   nested observations from independent replicates and planned tests from
   post-outcome exploration. Do not impose a universal repetition count or test.
4. Use relevant ablations, sensitivity, failure and mechanism analyses to assess
   alternative explanations. Separate practical effect, statistical uncertainty,
   causal identification and scope of generalization.
5. Build a claim-evidence map: proposed statement, supporting observations and
   calculations, contradicting evidence, uncertainty, applicable conditions and
   status (supported, limited, contradicted or unresolved). Without an existing
   convention, write it as `research/analysis/claims.jsonl` (see the
   [default record layout](../research-navigate/references/records.md)), with
   the reported numbers in `values`, the departures from the locked protocol in
   `deviations` (an empty list when there are none) and, in
   `evidence_changed_decision`, which observation changed which decision.
   Carry estimand, denominator, dependence structure, uncertainty type and level.
   Apply [the evidence ledger](../research-navigate/references/evidence-ledger.md)
   when support is disputed or incomplete; do not infer what an untyped `+/-` means.
   For a paper-facing result, add the reader question, suitable display and
   bounded conclusion; keep failures, missingness and conditional populations
   visible in the same record. With a
   [proposition tree](../research-navigate/references/proposition-tree.md), link
   each claim to its node; a contradicted claim marks the node refuted and its
   route for a resplit.
6. Recommend continuation, targeted evidence, redesign, reframing or stopping.
   Negative results can complete an analysis; inconclusive evidence is not proof
   of equivalence or absence of an effect. After two consecutive locked
   protocols whose primary prediction failed, list the assumptions they shared
   and review them with research-design before planning a third variant.
   Open a comparison with the paired difference and its interval, the trivial
   baseline where one exists, and the worst cases, not only the mean.
7. Compare current derivations, implementations, experiments and claims with
   reusable prior work. Report the actual simplification, the condition checks,
   what contribution remains, and which experiments still provide unique evidence.
   Do not delete adverse or negative evidence because a simpler narrative exists.

When results appear to contradict theory, check the exact definition/assumption
revision and the claim's quantifiers before interpreting them. Separate a proof
defect, a model assumption not met, an implementation/configuration discrepancy
and an in-domain counterexample; do not infer which occurred without evidence.
Empirical support and proof-check status are separate. Preserve adverse results
and identify affected proofs, tests and paper claims when assumptions change.
Route source/transfer gaps to survey, mathematical repair to design, code issues
to implement, and a changed research question to ideate.

## Deliver and continue

Deliver computed tables/figures with source and transformation references,
uncertainty/validity notes, the claim-evidence map and a decision recommendation.
Include the shared handoff and actual execution status of any analysis code.
Consolidate principal conclusions at M3 before adopting them as settled findings;
route findings covered by startup delegation or a specific decision to write,
and evidence gaps to the appropriate stage. Do not ask again for routine
in-scope conclusion formation already delegated by the user.
Use a reviewer independent of the analysis branch for the principal-conclusions
gate, not after every calculation or contribution hypothesis. Inspect the actual tables, records, derivations and
simplification evidence, not only the analysis summary.

In contribution mode, also deliver evidence coverage, the contribution audit,
ranked opportunities and the shared round package. Compare new understanding
with the previous round. Continue feasible work already covered by the current
request, protocol and resources; use research-navigate to coordinate dependent
stages. A proposal is not execution; unsettled findings remain provisional until
the applicable milestone and authority are satisfied. Respect an analysis-only
boundary. In a full-paper Goal, completing the audit is an intermediate outcome,
not the end of manuscript, two-round review or reproduction-package work.

Example: a headline averaged across tasks should preserve per-task effects and
resource conditions. If a gain comes only from one expensive task setting, state
that dependency instead of presenting it as uniform improvement.

## Mathematical work when applicable

Measure what changed in the original problem, not the number of easy branches. Preserve the same obstacle identity across renaming and decompositions; two rounds without new understanding trigger a bounded route comparison. A useful local lemma can coexist with an open parent problem.
Read [mathematical work](../research-navigate/references/mathematical-work.md) for the optional record and return contract.
