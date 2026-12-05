# Batch scheduler without a readable job filesystem

Use this when jobs run through a scheduler (a Kubernetes job launcher, a cloud
batch service, a queue behind a login node) and the host that submits them can
read neither the job's working directory nor its outputs. The job log is then
the only channel back. [shared-server.md](shared-server.md) covers the other
case, an SSH host whose files the client reads directly.

## Decide success from the payload, not from the scheduler

A scheduler reports the exit status of the job's entry command. A wrapper that
pipes the payload through a filter (`python run.py | tail -50`) exits with the
filter's status unless `set -o pipefail` is active, and a wrapper that loops
over tasks can end normally after one of them failed. Each task therefore
prints its own terminal marker from inside the job:

```text
python scripts/log_transport.py mark <task> done      # or: failed
```

and the client verifies a saved copy of the log:

```text
python scripts/log_transport.py check JOB.log --task <task> [--task <task> ...]
```

`check` exits non-zero when a named task has no marker or its last marker is
`failed`. A job that the scheduler calls succeeded but whose task marker is
absent is an unknown-status attempt in the run ledger, not a completed one.

## Return results through the log

```text
python scripts/log_transport.py emit results.json --name <attempt>_results.json   # in the job
python scripts/log_transport.py collect JOB.log <outdir> --require <attempt>_results.json
```

`emit` prints the file as compressed base64 lines framed with its SHA-256 and
size. `collect` rebuilds it from the saved log, ignores whatever the scheduler
puts before each line, and writes a file only when every chunk is present and
the digest matches. Otherwise it reports `incomplete`, `corrupt`, `ambiguous`
(two different contents under one name; `--latest` takes the last emission in
the log, and only if it is intact) or `conflict` (different bytes already exist
at the target) and exits non-zero. Record the reported SHA-256 with the attempt
in the run ledger.

- Prove the channel in the pilot: emit and collect one small file before the
  formal runs, because log retention, line-length limits and rate limits differ
  between schedulers. Save the full log before the scheduler expires it.
- Emit results, not checkpoints or datasets; large artifacts need a storage
  channel the project is authorized to use.
- A log is usually readable by more people than the job's files. Never emit
  credentials, tokens or restricted data.
- When a task fails, emit its partial result under a different name
  (`<attempt>_results.partial.json`), so that a partial file cannot be taken
  for a complete one.

## Keep a long task distinguishable from a hung one

Output that passes through `tail`, through `grep` without line buffering or
through a block-buffered interpreter appears only when the task ends. Print a
timestamped progress line at a known interval straight to the log (`python -u`,
`flush=True`, `grep --line-buffered`) and note the expected duration when
submitting. A silent task can then be diagnosed without cancelling it.

## Jobs without internet access

When models or data arrive through a mirror, fetch them in a short job before
the formal runs and record which items were actually served. A mirror can time
out while it is still caching a large file, so one failure does not show that
the item is unavailable. Decide substitutions for unavailable items before any
result of the affected comparison is seen, and record them, with the time, as
protocol deviations.

## Shared accounts

List and act only on jobs that carry the project's own prefix. Commands that
describe jobs can print other users' job specifications, including environment
variables that hold credentials: filter by prefix before printing, and never
copy such output into project records.
