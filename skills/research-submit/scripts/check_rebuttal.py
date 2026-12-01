"""Deterministic rebuttal and revision QA checker (stdlib only).

Layout of a rebuttal folder (configurable via ``rebuttal.json``):

    ledger.json        canonical revision ledger: one entry per reviewer comment
    reviews/*.txt|md   verbatim review files (quotes are checked against these)
    replies/*.md       per-reviewer replies, general response, and AC note
    bindings.json      optional numeric provenance bindings for reply numbers
    manifest.json      optional SHA-256 snapshot of original manuscript sources
    rebuttal.json      optional config: char_limit, forbid, revised_dir, reviews_glob, replies_glob

Checks ledger schema, verbatim review quotes, complete ``[R1-C1]`` reply tag
coverage, per-reply character limits, unbacked revision promises under
``no_change`` or untagged paragraphs, concrete ``done`` manuscript locations
(``path``, ``path#anchor``, or ``path:L<line>``), experiment evidence links,
``ROUND_HALF_UP`` numeric bindings, forbidden terms, and allowed source diffs.
"""

from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
import re
import sys


sys.dont_write_bytecode = True

STATUSES = ("open", "planned", "drafted", "done", "blocked", "accepted_limit")
KINDS = ("edit", "experiment", "clarify", "limitation", "no_change")
DEFAULTS = {
    "char_limit": 5000,
    "forbid": [],
    "revised_dir": None,
    "reviews_glob": "reviews/*",
    "replies_glob": "replies/*.md",
}
TAG_RE = re.compile(r"\[([A-Z]{1,3}\d*-C\d+)\]")
PROMISE_RE = re.compile(
    r"\b(we will|we'll|will (?:add|include|revise|clarify|report|move|expand|release|update|run)|"
    r"in the (?:revised|final|camera-ready) (?:version|paper|manuscript)|in the revision)\b|"
    r"我们将|将在(?:修订|终稿)",
    re.IGNORECASE,
)
NUM_RE = re.compile(r"(?<![\w.\-])[+\-−]?\d+(?:\.\d+)?%|(?<![\w.\-])[+\-−]?\d+\.\d+")
LINE_LOC_RE = re.compile(r"^L?(\d+)(?:-L?(\d+))?$")
_WS = re.compile(r"\s+")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(source: Path, out: Path, allow: list[str]) -> dict:
    files = {
        p.relative_to(source).as_posix(): sha256(p)
        for p in sorted(source.rglob("*"))
        if p.is_file()
    }
    data = {"source_dir": str(source), "files": files, "allowed_changes": sorted(allow)}
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return data


def _norm(text: str) -> str:
    return _WS.sub(" ", text).strip()


def _strip_code(text: str) -> str:
    return re.sub(r"`[^`\n]*`", "", re.sub(r"```.*?```", "", text, flags=re.S))


def _resolve_json_key(data: object, dotted_key: str) -> object:
    cur = data
    for part in dotted_key.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            raise KeyError(part)
    return cur


def _format_rounded(raw_val: object, digits: int, scale: float, is_percent: bool) -> str:
    dec = Decimal(str(raw_val)) * Decimal(str(scale))
    quant = Decimal(1) if digits == 0 else Decimal(1).scaleb(-digits)
    rounded = dec.quantize(quant, rounding=ROUND_HALF_UP)
    formatted = f"{rounded:.{max(0, digits)}f}"
    return f"{formatted}%" if is_percent else formatted


def _check_bindings(folder: Path, bindings: list[dict]) -> list[str]:
    errors: list[str] = []
    ledger_cache: dict[Path, object] = {}
    for idx, item in enumerate(bindings, 1):
        if not isinstance(item, dict):
            errors.append(f"Binding #{idx}: expected JSON object")
            continue
        rel_file = str(item.get("file", "")).strip()
        display = str(item.get("display", "")).strip()
        if not rel_file or not display:
            errors.append(f"Binding #{idx}: requires nonempty 'file' and 'display'")
            continue
        target_file = folder / rel_file
        if not target_file.is_file():
            errors.append(f"Binding #{idx}: missing target file {rel_file}")
            continue

        digits = int(item.get("round", 2))
        scale = float(item.get("scale", 1.0))
        raw_val = item.get("value")
        if raw_val is None and item.get("ledger") and item.get("key"):
            ledger_ref = Path(str(item["ledger"]))
            ledger_file = ledger_ref if ledger_ref.is_absolute() else (folder / ledger_ref)
            if not ledger_file.is_file():
                errors.append(f"Binding #{idx}: missing ledger JSON {item['ledger']}")
                continue
            if ledger_file not in ledger_cache:
                ledger_cache[ledger_file] = json.loads(ledger_file.read_text(encoding="utf-8-sig"))
            try:
                raw_val = _resolve_json_key(ledger_cache[ledger_file], str(item["key"]))
            except KeyError as exc:
                errors.append(
                    f"Binding #{idx}: key {item['key']!r} not found in {item['ledger']} ({exc})"
                )
                continue

        if raw_val is not None:
            try:
                expected = _format_rounded(raw_val, digits, scale, display.endswith("%"))
            except (InvalidOperation, TypeError, ValueError) as exc:
                errors.append(f"Binding #{idx}: non-numeric ledger value {raw_val!r} ({exc})")
                continue
            norm_disp = display.lstrip("+").replace("−", "-")
            if norm_disp != expected:
                errors.append(
                    f"Binding #{idx} ({rel_file}): display {display!r} != rounded ledger {expected!r}"
                )
                continue

        doc_text = target_file.read_text(encoding="utf-8-sig").replace(r"\%", "%")
        if display not in doc_text:
            errors.append(f"Binding #{idx}: formatted value {display!r} not found in {rel_file}")
    return errors


def _check_done_location(revised: Path, eid: str, loc: str) -> str | None:
    if not loc:
        return f"Ledger {eid}: status done requires a concrete manuscript 'location'"
    if "#" in loc:
        path_part, _, anchor = loc.partition("#")
        target = revised / path_part
        if not path_part or not target.is_file():
            return f"Ledger {eid}: status done but location {loc!r} does not exist"
        if anchor and anchor not in target.read_text(encoding="utf-8-sig", errors="replace"):
            return f"Ledger {eid}: anchor {anchor!r} not found in {path_part}"
        return None
    if ":" in loc and not re.match(r"^[A-Za-z]:[\\/]", loc):
        path_part, _, line_spec = loc.rpartition(":")
        m_line = LINE_LOC_RE.match(line_spec)
        if path_part and m_line:
            target = revised / path_part
            if not target.is_file():
                return f"Ledger {eid}: status done but location {loc!r} does not exist"
            total_lines = len(target.read_text(encoding="utf-8-sig", errors="replace").splitlines())
            start_ln = int(m_line.group(1))
            end_ln = int(m_line.group(2) or start_ln)
            if start_ln < 1 or end_ln > total_lines or start_ln > end_ln:
                return (
                    f"Ledger {eid}: line range {line_spec!r} out of bounds for {path_part} "
                    f"(1..{total_lines})"
                )
            return None
    target = revised / loc
    if not target.is_file():
        return f"Ledger {eid}: status done but location {loc!r} does not exist"
    return None


def check_rebuttal(folder: Path, cfg: dict | None = None) -> tuple[list[str], dict]:
    conf_file = folder / "rebuttal.json"
    file_cfg = json.loads(conf_file.read_text(encoding="utf-8-sig")) if conf_file.is_file() else {}
    cfg = {**DEFAULTS, **file_cfg, **(cfg or {})}
    errors: list[str] = []
    report: dict = {"char_limit": cfg["char_limit"], "reply_character_counts": {}}

    ledger_path = folder / "ledger.json"
    if not ledger_path.is_file():
        return [f"Missing {ledger_path}"], report
    ledger = json.loads(ledger_path.read_text(encoding="utf-8-sig"))
    by_id: dict[str, dict] = {}
    for idx, entry in enumerate(ledger, 1):
        eid = entry.get("id")
        if not isinstance(eid, str) or not TAG_RE.fullmatch(f"[{eid}]"):
            errors.append(f"Ledger #{idx}: id {eid!r} must look like R1-C2 or AC-C1")
            continue
        if eid in by_id:
            errors.append(f"Ledger {eid}: duplicate id")
        by_id[eid] = entry
        if entry.get("status") not in STATUSES:
            errors.append(f"Ledger {eid}: status must be one of {list(STATUSES)}")
        action = entry.get("action") or {}
        if action.get("kind") not in KINDS:
            errors.append(f"Ledger {eid}: action.kind must be one of {list(KINDS)}")
        if not str(entry.get("quote", "")).strip():
            errors.append(f"Ledger {eid}: missing verbatim 'quote' from the review")
    report["ledger_entries"] = len(by_id)

    reviews = [p for p in sorted(folder.glob(cfg["reviews_glob"])) if p.is_file()]
    review_text = _norm(
        "\n".join(p.read_text(encoding="utf-8-sig", errors="replace") for p in reviews)
    )
    if not reviews:
        errors.append(f"No review files match {cfg['reviews_glob']}")
    else:
        for eid, entry in by_id.items():
            quote = _norm(str(entry.get("quote", "")))
            if quote and quote not in review_text:
                errors.append(f"Ledger {eid}: quote is not verbatim in any review file")

    replies = [p for p in sorted(folder.glob(cfg["replies_glob"])) if p.is_file()]
    if not replies:
        errors.append(f"No reply files match {cfg['replies_glob']}")
    tagged: set[str] = set()
    forbid = [t for t in cfg["forbid"] if t]
    for reply in replies:
        text = reply.read_text(encoding="utf-8-sig")
        rel = reply.relative_to(folder).as_posix()
        char_count = len(text.strip())
        report["reply_character_counts"][rel] = char_count
        if char_count > cfg["char_limit"]:
            errors.append(f"{rel}: {char_count} characters exceeds the limit of {cfg['char_limit']}")
        tags = TAG_RE.findall(text)
        tagged.update(tags)
        for tag in sorted(set(tags) - by_id.keys()):
            errors.append(f"{rel}: tag [{tag}] has no ledger entry")
        current = None
        for para in re.split(r"\n\s*\n", text):
            para_tags = TAG_RE.findall(para)
            if para_tags:
                current = para_tags[-1]
            for sent in re.split(r"(?<=[.!?。！？])\s+", para):
                if PROMISE_RE.search(sent):
                    entry_cur = by_id.get(current) or {}
                    kind = (entry_cur.get("action") or {}).get("kind")
                    if current is None or kind in (None, "no_change"):
                        errors.append(
                            f"{rel}: promise without a ledger action: {sent.strip()[:90]!r}"
                        )
                    elif entry_cur.get("status") == "done":
                        errors.append(
                            f"{rel}: [{current}] is marked done but still contains a future-tense promise: "
                            f"{sent.strip()[:90]!r}"
                        )
        lowered = text.lower()
        for term in forbid:
            if term.lower() in lowered:
                errors.append(f"{rel}: forbidden term {term!r}")
    for eid in sorted(by_id.keys() - tagged):
        errors.append(f"Ledger {eid}: no reply addresses it (tag [{eid}] missing)")

    revised = Path(cfg["revised_dir"]) if cfg["revised_dir"] else folder
    if not revised.is_absolute():
        revised = folder / revised
    for eid, entry in by_id.items():
        action = entry.get("action") or {}
        if entry.get("status") == "done":
            loc_err = _check_done_location(revised, eid, str(action.get("location", "")))
            if loc_err:
                errors.append(loc_err)
        if (
            action.get("kind") == "experiment"
            and entry.get("status") in ("drafted", "done")
            and not entry.get("evidence")
        ):
            errors.append(
                f"Ledger {eid}: experiment action needs 'evidence' (ledger keys, run ids, or paths)"
            )

    bindings_path = folder / "bindings.json"
    bindings = (
        json.loads(bindings_path.read_text(encoding="utf-8-sig"))
        if bindings_path.is_file()
        else []
    )
    if bindings:
        errors.extend(f"bindings: {msg}" for msg in _check_bindings(folder, bindings))
    bound = {(b.get("file"), str(b.get("display"))) for b in bindings if isinstance(b, dict)}
    unbound = 0
    for reply in replies:
        rel = reply.relative_to(folder).as_posix()
        for match in NUM_RE.finditer(_strip_code(reply.read_text(encoding="utf-8-sig"))):
            norm_tok = match.group(0).lstrip("+").replace("−", "-")
            if (rel, norm_tok) not in bound and (rel, match.group(0)) not in bound:
                unbound += 1
                errors.append(f"{rel}: number {match.group(0)} has no binding in bindings.json")
    report["unbound_numbers"] = unbound

    manifest_path = folder / "manifest.json"
    if manifest_path.is_file():
        man = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        src = Path(man["source_dir"])
        allowed = set(man.get("allowed_changes", []))
        changed = []
        for rel, digest in man["files"].items():
            p = src / rel
            if not p.is_file():
                changed.append(rel)
                errors.append(f"source: {rel} was deleted")
            elif sha256(p) != digest:
                changed.append(rel)
                if rel not in allowed:
                    errors.append(f"source: {rel} changed but is not in allowed_changes")
        report["original_files_changed"] = changed
    report["errors"] = len(errors)
    return errors, report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="cmd")
    chk = sub.add_parser("check", help="QA a rebuttal folder")
    chk.add_argument("folder", type=Path)
    chk.add_argument("--char-limit", type=int)
    chk.add_argument("--forbid", nargs="*", default=None, help="forbidden terms in replies")
    chk.add_argument("--report", type=Path, help="write QA JSON here (default: <folder>/QA.json)")
    snap = sub.add_parser("snapshot", help="hash original paper sources before revising")
    snap.add_argument("source", type=Path)
    snap.add_argument("--out", type=Path, required=True)
    snap.add_argument("--allow", nargs="*", default=[], help="files the revision may change")
    args = ap.parse_args(argv)
    if args.cmd == "snapshot":
        data = snapshot(args.source, args.out, args.allow)
        print(f"snapshot of {len(data['files'])} files -> {args.out}")
        return 0
    if args.cmd != "check":
        ap.print_help()
        return 2
    cfg: dict = {}
    if args.char_limit:
        cfg["char_limit"] = args.char_limit
    if args.forbid is not None:
        cfg["forbid"] = args.forbid
    errors, report = check_rebuttal(args.folder, cfg)
    out = args.report or (args.folder / "QA.json")
    with out.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    for err in errors:
        print(f"  - {err}")
    status_str = "FAILED" if errors else "PASS"
    print(
        f"REBUTTAL QA {status_str}: {report.get('ledger_entries', 0)} comments, report -> {out}"
    )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
