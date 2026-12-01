# Changelog

## 2026-12-01 — proposition tree

An optional [proposition tree](../skills/research-navigate/references/proposition-tree.md)
(`research/propositions.json`) splits the active thesis into intermediate
results until each leaf is one protocol, proof obligation or implementation
task. Before a node is split or attacked, the reuse audit checks this project's
results, earlier projects' claim records and prior work; reuse is recorded as
direct, needs-argument (with a connection child for the gap), model-change,
analogy or none. Node status is derived from the claim record, parents need
their own composition claim, routes carry a falsifier and a budget, and
`propositions.py agenda` lists what to do next. Adapted from the research
program of research-direction-selector (proposition ladder and routes only).
A five-scenario behaviour suite covers resumption, refuted children,
composition and reuse; lab round L1 was re-frozen for it.

## 2026-12-01 — lab statistics and adopted practices

The workflow lab compares rounds with paired statistics and reruns close
results instead of widening a tolerance, supports ablation rounds and targeted
rounds with a periodic full round, and locks its own meta layer so no round can
change how rounds are judged. Practices adopted from Proofline and
research-direction-selector: counted draft deferrals with a final audit, a
scope check for delegated changes, evidence instead of verdicts from workers,
analytic floors for efficiency claims, a cheapest-first verification ladder,
trivial baselines, finding carry-over between review rounds and a SKILL.md line
budget. See [the notes](lab-statistics-20261201.md).

## 2026-11-23 — workflow lab

The optimizer is split into project retrospective events and repository-level
workflow-lab rounds (`scripts/workflow_lab.py`, `skills/research-optimize/references/workflow-lab.md`).
Projects no longer develop, validate or publish workflow changes or spend their
budget on them. Lab round `lab/L1` measures the review fixes; prepared, not run.

## 2026-11-23 — review fixes

See [the review-fix notes](review-fixes-20261123.md). The repository is licensed
under Apache-2.0 ([LICENSE](../LICENSE)). The paper-presentation study data moved
to the `paper-presentation-study-data` branch ([details](paper-presentation-study/DATA.md)).

## Earlier README sections (moved here unchanged)

### MathRSI integration and model readiness (2026-11-18)

The 18 existing skills now share optional mathematical handoffs: exact theorem
imports, connections to actual original inputs, a unique parent return owner,
and bounded probes of the hardest remainder. Returns are consumed once before
new work starts; useful in-flight work and original evidence remain pinned.
Goal completion and M1-M5 checks are unchanged. See
`skills/research-navigate/references/mathematical-work.md` and
`docs/math-rsi-validation-20261118.md` for scope and measured checks.

6.2 Astra/Sol are registered as pending local access. Old admissible models remain
active until the host actually exposes the new IDs and resources are verified.
Benchmark preferences do not grant access or certify mathematics. See
`docs/model-routing-20261118.md`. Updates stay within the project's runtime
profile; no paper is marked delivered merely because a suite was installed.

### 6.2 routing update (2026-11-21)

6.2 Astra and 6.2 Sol are activated for covered subscription work. See [the dated access and validation report](model-activation-20261121.md). Existing projects adopt this compatible update at recovery or handoff; running tasks remain pinned. A successful inference does not prove a fresh subagent spawn or host Goal auto-continuation.
