#!/usr/bin/env python3
"""Return result files and task status through a job's log stream.

For batch schedulers where the submitting host cannot read the job's
filesystem and the log is the only channel back. Standard library only;
Python 3.7 or later.

Inside the job (stdout must reach the job log):

    python log_transport.py emit RESULT.json --name run1_result.json
    python log_transport.py mark train-seed3 done        # or: failed

On the submitting host, from a saved copy of the log:

    python log_transport.py collect JOB.log OUTDIR --require run1_result.json
    python log_transport.py check JOB.log --task train-seed3

Both client commands print a JSON report and exit non-zero unless every
announced file is complete and intact and every required file or task is
present. The scheduler's own job status is not consulted.
"""

import argparse
import base64
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import zlib

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
CHUNK = re.compile(r"@@B (\S+) ([0-9a-f]{12}) (\d+) (\d+) ([A-Za-z0-9+/=]+)\s*$")
END = re.compile(r"@@E (\S+) ([0-9a-f]{12}) (\d+) ([0-9a-f]{64}) (\d+)\s*$")
MARK = re.compile(r"@@M (\S+) (done|failed)\s*$")
MAX_CHUNKS = 1000000
MAX_BYTES = 1 << 30
WRITTEN = ("written", "unchanged")


def valid_name(name):
    return bool(NAME.match(name)) and ".." not in name


def frames(raw, name, width=3000):
    """Lines that carry `raw` under `name`; identical input gives identical lines.

    The default width keeps a line below the 4096 bytes that a pipe writes
    atomically, so concurrent writers do not split each other's records.
    """
    if not valid_name(name):
        raise ValueError("invalid name: %r" % name)
    if width < 16:
        raise ValueError("width must be at least 16")
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", compresslevel=9, mtime=0) as stream:
        stream.write(raw)
    packed = base64.b64encode(buffer.getvalue()).decode("ascii")
    chunks = [packed[i:i + width] for i in range(0, len(packed), width)]
    digest = hashlib.sha256(raw).hexdigest()
    ident = digest[:12]
    lines = ["@@B %s %s %d %d %s" % (name, ident, i, len(chunks), chunk)
             for i, chunk in enumerate(chunks)]
    lines.append("@@E %s %s %d %s %d" % (name, ident, len(chunks), digest, len(raw)))
    return lines


def parse(lines):
    """Read framed records from log lines; text before a marker is ignored."""
    parts, ends, marks, problems = {}, {}, [], []
    for number, line in enumerate(lines, 1):
        if "@@" not in line:
            continue
        m = CHUNK.search(line)
        if m:
            name, ident, index, total, payload = m.groups()
            index, total = int(index), int(total)
            if not valid_name(name) or total > MAX_CHUNKS or index >= total:
                problems.append({"line": number, "problem": "malformed chunk header"})
                continue
            slot = parts.setdefault((name, ident), {"total": total, "chunks": {}})
            if slot["total"] != total or slot["chunks"].get(index, payload) != payload:
                slot["conflict"] = True
            slot["chunks"][index] = payload
            slot["last"] = number
            continue
        m = END.search(line)
        if m:
            name, ident, total, digest, size = m.groups()
            if not valid_name(name) or not digest.startswith(ident):
                problems.append({"line": number, "problem": "malformed end record"})
                continue
            ends[(name, ident)] = (int(total), digest, int(size), number)
            continue
        m = MARK.search(line)
        if m:
            marks.append((m.group(1), m.group(2), number))
    return parts, ends, marks, problems


def unpack(text, size):
    """Decode and decompress without producing more than the declared size."""
    blob = base64.b64decode(text, validate=True)
    stream = zlib.decompressobj(16 + zlib.MAX_WBITS)
    raw = stream.decompress(blob, size + 1)
    if len(raw) > size or stream.unconsumed_tail:
        raise ValueError("stream exceeds the declared size")
    return raw


def assemble(parts, ends, max_bytes=MAX_BYTES):
    """Return {name: [emission, ...]} in log order, each with a status."""
    out = {}
    for key in set(parts) | set(ends):
        name, ident = key
        slot = parts.get(key, {"total": 0, "chunks": {}, "last": 0})
        item = {"name": name, "id": ident, "status": "incomplete", "data": None,
                "order": slot.get("last", 0)}
        if key in ends:
            total, digest, size, line = ends[key]
            item.update(sha256=digest, size=size, order=max(item["order"], line))
            have = slot["chunks"]
            if slot.get("conflict") or slot["total"] not in (0, total) or size > max_bytes:
                item["status"] = "corrupt"
            elif len(have) == total and all(i in have for i in range(total)):
                try:
                    raw = unpack("".join(have[i] for i in range(total)), size)
                except (ValueError, zlib.error):
                    raw = None
                if (raw is not None and len(raw) == size
                        and hashlib.sha256(raw).hexdigest() == digest):
                    item.update(status="ok", data=raw)
                else:
                    item["status"] = "corrupt"
            else:
                item["missing_chunks"] = total - len(have)
        out.setdefault(name, []).append(item)
    for emissions in out.values():
        emissions.sort(key=lambda e: e["order"])
    return out


def collect(lines, outdir, required=(), latest=False, max_bytes=MAX_BYTES):
    """Write intact files to `outdir`; never replace different existing bytes."""
    parts, ends, _, problems = parse(lines)
    outdir = Path(outdir)
    files = []
    for name, emissions in sorted(assemble(parts, ends, max_bytes).items()):
        report = {"name": name, "emissions": len(emissions)}
        bad = sorted({e["status"] for e in emissions if e["status"] != "ok"})
        chosen = None
        if latest:
            if emissions[-1]["status"] == "ok":
                chosen = emissions[-1]
            else:
                report["status"] = emissions[-1]["status"]
        elif bad:
            report["status"] = bad[0]
        elif len({e["sha256"] for e in emissions}) > 1:
            report["status"] = "ambiguous"
        else:
            chosen = emissions[-1]
        if chosen is not None:
            target = outdir / name
            report.update(sha256=chosen["sha256"], size=chosen["size"])
            if target.is_symlink():
                report["status"] = "conflict"
            elif target.exists():
                same = target.is_file() and target.read_bytes() == chosen["data"]
                report["status"] = "unchanged" if same else "conflict"
            else:
                outdir.mkdir(parents=True, exist_ok=True)
                target.write_bytes(chosen["data"])
                report["status"] = "written"
        files.append(report)
    present = {f["name"] for f in files if f["status"] in WRITTEN}
    missing = sorted(set(required) - present)
    ok = not problems and not missing and all(f["status"] in WRITTEN for f in files)
    return {"ok": ok, "files": files, "missing_required": missing, "log_problems": problems}


def check(lines, tasks):
    """The last marker of each named task decides; absence is not success."""
    _, _, marks, _ = parse(lines)
    history = {}
    for task, status, _ in marks:
        history.setdefault(task, []).append(status)
    report = [{"task": task, "status": history[task][-1] if task in history else "absent",
               "markers": len(history.get(task, []))} for task in tasks]
    others = sorted(t for t in history if t not in set(tasks) and history[t][-1] == "failed")
    return {"ok": bool(tasks) and all(r["status"] == "done" for r in report),
            "tasks": report, "other_failed_tasks": others}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="action")
    sub.required = True
    p = sub.add_parser("emit", help="print a file as framed log lines (job side)")
    p.add_argument("file", type=Path)
    p.add_argument("--name")
    p.add_argument("--width", type=int, default=3000)
    p = sub.add_parser("mark", help="print a task status marker (job side)")
    p.add_argument("task")
    p.add_argument("status", choices=["done", "failed"])
    p = sub.add_parser("collect", help="recover emitted files from a saved log")
    p.add_argument("log", type=Path)
    p.add_argument("outdir", type=Path)
    p.add_argument("--require", action="append", default=[])
    p.add_argument("--latest", action="store_true",
                   help="for a name emitted more than once, take the last emission "
                        "in the log, and only if it is intact")
    p.add_argument("--max-bytes", type=int, default=MAX_BYTES)
    p = sub.add_parser("check", help="verify task markers in a saved log")
    p.add_argument("log", type=Path)
    p.add_argument("--task", action="append", default=[], required=True)
    args = parser.parse_args(argv)

    if args.action == "emit":
        for line in frames(args.file.read_bytes(), args.name or args.file.name, args.width):
            print(line, flush=True)
        return 0
    if args.action == "mark":
        if not valid_name(args.task):
            parser.error("invalid task name")
        print("@@M %s %s" % (args.task, args.status), flush=True)
        return 0
    with open(args.log, encoding="utf-8", errors="replace") as handle:
        lines = handle.read().splitlines()
    if args.action == "collect":
        report = collect(lines, args.outdir, args.require, args.latest, args.max_bytes)
    else:
        report = check(lines, args.task)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
