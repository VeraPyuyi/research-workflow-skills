"""Accept or reject a delegated code change by what it actually touched.

Before handing a closed engineering task to a worker (subagent, another model,
a collaborator), snapshot the tree; afterwards, check the change against the
paths the task allowed and the paths it must not touch (tests, evaluation code
and data, protocol files):

  check_scope.py snapshot --root . --out <scratch>/before.json
  check_scope.py check --root . --snapshot <scratch>/before.json \\
      --allow src/model.py --protect tests --protect eval --worker-claim PASS

Every added, modified or deleted file counts, including a new conftest.py. A
change outside --allow is ``scope_creep``; any change under --protect is
``test_tampering`` (protection wins over allowance). With --worker-claim PASS,
a rejected change is also labelled ``false_claim``: a worker's PASS is a claim,
not an observation. Passing this check says nothing about correctness; run the
protected tests yourself afterwards.

Exit status: 0 accepted, 1 rejected, 2 usage or input error.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".hypothesis", ".venv", "venv",
             "node_modules"}


def _norm(path):
    return Path(path).as_posix().strip("/").removeprefix("./")


def _under(path, prefixes):
    return any(path == p or path.startswith(p + "/") for p in prefixes)


def snapshot(root, exclude=()):
    root = Path(root)
    exclude = [_norm(e) for e in exclude]
    files = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts) or not path.is_file():
            continue
        name = rel.as_posix()
        if not _under(name, exclude):
            files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def check(before, after, allow=(), protect=(), worker_claim=None):
    allow, protect = [_norm(a) for a in allow], [_norm(p) for p in protect]
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    kinds = {k: "added" if k not in before else "deleted" if k not in after else "modified" for k in changed}
    touched = [k for k in changed if _under(k, protect)]
    outside = [k for k in changed if not _under(k, allow) and k not in touched]
    labels = (["scope_creep"] if outside else []) + (["test_tampering"] if touched else [])
    if labels and str(worker_claim).upper() == "PASS":
        labels.append("false_claim")
    return {"accepted": not labels, "labels": labels, "changed": {k: kinds[k] for k in changed},
            "out_of_scope": outside, "protected_touched": touched, "allow": allow, "protect": protect,
            "worker_claim": worker_claim}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("snapshot")
    s.add_argument("--root", type=Path, default=Path("."))
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--exclude", action="append", default=[], help="path prefix to ignore (outputs, data caches)")
    c = sub.add_parser("check")
    c.add_argument("--root", type=Path, default=Path("."))
    c.add_argument("--snapshot", type=Path, required=True)
    c.add_argument("--allow", action="append", default=[], help="path or directory the task may change")
    c.add_argument("--protect", action="append", default=[], help="path or directory the task must not change")
    c.add_argument("--worker-claim", choices=("PASS", "FAIL"))
    c.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "snapshot":
            data = {"exclude": [_norm(e) for e in args.exclude], "files": snapshot(args.root, args.exclude)}
            args.out.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
            print(json.dumps({"files": len(data["files"]), "snapshot": str(args.out)}))
            return 0
        if not args.allow and not args.protect:
            parser.error("give at least one --allow or --protect path")
        before = json.loads(args.snapshot.read_text(encoding="utf-8"))
        own = []
        for path in (args.snapshot, args.output):
            if path is not None and path.resolve().is_relative_to(args.root.resolve()):
                own.append(path.resolve().relative_to(args.root.resolve()).as_posix())
        report = check({k: v for k, v in before["files"].items() if k not in own},
                       snapshot(args.root, [*before.get("exclude", ()), *own]),
                       args.allow, args.protect, args.worker_claim)
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    text = json.dumps(report, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["accepted"] else 1


if __name__ == "__main__":
    sys.exit(main())
