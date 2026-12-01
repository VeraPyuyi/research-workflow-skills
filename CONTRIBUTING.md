# Contributing

## Changing skill behaviour

- A change meant to alter how agents behave goes through a workflow-lab round
  ([workflow lab](skills/research-optimize/references/workflow-lab.md)) when its
  effect can be measured: frozen controls, blind grading by a different model
  lineage, paired comparison, owner approval. A change the owner makes directly
  is recorded as such in `docs/CHANGELOG.md`, with the reason.
- Prefer deleting or narrowing a rule to adding one. Keep each `SKILL.md` within
  150 lines (`tests/test_skill_budget.py`); put detail in `references/`, read on
  demand.
- Make itemized edits. Do not rewrite whole skill files in one step.

## Meta layer

The lab scripts, the evaluation scenarios and rubrics, `skills/research-optimize/`
and each round's frozen controls are changed only by the owner, outside a lab
round (`META_PATTERNS` in `scripts/workflow_lab.py`). A change to them starts a
new round.

## Checks and regression tests

- Every fixed review or audit finding gets a test that fails on the old
  behaviour and passes on the fix, so it cannot silently return.
- Every validator ships with a passing and a failing fixture; a check that has
  never failed has not been shown to check anything.
- Before opening a pull request, run the commands in the README's
  verification section; CI runs them on Linux and Windows, together with the
  README's installation preview.
- When a skill changes, rebuild the release manifest and its validation receipt
  in `docs/releases/` as described in
  [workflow updates](skills/research-navigate/references/workflow-updates.md).
