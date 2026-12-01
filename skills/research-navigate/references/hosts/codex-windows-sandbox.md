# Codex host adapter: Windows sandbox verification

Read when dispatching implementation or verification workers on Windows hosts where
Codex subagents run inside restricted `workspace-write` or read-only sandboxes.
The scientific integrity rules in the [shared contract](../workflow-contract.md) do
not depend on this host adapter.

## Why full test runners fail or pollute inside Windows sandboxes

On Windows, sandboxed worker processes often lack ACL permissions for temporary
directories, named pipes, or subprocess IPC outside the workspace, and writing
bytecode or test runner caches inside the repository violates workspace hygiene:

- Commands such as `pytest`, `python -m py_compile`, `git clone`, or disk-backed
  `tempfile` creation can fail on sandbox ACL restrictions or leave `.pyc`,
  `__pycache__`, `.pytest_cache`, `.ruff_cache`, or `.mypy_cache` artifacts inside
  the working tree.
- A worker that works around a sandbox error by catching exceptions silently or
  substituting synthetic outputs corrupts scientific implementation integrity.

## Zero-disk in-memory worker self-check

Instruct sandboxed Windows workers to verify syntax and small functional invariants
purely in memory without writing bytecode or temporary files:

```powershell
python -E -s -X utf8 -B -c "import ast, pathlib; ast.parse(pathlib.Path('src/module.py').read_text(encoding='utf-8'))"
```

For small numerical or tensor shape smoke checks, import the edited module inside
the same `-E -s -X utf8 -B -c` one-liner and check deterministic outputs in memory
without touching disk.

## Honest `Verdict: BLOCKED` reporting

If a required check needs host permissions, external data, or a package unavailable
inside the sandbox:

- Report `Verdict: BLOCKED` with the exact failing command and error message.
- Never mask errors with bare/broad `except: pass`, random fallback calls inside
  `except` handlers (`randn`, `rand`, `uniform`, `normal`), `load_state_dict(..., strict=False)`,
  or hardcoded early loop `break` step caps.
- Claim `PASS` or `DONE` only when every assigned edit is complete and in-memory
  checks succeeded.

## Host-side deliverable gate outside the sandbox

Run full snapshot diffing, AST inspection, and unit/holdout test suites on the
coordinator host outside the worker sandbox using
[accept_worker_deliverable.py](../../../research-implement/scripts/accept_worker_deliverable.py):

1. Stage baseline snapshots and temporary worker receipts in an external scratch
   directory outside the repository root so bookkeeping never pollutes git status.
2. Before dispatch, record the workspace SHA-256 baseline and protected paths:
   `python -B skills/research-implement/scripts/accept_worker_deliverable.py --snapshot-out <scratch>/baseline.json --protect tests research/protocol`
3. After the worker exits, run the host gate against `<scratch>/baseline.json` with
   explicit `--allow`, `--protect`, `--exclude` (when sibling workers own disjoint
   paths), `--test-runner unittest|pytest`, and optional `--holdout-tests`.
