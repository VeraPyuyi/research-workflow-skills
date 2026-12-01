# Multi-Round Revision, De-Scarring, and Precision Calibration (1 -> N)

Initial drafting (`0 -> 1`) builds the manuscript spine from the
[evidence ledger](../../research-navigate/references/evidence-ledger.md) and the
[paper presentation guide](paper-presentation.md) while preventing overclaims.
Multi-round revision (`1 -> N` after M4/M5 reviews or internal verification)
faces two opposite failure modes at once:

1. **Defensive patch accumulation ("audit scars"):** successive review or
   verification rounds staple internal bookkeeping nouns, pre-Method equation
   disclaimers, inline single-sample outliers, and repeated protocol qualifiers
   onto main-text sentences.
2. **Solo over-pruning ("cutting load-bearing walls"):** a single-pass smoothing
   edit strips superlinear resolution anchors, drops inference slowdowns paired
   with training speedups, or rounds numerical deltas into table contradictions.

Never discard a reviewed draft to rewrite from scratch, and never run an
unchecked smoothing pass without cross-checking raw tables and operator scaling.

## 1. Three-Bucket Triage Before Editing

Classify every qualifier, parenthetical, or caveat into one of three buckets
before changing `.tex` files:

| Bucket | Typical Symptoms | Required Action |
| :--- | :--- | :--- |
| **1. Internal audit scars (Delete or neutralize)** | Internal terms such as `locally archived endpoints`, `archived runs`, or `audit verdict`; Abstract or Page-1 caption disclaimers citing `Eq. (1)` before Method defines notation; inline `worst -0.16 dB` stuffed into a main-text summary sentence when per-sample extremes sit in an Appendix table; apologetic phrasing (`trailing BaselineB at ...`). | Replace internal words with reader-facing prose (`"Dashes indicate no corresponding result is reported"`); explain early figures geometrically and leave state-update algebra to Method; keep mean, uncertainty, win count, and an Appendix table pointer in main prose; state trade-offs directly (`"about 0.07 dB below BaselineB, with 49.0% fewer MACs at 256^2"`). |
| **2. Repeated protocol qualifiers (Consolidate once)** | `(FP32 forward evaluation)` in Introduction bullets; `pure IEEE FP32` repeated across 4+ captions; `complete-model` in every paragraph; `<N> parameter keys` repeated across main tables, prose, and Appendix. | State global evaluation conventions once in Experimental Setup (precision, whole-model accounting, shared backbone), keep exact parameter-key verification once in the Appendix when needed, and remove redundant copies elsewhere. |
| **3. Load-bearing scope anchors (Preserve intact)** | Quantitative inference slowdown paired with a quantitative training speedup; resolution anchors such as `at 256^2` on superlinear operators or mixed-resolution benchmarks; exact unrounded table deltas (`0.074` -> `about 0.07 below`, never `within 0.07`); evaluation unit granularity (clips vs. independent trajectories); local vs. global theorem scope. | **Never delete.** Preserve same-paragraph speedup/slowdown symmetry, resolution anchors on headline compute claims and standalone captions, unrounded table consistency, and exact scope qualifiers. |

## 2. Source Prevention Rule During Routine Edits

When addressing a review finding or verification gap on an existing draft, adjust
the claim verb or place the detail in its canonical section rather than stapling
a parenthetical onto headline sentences:

- Global evaluation and accounting conventions belong once in Experimental Setup.
- Full baseline matrices and per-instance worst cases belong in Appendix tables
  referenced from the main text.
- Regime and scaling boundaries belong in Limitations.
- Avoid appending parenthetical equation or protocol hedges onto the Abstract,
  Introduction contribution bullets, Figure 1 caption, or section conclusions.

## 3. Three-Step Cross-Audited Polish Loop Before Freeze

Run this loop before freezing a multi-round manuscript (`--no-sorry` at M4/M5)
or whenever [paper_gate.py](../scripts/paper_gate.py) emits `audit-scar` warnings:

1. **Read-only candidate triage:** Inspect the manuscript sections and Appendix
   tables. List proposed edits under Buckets 1 and 2, and explicitly list the
   Bucket 3 anchors kept untouched. Do not edit `.tex` sources yet.
2. **Dual read-only cross-audit (Brake + Cold-Reader Scan):**
   - **Table and math brake (independent read-only reviewer):** Check every
     proposed edit against raw tables and operator complexity, rating each
     `AGREE_CLEAN | PARTIAL | DISAGREE_KEEP` to block selective cost omission,
     rounding contradictions, stripped resolution anchors, or over-assertions
     (`not reported` vs. `not evaluated`).
   - **Cold-reader scan (fresh-context read-only pass):** Read the draft cold as
     an external venue reviewer to spot remaining repetition scars, defensive
     wording, or broken transitions.
3. **Reconcile and verify:** Apply only the reconciled edits in a single pass,
   then run [paper_gate.py](../scripts/paper_gate.py) (`--fix --compile --no-sorry`),
   [layout_audit.py](../scripts/layout_audit.py), and
   [claim_audit.py](../scripts/claim_audit.py) to confirm zero prose/table drift
   and zero unresolved gaps.
