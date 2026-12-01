# Lab statistics, meta-layer lock and ideas adopted from two related projects (2026-12-01)

## Workflow lab

| Item | Change | Where |
|---|---|---|
| Paired statistics | Jeffreys-posterior paired interval for the mean pass-rate difference, per-scenario P(worse), sign test for breadth; verdicts `eligible`, `needs-more-runs`, `rejected`, `incomplete`. Close results get more runs on a fixed 3 -> 6 -> 12 schedule (`extend`); the `--tolerance` option is removed. | `scripts/workflow_lab.py compare`, `extend` |
| Ablation rounds | `--mode ablation`: the candidate only deletes (fewer words, added lines at most a fifth of removed lines) and must be non-inferior within a margin of at most 0.1; the improvement measure is `skill-words` (lower). Files more than half rewritten are reported. | `prepare`, `compare` |
| Meta-layer lock | Lab scripts, evaluation suites and rubrics, `skills/research-optimize/` and each round's frozen controls are owner-only. `prepare` refuses a candidate that touches them or a working tree that differs from the controls commit; `compare` refuses a round whose meta-layer digest changed. Events about the optimizer are ignored by `aggregate`. The protocol's "even if that skill changed itself" wording is gone. | `META_PATTERNS`, `check_meta_lock`, `meta_digest` |
| Targeted rounds | A targeted round declares what it may change (skills or files inside them); `select` lists the scenarios of every skill that can reach a target through links between skill files (links to another skill's `SKILL.md` are hand-offs and are not followed) plus every protected scenario, so criteria are frozen before candidates exist. When this note was written, a change to `research-write/SKILL.md` selected 12 of 115 scenarios on this branch; a change to shared references selects all. One of the two previous rounds must be a full round over every suite. Scenarios without a declared skill enter through `research-navigate`. | `select`, `prepare --scope targeted` |

`lab/L1` was re-frozen with its design (full round over core and integrity,
improvement mode) declared in `contract.json`; it has not been run.

## Adopted from Proofline and research-direction-selector

Both projects were read, not run; no code or text was copied. The vendored
ARS material in research-direction-selector is CC BY-NC 4.0 and was not used.

| Idea | Source | Adopted as |
|---|---|---|
| Deferred gaps stay counted and must be zero at freeze (`gate-sorry`) | research-direction-selector | `claim_audit.py`: `% deferred: <reason>` markers and `TBD` placeholders are counted; `--final` fails while any remain |
| A worker's PASS is a claim; ask for evidence, not verdicts; form a view before reading summaries | research-direction-selector (and the studies it cites) | shared contract, evidence rules |
| Accept delegated changes by touched paths; protected tests and evaluator | research-direction-selector | `research-implement/scripts/check_scope.py` (`scope_creep`, `test_tampering`, `false_claim`) |
| Keep a plain reference implementation; optimized code needs parity and a measured speedup | research-direction-selector | research-implement |
| Analytic floor for efficiency claims; measured vs. specified labels; state the model behind a bound | Proofline | `domains/dl.md` |
| Cheapest-first verification ladder; certificates only under stated assumptions; no `sorry` | Proofline, research-direction-selector | mathematical ideation reference |
| Bind theorem hypotheses to the code and a measurement | research-direction-selector | mathematical ideation reference |
| Review assumptions after two consecutive failed predictions; lead comparisons with paired intervals, trivial baselines and worst cases | research-direction-selector | research-analyze |
| Trivial (zero-action, constant, copy-last) baselines | research-direction-selector | research-baseline |
| Re-review carries every earlier finding with its origin | research-direction-selector | independent review reference |
| Small skills, deletion first, itemized edits | research-direction-selector | `tests/test_skill_budget.py` (150 lines), lab ablation mode, CONTRIBUTING |
| Audit findings become regression tests; CI runs the README quickstart | Proofline | CONTRIBUTING, CI installation preview |

Not adopted: domain-specific gates (action-shortcut probes for world models,
venue lexicons, fixed sentence-length limits), the paper LaTeX gate and its
watcher, swarm orchestration and cross-project knowledge sharing. They encode
one researcher's domain and tooling rather than general research practice, or
duplicate existing records (literature, claims, STATE.json).
