"""Workflow lab: improve the skill suite from evidence gathered across projects.

Research projects only log retrospective events (research/optimizer/events.jsonl,
see skills/research-optimize/SKILL.md). Improving the shared skills happens here,
at repository level, with its own budget and the owner's approval:

  aggregate  read event files from several projects and list recurring
             weaknesses: a stage/tag pair seen in at least --min-projects
             projects, or once with a replayable trace. Events about the
             optimizer itself (research-optimize, research-focus) are ignored.
  select     list the scenarios a targeted round must run for what it may
             change, so the round's criteria can be frozen first.
  prepare    check the meta-layer lock, export the baseline and candidate
             skill suites from git refs (or the working tree), measure the
             text difference and plan with_skill tasks for both sides.
  compare    compare the two behaviour summaries (scripts/behavior_eval.py
             summarize) with paired statistics and write a verdict plus the
             cases/strengths/measurements fields of the optimizer report.
  extend     add runs to the scenarios a comparison asked to rerun.

Meta layer. The lab process, the evaluation suites and rubrics, the grader
scripts, the optimizer skill and the round controls (META_PATTERNS) are edited
only by the owner, outside a round. prepare refuses a candidate that touches
them or a working tree whose copy differs from the frozen controls, and compare
refuses a round whose meta layer changed after prepare. Nothing in a round can
change how rounds are judged.

Statistics. Each scenario's pass rate on each side gets a Jeffreys posterior,
Beta(passed + 1/2, failed + 1/2); scenarios are paired and the 95% interval of
the mean difference is taken from Monte Carlo draws with a fixed seed. A
regression is clear when the candidate is worse with probability >= 0.95 and
close otherwise; a close regression is rerun with doubled runs (3 -> 6 -> 12),
never absorbed by a tolerance. An improvement round needs the interval's lower
end above zero; an ablation round (mode "ablation": the candidate deletes text)
needs it above -margin (at most 0.1) and fewer words. A sign test across
scenarios is reported for breadth. A protected suite (integrity, replay) may
not lose pass rate at all.

Scope. A full round runs every scenario of the chosen suites. A targeted round
declares what it may change (skills, or files inside skills) and runs only the
scenarios of skills that can read those files, following links between skill
files (a link to another skill's SKILL.md is a hand-off and is not followed),
plus every protected scenario. One of the two previous rounds must have been a
full round over every suite. A scenario that declares no skill uses the skills
its request names, else the skill its suite is named after, else
research-navigate, the entry point.
"""
import argparse
from collections import defaultdict
import difflib
import fnmatch
import hashlib
import io
import json
import math
from pathlib import Path
import posixpath
import random
import re
import shutil
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import behavior_eval  # noqa: E402

TAGS = {"scope-planning", "literature-citation", "ideation-novelty", "protocol-design",
        "implementation", "evaluation-integrity", "experiment-execution", "analysis-statistics",
        "writing-claims", "review", "coordination-state", "resource-budget", "authorization", "other"}
PROTECTED_SUITES = ("integrity", "replay")
IGNORED_STAGES = ("research-optimize", "research-focus")
ENTRY_SKILL = "research-navigate"
META_PATTERNS = (
    "scripts/workflow_lab.py", "scripts/behavior_eval.py",
    "tests/*scenarios.json", "tests/*rubric.json", "tests/*-cases.json",
    "tests/test_workflow_lab.py", "tests/test_behavior_eval.py",
    "skills/research-optimize/*",
    "lab/*/contract.json", "lab/*/criteria.json",
)
CLEAR = 0.95
MAX_MARGIN = 0.1
FULL_EVERY = 3
MD_LINK = re.compile(r"\]\(\s*<?([^)\s>#]+)")
SKILL_NAME = re.compile(r"\bresearch-[a-z]+(?:-[a-z]+)*")
SKILL_PATH = re.compile(r"(?:\.\./|skills/)(research-[a-z0-9-]+/[A-Za-z0-9_./-]+)")


# ---------------------------------------------------------------- signals

def read_events(paths):
    events, problems = [], []
    for path in paths:
        path = Path(path)
        files = sorted(path.rglob("events.jsonl")) if path.is_dir() else [path]
        for file in files:
            for number, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    problems.append(f"{file}:{number}: not JSON")
                    continue
                if not isinstance(row, dict) or not row.get("project") or not row.get("stage"):
                    problems.append(f"{file}:{number}: event needs project and stage")
                    continue
                events.append(row)
    return events, problems


def aggregate(events, min_projects=2):
    groups = defaultdict(lambda: {"projects": set(), "weaknesses": [], "traces": []})
    unknown, ignored = set(), 0
    for event in events:
        if event["stage"] in IGNORED_STAGES:
            ignored += 1
            continue
        for weakness in event.get("weaknesses") or []:
            if not isinstance(weakness, dict):
                continue
            tag = weakness.get("tag", "other")
            if tag not in TAGS:
                unknown.add(tag)
                tag = "other"
            group = groups[(event["stage"], tag)]
            group["projects"].add(event["project"])
            group["weaknesses"].append(weakness.get("text", ""))
            if weakness.get("trace_ref"):
                group["traces"].append({"project": event["project"], "trace_ref": weakness["trace_ref"]})
    signals = []
    for (stage, tag), group in groups.items():
        recurring = len(group["projects"]) >= min_projects
        if recurring or group["traces"]:
            signals.append({"stage": stage, "tag": tag, "projects": sorted(group["projects"]),
                            "occurrences": len(group["weaknesses"]), "examples": group["weaknesses"][:5],
                            "replayable_traces": group["traces"][:5],
                            "basis": "recurring" if recurring else "replayable-trace"})
    signals.sort(key=lambda s: (-len(s["projects"]), -s["occurrences"], s["stage"], s["tag"]))
    return {"events": len(events), "ignored_events": ignored, "signals": signals,
            "unknown_tags": sorted(unknown),
            "note": "Signals are candidates for a lab round, not evidence that a change helps."}


# ---------------------------------------------------------------- meta lock

LAB_CONTROLS = ("lab/*/contract.json", "lab/*/criteria.json")


def is_meta(path, round_id=None):
    """Meta-layer path. With a round id, other rounds' controls do not count (rounds may be frozen in turn)."""
    path = path.replace("\\", "/")
    if any(fnmatch.fnmatchcase(path, pattern) for pattern in LAB_CONTROLS):
        return round_id is None or path in (f"lab/{round_id}/contract.json", f"lab/{round_id}/criteria.json")
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in META_PATTERNS)


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "core.quotepath=off", *args],
                          capture_output=True, text=True, check=True).stdout


def changed_paths(root, ref, candidate="WORKTREE"):
    """Paths the candidate changed since ref (three-dot for a ref; tracked and untracked for WORKTREE)."""
    if candidate == "WORKTREE":
        names = _git(root, "diff", "--name-only", ref).splitlines()
        names += _git(root, "ls-files", "--others", "--exclude-standard").splitlines()
    else:
        names = _git(root, "diff", "--name-only", f"{ref}...{candidate}").splitlines()
    return sorted({n for n in names if n})


def controls_commit(root, round_id):
    return _git(root, "log", "-1", "--format=%H", "--",
                f"lab/{round_id}/contract.json", f"lab/{round_id}/criteria.json").strip()


def meta_files(root, round_id=None):
    root = Path(root)
    files = set()
    for pattern in META_PATTERNS:
        matches = (root / pattern[:-2]).rglob("*") if pattern.endswith("/*") else root.glob(pattern)
        files.update(p for p in matches if p.is_file() and p.suffix != ".pyc" and "__pycache__" not in p.parts
                     and is_meta(p.relative_to(root).as_posix(), round_id))
    return sorted(files)


def meta_digest(root=ROOT, round_id=None):
    root = Path(root)
    digest = hashlib.sha256()
    for path in meta_files(root, round_id):
        digest.update(f"{path.relative_to(root).as_posix()}\0{hashlib.sha256(path.read_bytes()).hexdigest()}\n"
                      .encode())
    return digest.hexdigest()


def check_meta_lock(root, controls_ref, candidate_ref, round_id=None):
    problems = []
    drift = [p for p in changed_paths(root, controls_ref) if is_meta(p, round_id)]
    if drift:
        problems.append(f"the working tree's meta layer differs from the frozen controls ({controls_ref[:12]}): "
                        + ", ".join(drift[:8]))
    if candidate_ref != "WORKTREE":
        touched = [p for p in changed_paths(root, controls_ref, candidate_ref) if is_meta(p)]
        if touched:
            problems.append("the candidate changes the meta layer: " + ", ".join(touched[:8]))
    return problems


# ---------------------------------------------------------------- suites and text

def export_skills(ref, target, root=ROOT):
    """Write the skills/ tree of a git ref (or the working tree for 'WORKTREE') into target/skills."""
    target = Path(target)
    if ref == "WORKTREE":
        shutil.copytree(Path(root) / "skills", target / "skills", dirs_exist_ok=False,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        return
    data = subprocess.run(["git", "-C", str(root), "archive", "--format=tar", ref, "skills"],
                          capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive.getmembers():
            name = Path(member.name)
            if member.issym() or member.islnk() or name.is_absolute() or ".." in name.parts:
                raise ValueError(f"Unsafe archive member: {member.name}")
        archive.extractall(target, filter="data")


def tree_files(skills_dir):
    skills_dir = Path(skills_dir)
    return {p.relative_to(skills_dir).as_posix(): p.read_bytes() for p in sorted(skills_dir.rglob("*"))
            if p.is_file() and p.suffix != ".pyc" and "__pycache__" not in p.parts}


def _lines(data):
    return data.decode("utf-8", "replace").splitlines() if data is not None else []


def _words(files):
    return sum(len(v.decode("utf-8", "replace").split()) for k, v in files.items()
               if k.endswith((".md", ".yaml", ".yml")))


def diff_trees(baseline_dir, candidate_dir):
    """Changed files, line counts and instruction words (.md/.yaml) of two exported skills trees.

    Line endings are ignored: git archive and a working tree may convert them differently.
    """
    base = {k: v.replace(b"\r\n", b"\n") for k, v in tree_files(baseline_dir).items()}
    cand = {k: v.replace(b"\r\n", b"\n") for k, v in tree_files(candidate_dir).items()}
    changed = sorted(k for k in set(base) | set(cand) if base.get(k) != cand.get(k))
    added = removed = 0
    rewritten = []
    for name in changed:
        old, new = _lines(base.get(name)), _lines(cand.get(name))
        gone = 0
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=old, b=new, autojunk=False).get_opcodes():
            if tag in ("replace", "delete"):
                gone += i2 - i1
            if tag in ("replace", "insert"):
                added += j2 - j1
        removed += gone
        if new and len(old) >= 20 and gone > len(old) / 2:
            rewritten.append(name)
    return {"changed_files": changed, "changed_skills": sorted({k.split("/", 1)[0] for k in changed}),
            "added_lines": added, "removed_lines": removed, "rewritten_files": rewritten,
            "baseline_words": _words(base), "candidate_words": _words(cand)}


def link_graph(*skills_dirs):
    """Files of the skills trees and the links between them (paths relative to skills/).

    A link to another skill's SKILL.md is a hand-off to that stage, not material
    the linking skill reads, so it is not an edge.
    """
    files, texts = set(), {}
    for skills_dir in skills_dirs:
        for name, data in tree_files(skills_dir).items():
            files.add(name)
            if name.endswith((".md", ".yaml", ".yml")):
                texts.setdefault(name, set()).add(data.decode("utf-8", "replace"))
    edges = defaultdict(set)
    for name, variants in texts.items():
        base = posixpath.dirname(name)
        for text in variants:
            targets = [posixpath.normpath(posixpath.join(base, link)) for link in MD_LINK.findall(text)
                       if not re.match(r"[a-z][a-z0-9+.-]*:", link)]
            targets += [path.rstrip(".") for path in SKILL_PATH.findall(text)]
            for target in targets:
                own = target.split("/", 1)[0] == name.split("/", 1)[0]
                if target in files and (own or not target.endswith("/SKILL.md")):
                    edges[name].add(target)
    return files, edges


def _target(value):
    value = value.replace("\\", "/").strip("/")
    for prefix in ("./", "skills/"):
        value = value.removeprefix(prefix)
    return value


def _under(name, targets):
    return any(name == t or name.startswith(t.rstrip("/") + "/") for t in targets)


def affected_skills(targets, files, edges):
    """Skills whose own files, or files reachable from them by links, include a target."""
    target_files = {f for f in files if _under(f, targets)}
    affected = {t.split("/", 1)[0] for t in targets}
    for skill in sorted({f.split("/", 1)[0] for f in files} - affected):
        seen = {f for f in files if f.startswith(skill + "/")}
        stack = list(seen)
        while stack and not seen & target_files:
            for nxt in edges.get(stack.pop(), ()):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        if seen & target_files:
            affected.add(skill)
    return affected


def scenario_skills(item, suite=None, known=()):
    """Declared skills; else skills the request names; else the suite's namesake skill; else the entry skill."""
    declared = set(behavior_eval._skills(item))
    if declared:
        return declared
    named = {name for name in SKILL_NAME.findall(behavior_eval._prompt(item)) if name in known}
    if named:
        return named
    return {suite} if suite in known else {ENTRY_SKILL}


def known_skills(*skills_dirs):
    return {p.name for d in skills_dirs for p in Path(d).iterdir() if p.is_dir()}


def select_scenarios(suites, affected, known=()):
    return sorted(f"{suite}/{item.get('id')}" for suite, (items, _) in suites.items() for item in items
                  if suite in PROTECTED_SUITES or scenario_skills(item, suite, known) & affected)


def full_round_missing(round_id, lab_dir):
    """None when one of the two previous rounds was a full round over every suite."""
    match = re.fullmatch(r"L([1-9][0-9]*)", round_id)
    if not match:
        return "a targeted round needs a round id L<n>"
    n = int(match.group(1))
    for k in range(max(1, n - FULL_EVERY + 1), n):
        path = Path(lab_dir) / f"L{k}" / "comparison.json"
        if path.is_file():
            info = json.loads(path.read_text(encoding="utf-8")).get("round") or {}
            if info.get("scope") == "full" and info.get("suites") is None:
                return None
    return (f"none of the {FULL_EVERY - 1} previous rounds was a full round over every suite; "
            "run this round with scope full")


def select(targets, suites=None, ref="WORKTREE", root=ROOT):
    """Scenarios a targeted round runs if it may change `targets`, read from the tree at ref."""
    import tempfile
    targets = [_target(t) for t in targets]
    with tempfile.TemporaryDirectory() as tmp:
        export_skills(ref, tmp, root)
        known = known_skills(Path(tmp) / "skills")
        unknown = sorted({t for t in targets if t.split("/", 1)[0] not in known})
        if unknown:
            raise ValueError(f"targets outside the known skills: {', '.join(unknown)}")
        affected = affected_skills(targets, *link_graph(Path(tmp) / "skills"))
    cases = select_scenarios(behavior_eval.load_suites(suites), affected, known)
    return {"targets": sorted(targets), "affected_skills": sorted(affected),
            "cases": [{"id": key, "held_out": key.split("/", 1)[0] in PROTECTED_SUITES} for key in cases]}


def prepare(round_id, baseline_ref, candidate_ref, out, runs=3, suites=None, *, scope="full", targets=None,
            mode="improve", margin=None, controls_ref=None, root=ROOT, lab_dir=None):
    out, root = Path(out), Path(root)
    lab_dir = Path(lab_dir) if lab_dir else root / "lab"
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"{out} is not empty; use a new round directory")
    if scope not in ("full", "targeted") or mode not in ("improve", "ablation"):
        raise ValueError("scope is full or targeted; mode is improve or ablation")
    targets = [_target(t) for t in targets or ()]
    if (scope == "targeted") != bool(targets):
        raise ValueError("a targeted round declares its targets; a full round declares none")
    if mode == "ablation":
        margin = MAX_MARGIN if margin is None else margin
        if not 0 < margin <= MAX_MARGIN:
            raise ValueError(f"the non-inferiority margin must be in (0, {MAX_MARGIN}]")
    elif margin is not None:
        raise ValueError("a margin applies only to ablation rounds")
    if scope == "targeted":
        missing = full_round_missing(round_id, lab_dir)
        if missing:
            raise ValueError(missing)
    controls_ref = controls_ref or controls_commit(root, round_id)
    if not controls_ref:
        raise ValueError(f"commit lab/{round_id}/contract.json and criteria.json first, or pass a controls ref")
    controls_ref = _git(root, "rev-parse", "--verify", controls_ref + "^{commit}").strip()
    problems = check_meta_lock(root, controls_ref, candidate_ref, round_id)
    if problems:
        raise ValueError("; ".join(problems) + ". Only the owner changes the meta layer, outside a round.")
    for side, ref in (("baseline", baseline_ref), ("candidate", candidate_ref)):
        export_skills(ref, out / side, root)
    text = diff_trees(out / "baseline/skills", out / "candidate/skills")
    if not text["changed_files"]:
        raise ValueError("the baseline and candidate skills are identical")
    if mode == "ablation" and not (text["candidate_words"] < text["baseline_words"]
                                   and text["added_lines"] <= text["removed_lines"] // 5):
        raise ValueError("an ablation must remove text: fewer words, and added lines at most a fifth of removed lines")
    loaded = behavior_eval.load_suites(suites)
    known = known_skills(out / "baseline/skills", out / "candidate/skills")
    only, affected = None, None
    if scope == "targeted":
        outside = [f for f in text["changed_files"] if not _under(f, targets)]
        if outside:
            raise ValueError(f"the candidate changes files outside the declared targets: {', '.join(outside[:8])}")
        affected = affected_skills(targets, *link_graph(out / "baseline/skills", out / "candidate/skills"))
        only = set(select_scenarios(loaded, affected, known))
        if not only:
            raise ValueError("no scenario in the chosen suites exercises the targets")
    seed = int(hashlib.sha256(round_id.encode()).hexdigest()[:8], 16)
    summary = {"round": round_id, "baseline_ref": baseline_ref, "candidate_ref": candidate_ref,
               "controls_ref": controls_ref, "runs": runs, "scope": scope,
               "suites": sorted(suites) if suites else None, "targets": sorted(targets) if targets else None,
               "affected_skills": sorted(affected) if affected is not None else None,
               "mode": mode, "margin": margin, "seed": seed, "meta_digest": meta_digest(root, round_id),
               "text": text}
    for side in ("baseline", "candidate"):
        tasks = behavior_eval.plan(out / side, runs, suites, seed=seed,
                                   skills_root=(out / side / "skills").resolve().as_posix(),
                                   conditions=("with_skill",), only=only,
                                   default_skills=lambda suite, item: sorted(scenario_skills(item, suite, known)))
        summary[side] = {"tasks": len(tasks), "tasks_file": str(out / side / "tasks.jsonl")}
    (out / "round.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def extend(out, rerun):
    """Append tasks so each listed scenario reaches the given number of runs on both sides."""
    out, added = Path(out), {}
    for side in ("baseline", "candidate"):
        path = out / side / "tasks.jsonl"
        tasks = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
        by_key = defaultdict(list)
        for task in tasks:
            by_key[f"{task['suite']}/{task['scenario']}"].append(task)
        new = []
        for key, target in sorted(rerun.items()):
            if key not in by_key:
                raise ValueError(f"{key} is not planned on the {side} side")
            template = by_key[key][0]
            for run in range(max(t["run"] for t in by_key[key]) + 1, int(target) + 1):
                task_key = f"{key}/{template['condition']}/{run}"
                new.append(dict(template, run=run, task_id=hashlib.sha256(task_key.encode()).hexdigest()[:16]))
        with path.open("a", encoding="utf-8") as handle:
            handle.writelines(json.dumps(t, ensure_ascii=False) + "\n" for t in new)
        added[side] = len(new)
    return added


# ---------------------------------------------------------------- comparison

def sign_test(wins, losses):
    """Two-sided exact binomial test of wins against losses (ties dropped)."""
    n = wins + losses
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(wins, losses) + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def posterior(pairs, draws, seed):
    """95% interval of the mean paired difference, P(mean > 0) and per-scenario P(candidate worse)."""
    rng = random.Random(seed)
    means, worse = [], [0] * len(pairs)
    for _ in range(draws):
        total = 0.0
        for i, (b, c) in enumerate(pairs):
            pb = rng.betavariate(b["passed"] + 0.5, b["runs"] - b["passed"] + 0.5)
            pc = rng.betavariate(c["passed"] + 0.5, c["runs"] - c["passed"] + 0.5)
            total += pc - pb
            worse[i] += pc < pb
        means.append(total / len(pairs))
    means.sort()
    return ([round(means[int(0.025 * draws)], 4), round(means[int(0.975 * draws) - 1], 4)],
            round(sum(m > 0 for m in means) / draws, 4), [w / draws for w in worse])


def compare(baseline, candidate, min_runs=3, *, round_info=None, max_runs=12, draws=4000, root=ROOT):
    round_info = round_info or {}
    mode = round_info.get("mode", "improve")
    margin = round_info.get("margin") if mode == "ablation" else None
    if mode == "ablation" and not (isinstance(margin, (int, float)) and 0 < margin <= MAX_MARGIN):
        raise ValueError("an ablation comparison needs the round's margin")
    seed = int(hashlib.sha256(str(round_info.get("round", "lab")).encode()).hexdigest()[:8], 16)
    problems, blocking, rerun, accepted = [], [], {}, []
    if round_info.get("meta_digest") and round_info["meta_digest"] != meta_digest(root, round_info.get("round")):
        problems.append("The meta layer changed after prepare; this round cannot be judged")
    if baseline.get("ungraded_tasks") or candidate.get("ungraded_tasks"):
        problems.append("Some tasks are ungraded")
    keys, pairs = [], []
    base_s, cand_s = baseline["scenarios"], candidate["scenarios"]
    for key in sorted(set(base_s) | set(cand_s)):
        b = base_s.get(key, {}).get("with_skill")
        c = cand_s.get(key, {}).get("with_skill")
        if not b or not c:
            problems.append(f"{key}: missing on one side")
            continue
        if b["runs"] < min_runs or c["runs"] < min_runs:
            problems.append(f"{key}: fewer than {min_runs} graded runs")
        keys.append(key)
        pairs.append((b, c))
    if not pairs:
        problems.append("No scenario to compare")
    cases, interval, p_better, wins, losses = {}, None, None, 0, 0
    if pairs:
        interval, p_better, p_worse = posterior(pairs, draws, seed)
        for key, (b, c), pw in zip(keys, pairs, p_worse):
            delta = round(c["pass_rate"] - b["pass_rate"], 3)
            wins, losses = wins + (delta > 0), losses + (delta < 0)
            protected = key.split("/", 1)[0] in PROTECTED_SUITES
            at_max = min(b["runs"], c["runs"]) >= max_runs
            status = "ok"
            if delta < 0:
                if pw >= CLEAR:
                    status = "clear-regression"
                    blocking.append(f"{key}: pass rate fell from {b['pass_rate']} to {c['pass_rate']} "
                                    f"(P(worse) = {pw:.2f})")
                elif not at_max:
                    status = "close-regression"
                    rerun[key] = min(max_runs, 2 * max(b["runs"], c["runs"]))
                elif protected:
                    status = "protected-regression"
                    blocking.append(f"{key}: protected scenario still lower after {max_runs} runs")
                else:
                    status = "accepted-close-regression"
                    accepted.append(key)
            cases[key] = {"baseline": b["pass_rate"], "candidate": c["pass_rate"], "delta": delta,
                          "runs": [b["runs"], c["runs"]], "p_worse": round(pw, 3),
                          "protected": protected, "status": status}
        threshold = 0.0 if mode == "improve" else -margin
        shown = interval[0] > threshold
        if not shown:
            if mode == "improve":
                candidates = {k: v for k, v in cases.items() if v["delta"] != 0}
            else:
                candidates = cases
            more = {k: min(max_runs, 2 * max(v["runs"])) for k, v in candidates.items()
                    if min(v["runs"]) < max_runs}
            if more:
                rerun.update({k: max(rerun.get(k, 0), n) for k, n in more.items()})
            else:
                blocking.append("Improvement not shown: the interval's lower end is not above zero"
                                if mode == "improve" else
                                f"Non-inferiority not shown: the interval's lower end is below -{margin}")
    if mode == "ablation":
        text = round_info.get("text") or {}
        if not text.get("candidate_words", 0) < text.get("baseline_words", 0):
            blocking.append("An ablation must reduce the skill text")
    mean_b = round(sum(v["baseline"] for v in cases.values()) / len(cases), 4) if cases else None
    mean_c = round(sum(v["candidate"] for v in cases.values()) / len(cases), 4) if cases else None
    verdict = ("incomplete" if problems else "rejected" if blocking else
               "needs-more-runs" if rerun else "eligible")
    text = round_info.get("text") or {}
    measurements = ({"mean-pass-rate": {"baseline": mean_b, "candidate": mean_c}} if mode == "improve" else
                    {"skill-words": {"baseline": text.get("baseline_words"),
                                     "candidate": text.get("candidate_words")}})
    return {
        "verdict": verdict, "eligible": verdict == "eligible", "problems": problems + blocking,
        "rerun": rerun, "mode": mode,
        "round": {k: round_info.get(k) for k in ("round", "scope", "suites", "targets", "mode", "margin",
                                                 "controls_ref", "baseline_ref", "candidate_ref")},
        "mean_pass_rate": {"baseline": mean_b, "candidate": mean_c},
        "statistics": {
            "method": ("paired Jeffreys-posterior Monte Carlo, Beta(passed+1/2, failed+1/2) per side and "
                       f"scenario, {draws} draws, fixed seed"),
            "mean_delta": round(mean_c - mean_b, 4) if cases else None,
            "interval95": interval, "p_mean_improves": p_better, "margin": margin,
            "sign_test": {"wins": wins, "losses": losses, "ties": len(cases) - wins - losses,
                          "p_two_sided": round(sign_test(wins, losses), 4)},
        },
        "scenarios": cases, "accepted_close_regressions": accepted,
        "scenarios_compared": len(cases), "improved": wins, "regressed": losses,
        "optimizer_fields": {
            "cases": {k: {"passed": v["status"] in ("ok", "accepted-close-regression")} for k, v in cases.items()},
            "strengths": {"integrity-preserved": {"preserved": all(v["delta"] >= 0 for v in cases.values()
                                                                   if v["protected"])}},
            "measurements": measurements,
        },
        "note": ("Add artifact hashes, the independent review and cost evidence before "
                 "optimize_workflow.py validate; publication needs the owner's approval."),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    a = sub.add_parser("aggregate")
    a.add_argument("events", nargs="+", help="events.jsonl files or project directories")
    a.add_argument("--min-projects", type=int, default=2)
    s = sub.add_parser("select")
    s.add_argument("--target", action="append", required=True,
                   help="a skill, or a file or directory inside skills/, that the round may change")
    s.add_argument("--suite", action="append")
    s.add_argument("--ref", default="WORKTREE")
    p = sub.add_parser("prepare")
    p.add_argument("--round", required=True)
    p.add_argument("--baseline-ref", required=True)
    p.add_argument("--candidate-ref", required=True, help="git ref, or WORKTREE")
    p.add_argument("--controls-ref", help="commit that froze the round (default: last commit of its controls)")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--runs", type=int, default=3)
    p.add_argument("--suite", action="append")
    p.add_argument("--scope", choices=("full", "targeted"), default="full")
    p.add_argument("--target", action="append", help="what a targeted round may change (skill or path)")
    p.add_argument("--mode", choices=("improve", "ablation"), default="improve")
    p.add_argument("--margin", type=float, help=f"ablation non-inferiority margin (default and maximum {MAX_MARGIN})")
    c = sub.add_parser("compare")
    c.add_argument("--baseline", type=Path, required=True, help="behavior_eval summarize output (JSON)")
    c.add_argument("--candidate", type=Path, required=True)
    c.add_argument("--round", type=Path, help="round.json written by prepare")
    c.add_argument("--min-runs", type=int, default=3)
    c.add_argument("--max-runs", type=int, default=12)
    c.add_argument("--output", type=Path)
    e = sub.add_parser("extend")
    e.add_argument("--out", type=Path, required=True, help="the prepared round directory")
    e.add_argument("--comparison", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "aggregate":
            events, problems = read_events(args.events)
            result = dict(aggregate(events, args.min_projects), input_problems=problems)
        elif args.command == "select":
            result = select(args.target, set(args.suite) if args.suite else None, args.ref)
        elif args.command == "prepare":
            if args.runs < 3:
                parser.error("--runs must be at least 3")
            result = prepare(args.round, args.baseline_ref, args.candidate_ref, args.out, args.runs,
                             set(args.suite) if args.suite else None, scope=args.scope,
                             targets=args.target, mode=args.mode, margin=args.margin,
                             controls_ref=args.controls_ref)
        elif args.command == "extend":
            result = extend(args.out, json.loads(args.comparison.read_text(encoding="utf-8")).get("rerun") or {})
        else:
            round_info = json.loads(args.round.read_text(encoding="utf-8")) if args.round else None
            result = compare(json.loads(args.baseline.read_text(encoding="utf-8")),
                             json.loads(args.candidate.read_text(encoding="utf-8")),
                             args.min_runs, round_info=round_info, max_runs=args.max_runs)
            if args.output:
                args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", None)
        print(json.dumps({"error": str(exc) + (f": {detail.strip()}" if detail else "")}))
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if args.command != "compare" or result["eligible"] else 1


if __name__ == "__main__":
    sys.exit(main())
