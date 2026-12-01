# Proposition Tree

Use a proposition tree when the active thesis needs two or more intermediate
results, typically in a full-paper Goal. A study settled by one protocol does
not need one. The tree records how the thesis decomposes into results, which
earlier results are reused, which lines of attack were tried, and what to do
next, so a resumed session reads one file instead of the history.

It adds no new layer of truth: the thesis and its versions live in the
[research focus](../../research-focus/references/thesis-anchor.md), evidence lives
in `analysis/claims.jsonl` and the runs and proofs behind it. The tree only
connects them. Default location: `research/propositions.json`.

## Nodes

Each node is a proposition that is a result on its own ("on task A, the loop
extrapolates 64x without tuning"), so it stays true when the thesis is revised.

| Field | Meaning |
|---|---|
| `id`, `statement` | Stable id and one-sentence proposition |
| `kind` | `empirical`, `theory` or `engineering` |
| `parent`, `route` | The node it was split from and the route (split) it belongs to; the root has neither |
| `depends_on` | Nodes whose results this one needs; no cycles |
| `tractable` | `true` when one locked protocol, one proof obligation or one implementation task settles it; a tractable node is not split further |
| `role` | `connection` for the child that closes the gap of a reused result |
| `claim_ids` | Claims in `analysis/claims.jsonl` that settle it |
| `reuse` | The reuse check (below), required before the node is split or attacked |
| `anchored` | Thesis version under which its link to the thesis was last reviewed (default: current) |
| `retired` | `{"reason", "date"}` when dropped; the record stays |

Status is derived, never typed: **supported** when every linked claim is
supported, **limited** when the claims are supported or limited, **refuted**
when one is contradicted, otherwise **open**. A parent is not supported because
its children are. When every child of its active route stands, write the
composition argument or experiment for the parent and link that claim.

## Reuse before splitting or attacking

For every node, before splitting it or starting work on it, check whether
something already settles it, cheapest first:

1. this project: supported claims, earlier nodes (including those under
   retired routes) and existing runs;
2. earlier projects: their claim records (`project:<dir>#<claim id>`); without
   readable evidence they are hints only;
3. prior work: verified entries in `literature.jsonl`, theorems imported by
   research-survey, maintained libraries, benchmarks and datasets.

Record the outcome with the categories of the
[reuse and simplification audit](reuse-and-simplification.md); the audit record
holds the condition mapping (`audit_ref`). Sources are written `lit:<id>`,
`claim:<id>`, `project:<dir>#<claim id>` or `artifact:<name@version>`.

| `relationship` | Effect on the tree |
|---|---|
| `direct` | A claim citing the source settles the node; no new experiment. Literature must be resolved and read at least at section depth; a theorem known only from a secondary statement is not enough. |
| `needs-argument` | The node shrinks to its gap: add a child with `role: "connection"` that shows the prior result's conditions hold here. The parent's claim then cites the source and the connection result. |
| `model-change` | Reuse requires different assumptions. This changes the question; record the decision (`decision_ref`) before a route uses it. |
| `analogy` | A hint for routes or hypotheses. It cannot support the node. |
| `none` | `coverage` states what was searched, or "not searched: settling it directly is cheaper", explicitly. |

Keep the check bounded: search newly only for nodes on the critical path or
expensive leaves; otherwise consult the records already held. If a top-level
proposition turns out to be settled by prior work, the contribution changes:
run the [contribution audit](../../research-analyze/references/contribution-audit.md)
and the focus review instead of hiding the overlap.

## Routes

A route is one way of splitting or attacking a node: `id`, `node`, `status`
(`proposed`, `active`, `paused`, `retired`), `falsifier` (the result that would
end it), `budget` or `deadline`, and `last_progress`. A route becomes active
within the existing approval or delegation, like a protocol. Retire a failed
route with `retired_reason`; its settled children stay available to the next
route. Children under a non-active route are not worked on.

## Agenda

```text
python scripts/propositions.py check  --project <dir>
python scripts/propositions.py agenda --project <dir> --today <YYYY-MM-DD>
```

`agenda` returns `next` (the first item below) and the full lists, each
sorted by how many open nodes the item unblocks:

| Item | Next action |
|---|---|
| `resplit` | A child of an active route was refuted: retire or repair the route |
| `decision_needed` | A model-change reuse waits for a decision |
| `reuse_unchecked` | Run the reuse check for this node |
| `ready_to_compose` | Every child stands: write the parent's composition claim |
| `reuse_to_record` | Direct reuse found: write the claim citing the source |
| `ready_leaves` | Settle it: protocol, proof obligation or implementation task |
| `too_big` | Not tractable and not split: open a route with child propositions |
| `blocked`, `routes_proposed`, `reusable_from_retired`, `route_health`, `contribution_check`, `reanchor` | Context for the decision |

The coordinator sets `STATE.json` `next_action` from `next` unless a human
decision, a resource limit or a milestone gate comes first. `check_records.py
check` also validates the tree when it exists.

Do not split to show progress. Probe the hardest open remainder before
widening a split ([mathematical work](mathematical-work.md) applies the same
rule to proofs, and a mathematical obligation may use the node id). Two rounds
without a status change on the same node, or two failed predictions on one
route, call for a route comparison rather than another sibling.

When the thesis version changes, set `thesis_version` and review every node in
`reanchor`: keep and re-anchor, restate, or retire. In writing, headline
claims come from supported top-level nodes; reused nodes are presented as
prior results with their citations, not as contributions.

## Example

```json
{"schema_version": 1, "thesis_version": "T2", "root": "P0",
 "nodes": [
  {"id": "P0", "statement": "Weight-tied loops extrapolate without tuning", "kind": "empirical",
   "reuse": {"relationship": "none", "coverage": "literature.jsonl; arXiv queries in survey round 2"}},
  {"id": "P1", "statement": "The loop map is contractive", "kind": "theory", "parent": "P0",
   "route": "R1", "tractable": true, "claim_ids": ["C1"],
   "reuse": {"relationship": "direct", "sources": ["lit:smith2020"], "audit_ref": "research/analysis/reuse.md#P1"}},
  {"id": "P3", "statement": "The error bound transfers to the trained model", "kind": "theory",
   "parent": "P0", "route": "R1",
   "reuse": {"relationship": "needs-argument", "sources": ["lit:lee2021"], "audit_ref": "research/analysis/reuse.md#P3"}},
  {"id": "P3a", "statement": "The trained Jacobian norm stays below 1", "kind": "empirical",
   "parent": "P3", "route": "R2", "tractable": true, "role": "connection",
   "reuse": {"relationship": "none", "coverage": "not searched: one measurement settles it"}}],
 "routes": [
  {"id": "R1", "node": "P0", "status": "active", "falsifier": "no gain beyond 8x on task A", "budget": "40 GPU hours"},
  {"id": "R2", "node": "P3", "status": "active", "falsifier": "norm above 1 on held-out inputs", "deadline": "2026-12-20"}]}
```
