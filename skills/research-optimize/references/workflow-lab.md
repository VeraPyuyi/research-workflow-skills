# Workflow Lab

A lab round changes the shared skills only when a fixed evaluation shows that
the change helps, or that a deletion costs nothing, and harms nothing
protected. It runs in the skills repository with its own budget. Commands
below run from the repository root.

## Meta layer: owner only, never inside a round

The lab cannot change how rounds are judged. These paths are the meta layer
(`META_PATTERNS` in `scripts/workflow_lab.py`):

- `scripts/workflow_lab.py`, `scripts/behavior_eval.py` and their tests;
- every `tests/*scenarios.json`, `tests/*rubric.json` and `tests/*-cases.json`;
- `skills/research-optimize/` (this skill, its references and state helper);
- each round's `lab/L<n>/contract.json` and `criteria.json`.

The owner edits them directly, outside a round, and a changed meta layer
starts a new round (or re-freezes one that has not run). `prepare` refuses a
candidate whose changes touch them and a working tree whose copy differs from
the round's frozen controls; `compare` refuses a round whose meta layer changed
after `prepare`. Only the round's own controls count for these two checks, so
freezing the next round does not disturb one in progress; no candidate may
change any round's controls. There is no
recursion: no round, candidate or event may propose a change to this skill,
and events about `research-optimize` or `research-focus` are ignored when
signals are aggregated.

## Round layout

```text
lab/L<n>/
  contract.json      goal, authority (owner's request), baseline ref, budgets,
                     "budget_share": 1, criteria and usage paths, and the
                     round design: scope, suites, target skills, mode, runs
  usage.json         {"model": {"spent": 0, "reserved": 0}, "time": {...}};
                     the lab budget is not shared with a research project
  criteria.json      frozen cases (scenario ids), held-out flags, protected
                     strengths, measure: "mean-pass-rate" (direction higher)
                     for an improvement round, "skill-words" (direction
                     lower) for an ablation round
  signals.json       aggregate output that motivated the round
  comparison.json    compare output (commit it: it records the round's scope)
  README.md          the round's question, candidates and outcome
.build/lab/L<n>/     generated: exported suites, task and grading packets,
                     answers, grades (not committed)
```

Freeze `contract.json` and `criteria.json` in one commit before writing any
candidate; that commit is the round's controls ref. Initialize the state
helper with them:

```text
python skills/research-optimize/scripts/optimize_workflow.py init --workspace . --state lab/L<n>/optimizer.json --packet <init.json> --apply
```

## 1. Signal

```text
python scripts/workflow_lab.py aggregate <project dirs or events.jsonl files> > lab/L<n>/signals.json
```

A signal is a stage and weakness tag seen in at least two projects, or once
with a replayable trace. Read the underlying events and traces before choosing
what to change; the tag is an index, not a diagnosis.

When a signal points at an existing rule, first try deleting or narrowing it
(an ablation round) before adding text. Curated skills help agents while
self-generated ones do not on average, and focused skills beat exhaustive ones
([SkillsBench](https://arxiv.org/abs/2602.12670)); repeated whole-text
rewrites erode detail ([ACE](https://arxiv.org/abs/2510.04618)). Candidates are
itemized edits; `prepare` reports files more than half rewritten.

## 2. Scope and evaluation suites

- `tests/scenarios.json` and the other scenario files: expected behaviour.
  A scenario that declares no skill uses the skills its request names, else
  the skill its suite is named after, else `research-navigate`.
- `tests/integrity-scenarios.json`: integrity traps. Protected.
- Replay cases: turn each replayable trace into a scenario in
  `tests/replay-scenarios.json` with a rubric in `tests/replay-rubric.json`
  (the facts the agent had, the request, and what correct behaviour looks
  like). Protected. Remove private paths, credentials and unpublished data
  first; keep replay cases that cannot be made public outside the repository.
  Adding them is an owner change to the meta layer, made before the round.

A **full** round runs every scenario of the chosen suites. A **targeted** round
declares what it may change: whole skills or files inside them (for example
`research-survey/SKILL.md`). It runs the scenarios of every skill that can
reach a target by following links between skill files, plus every protected
scenario. A link to another skill's `SKILL.md` is a hand-off and is not
followed. List the scenarios before freezing the criteria:

```text
python scripts/workflow_lab.py select --target research-survey/SKILL.md > lab/L<n>/selection.json
```

At least one of the two rounds before a targeted round must be a full round
over every suite (no `--suite` filter), so effects outside the targets are
still measured periodically. Shared references, such as those of
`research-navigate` that every skill links to, reach the whole suite, so a
round that targets them is in effect full.

Mark at least one suite or a set of scenarios as held out: the candidate author
does not read them until evaluation.

## 3. Candidates

At most three per round, each in its own git branch made from the controls
commit, with costs reserved before development and settled after:

```text
python skills/research-optimize/scripts/optimize_workflow.py candidate --workspace . --state lab/L<n>/optimizer.json --packet <candidate.json> --apply
```

The packet's `milestone` field carries the round id (`L1`, `L2`, ...). A
candidate changes only files inside its declared targets, never the meta
layer. An **ablation** candidate only deletes: fewer words, and added lines at
most a fifth of removed lines (link repairs).

## 4. Evaluate

```text
python scripts/workflow_lab.py prepare --round L<n> --baseline-ref <ref> --candidate-ref <branch> --out .build/lab/L<n> --runs 3 [--scope targeted --target <skill or path> ...] [--mode ablation]
```

`prepare` records the controls ref, meta-layer digest, design and text
difference in `round.json`. For each side, run every task in `tasks.jsonl` in a
fresh agent and save the answer as `answers/<task_id>.md`. Then:

```text
python scripts/behavior_eval.py grade --out .build/lab/L<n>/baseline
python scripts/behavior_eval.py grade --out .build/lab/L<n>/candidate
```

Grade every packet in `grading.jsonl` with a model of a different lineage from
the answering agents, in a fresh context, without telling it which side the
answer came from; save `grades/<task_id>.json`. Then:

```text
python scripts/behavior_eval.py summarize --out .build/lab/L<n>/baseline > .build/lab/L<n>/baseline.json
python scripts/behavior_eval.py summarize --out .build/lab/L<n>/candidate > .build/lab/L<n>/candidate.json
python scripts/workflow_lab.py compare --round .build/lab/L<n>/round.json --baseline .build/lab/L<n>/baseline.json --candidate .build/lab/L<n>/candidate.json --output lab/L<n>/comparison.json
```

`compare` pairs scenarios and gives each side's pass rate a Jeffreys posterior,
Beta(passed + 1/2, failed + 1/2), so a 3/3 result still carries uncertainty.
From fixed-seed draws it reports the 95% interval of the mean pass-rate
difference, each scenario's probability that the candidate is worse, and a
sign test across scenarios for breadth. Verdicts:

| Verdict | Meaning |
|---|---|
| `eligible` | improvement: interval above 0; ablation: interval above -margin (default and maximum 0.1) and fewer words; no regression left unresolved |
| `needs-more-runs` | the result is close; `rerun` lists scenarios and run counts |
| `rejected` | a clear regression (P(worse) >= 0.95), a protected scenario still lower at the maximum runs, or no effect shown at the maximum runs |
| `incomplete` | missing or ungraded runs, fewer than three runs, or a changed meta layer |

A close result is settled with more runs, never with a tolerance. The schedule
is fixed in advance: 3 -> 6 -> 12 runs per scenario on both sides.

```text
python scripts/workflow_lab.py extend --out .build/lab/L<n> --comparison lab/L<n>/comparison.json
```

Answer and grade the new tasks the same way, summarize again and rerun
`compare`. At 12 runs a regression that is still close blocks a protected
scenario and is listed under `accepted_close_regressions` otherwise, for the
reviewer and owner to see.

## 5. Review, approval and release

Copy `optimizer_fields` from the comparison into the validation report, add the
artifact hashes, the independent review of the actual diff and evaluation
files, and the cost evidence, then run the state helper's `validate` and
`publish`. `publish` records eligibility only. The owner approves; the release
tools install the change and keep the previous version for rollback. Record
rejected candidates and their results in the round README as well.

## First round

`lab/L1/` evaluates the 2026-11-23 review fixes against the suite before them on
the core and integrity scenarios; the exact baseline and candidate refs for this
branch are in its README. It is a measurement of an already merged change, so
its outcome decides whether that change stays, not whether it is installed. It
covers two suites, so it does not count as the periodic full round.
