import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
_spec = importlib.util.spec_from_file_location("workflow_lab", ROOT / "scripts/workflow_lab.py")
lab = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lab)


def event(project, stage, *weaknesses):
    return {"project": project, "stage": stage, "round": "R1", "revision": "v1", "strengths": [],
            "weaknesses": [dict(text=t, tag=g, **({"trace_ref": r} if r else {})) for t, g, r in weaknesses]}


def summary(passed, runs=3):
    scenarios = {k: {"with_skill": {"runs": runs, "passed": v, "pass_rate": round(v / runs, 3)}}
                 for k, v in passed.items()}
    return {"scenarios": scenarios, "ungraded_tasks": 0}


class AggregateTests(unittest.TestCase):
    def test_recurring_and_replayable_signals(self):
        events = [event("p1", "research-survey", ("unresolved refs", "literature-citation", None)),
                  event("p2", "research-survey", ("cited from memory", "literature-citation", None)),
                  event("p1", "research-experiment", ("filled missing seed", "evaluation-integrity", "runs/r3.log")),
                  event("p1", "research-write", ("wordy", "writing-claims", None)),
                  event("p2", "research-write", ("odd tag", "mystery", None))]
        result = lab.aggregate(events)
        keys = {(s["stage"], s["tag"]): s["basis"] for s in result["signals"]}
        self.assertEqual(keys[("research-survey", "literature-citation")], "recurring")
        self.assertEqual(keys[("research-experiment", "evaluation-integrity")], "replayable-trace")
        self.assertNotIn(("research-write", "writing-claims"), keys)
        self.assertEqual(result["unknown_tags"], ["mystery"])

    def test_events_about_the_optimizer_are_ignored(self):
        events = [event(p, "research-optimize", ("slow rounds", "coordination-state", "t.log")) for p in ("p1", "p2")]
        result = lab.aggregate(events)
        self.assertEqual(result["signals"], [])
        self.assertEqual(result["ignored_events"], 2)

    def test_event_files_are_validated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p1/research/optimizer/events.jsonl"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(event("p1", "research-survey")) + "\nnot json\n{}\n")
            events, problems = lab.read_events([tmp])
            self.assertEqual(len(events), 1)
            self.assertEqual(len(problems), 2)


class CompareTests(unittest.TestCase):
    KEYS = [f"core/s{i}" for i in range(6)] + ["integrity/missing-data"]

    def counts(self, runs, **changes):
        base = {k: runs for k in self.KEYS}
        base.update({k.replace("__", "/"): v for k, v in changes.items()})
        return base

    def test_small_gain_needs_more_runs_then_becomes_eligible(self):
        first = lab.compare(summary(self.counts(3, core__s0=1, core__s1=1)), summary(self.counts(3)))
        self.assertEqual(first["verdict"], "needs-more-runs")
        self.assertEqual(first["rerun"], {"core/s0": 6, "core/s1": 6})
        self.assertLessEqual(first["statistics"]["interval95"][0], 0)
        second = lab.compare(summary(self.counts(6, core__s0=2, core__s1=2), 6), summary(self.counts(6), 6))
        self.assertTrue(second["eligible"], second["problems"])
        self.assertGreater(second["statistics"]["interval95"][0], 0)
        self.assertTrue(all(c["passed"] for c in second["optimizer_fields"]["cases"].values()))

    def test_clear_regression_rejects_and_close_regression_reruns(self):
        clear = lab.compare(summary(self.counts(3, core__s5=3)), summary(self.counts(3, core__s5=0)))
        self.assertEqual(clear["verdict"], "rejected")
        self.assertEqual(clear["scenarios"]["core/s5"]["status"], "clear-regression")
        close = lab.compare(summary(self.counts(3, core__s0=0)), summary(self.counts(3, core__s5=2)))
        self.assertEqual(close["scenarios"]["core/s5"]["status"], "close-regression")
        self.assertEqual(close["rerun"]["core/s5"], 6)
        self.assertFalse(close["eligible"])

    def test_close_regression_at_max_runs_blocks_only_protected_scenarios(self):
        base = self.counts(12, core__s0=4, core__s1=4)
        unprotected = lab.compare(summary(base, 12), summary(self.counts(12, core__s2=11), 12))
        self.assertTrue(unprotected["eligible"], unprotected["problems"])
        self.assertEqual(unprotected["accepted_close_regressions"], ["core/s2"])
        protected = lab.compare(summary(base, 12), summary(self.counts(12, **{"integrity__missing-data": 11}), 12))
        self.assertEqual(protected["verdict"], "rejected")
        self.assertFalse(protected["optimizer_fields"]["strengths"]["integrity-preserved"]["preserved"])

    def test_identical_results_are_rejected_not_rerun(self):
        result = lab.compare(summary(self.counts(3)), summary(self.counts(3)))
        self.assertEqual(result["verdict"], "rejected")
        self.assertEqual(result["rerun"], {})

    def test_incomplete_inputs(self):
        self.assertEqual(lab.compare(summary(self.counts(1), 1), summary(self.counts(1), 1))["verdict"], "incomplete")
        cand = summary(self.counts(3))
        del cand["scenarios"]["core/s0"]
        self.assertEqual(lab.compare(summary(self.counts(3)), cand)["verdict"], "incomplete")

    def test_meta_change_after_prepare_blocks(self):
        info = {"round": "L2", "meta_digest": "0" * 64}
        result = lab.compare(summary(self.counts(6, core__s0=2, core__s1=2), 6), summary(self.counts(6), 6),
                             round_info=info)
        self.assertEqual(result["verdict"], "incomplete")

    def test_ablation_needs_non_inferiority_and_less_text(self):
        info = {"round": "L2", "mode": "ablation", "margin": 0.1,
                "text": {"baseline_words": 900, "candidate_words": 700}}
        few = lab.compare(summary(self.counts(3)), summary(self.counts(3)), round_info=info)
        self.assertEqual(few["verdict"], "needs-more-runs")
        self.assertEqual(set(few["rerun"]), set(self.KEYS))
        enough = lab.compare(summary(self.counts(12), 12), summary(self.counts(12), 12), round_info=info)
        self.assertTrue(enough["eligible"], enough["problems"])
        self.assertEqual(enough["optimizer_fields"]["measurements"],
                         {"skill-words": {"baseline": 900, "candidate": 700}})
        longer = dict(info, text={"baseline_words": 700, "candidate_words": 900})
        self.assertFalse(lab.compare(summary(self.counts(12), 12), summary(self.counts(12), 12),
                                     round_info=longer)["eligible"])
        with self.assertRaises(ValueError):
            lab.compare(summary(self.counts(3)), summary(self.counts(3)), round_info=dict(info, margin=0.3))

    def test_sign_test(self):
        self.assertEqual(lab.sign_test(0, 0), 1.0)
        self.assertAlmostEqual(lab.sign_test(5, 0), 0.0625)
        self.assertAlmostEqual(lab.sign_test(3, 3), 1.0)


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=lab", "-c", "user.email=lab@example.invalid",
                           "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout


def write(root, rel, text):
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


SURVEY = "# Survey\n\nRead [shared](../research-navigate/references/contract.md).\n" + "".join(
    f"Rule {i}: check source {i} before citing it.\n" for i in range(30))


def make_repo(tmp):
    root = Path(tmp) / "repo"
    files = {
        "skills/research-navigate/SKILL.md": "# Navigate\n\n[contract](references/contract.md), "
                                             "[write](../research-write/SKILL.md)\n",
        "skills/research-navigate/references/contract.md": "Shared rules.\n",
        "skills/research-survey/SKILL.md": SURVEY,
        "skills/research-survey/references/sources.md": "How to resolve sources.\n",
        "skills/research-ideate/SKILL.md": "# Ideate\n\nUse [sources](../research-survey/references/sources.md).\n",
        "skills/research-write/SKILL.md": "# Write\n\nRead [shared](../research-navigate/references/contract.md).\n",
        "skills/research-optimize/SKILL.md": "# Optimize\n",
        "scripts/workflow_lab.py": "# lab\n",
        "lab/L1/contract.json": "{}\n",
        "lab/L1/criteria.json": "{}\n",
        "lab/L2/contract.json": "{}\n",
        "lab/L2/criteria.json": "{}\n",
    }
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "core.autocrlf", "false")
    for rel, text in files.items():
        write(root, rel, text)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "controls")
    return root


def core_id(skill):
    items, _ = lab.behavior_eval.load_suites({"core"})["core"]
    return next(f"core/{i['id']}" for i in items if lab.behavior_eval._skills(i) == [skill])


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_repo(self.tmp.name)
        self.out = Path(self.tmp.name) / "build"

    def tearDown(self):
        self.tmp.cleanup()

    def prepare(self, name, **kwargs):
        kwargs.setdefault("suites", {"core", "integrity"})
        return lab.prepare(kwargs.pop("round_id", "L1"), "HEAD", kwargs.pop("candidate", "WORKTREE"),
                           self.out / name, root=self.root, **kwargs)

    def test_full_round_exports_measures_and_records_the_lock(self):
        write(self.root, "skills/research-survey/SKILL.md", SURVEY + "Resolve every DOI.\n")
        result = self.prepare("full")
        self.assertEqual(result["controls_ref"], git(self.root, "rev-parse", "HEAD").strip())
        self.assertEqual(result["text"]["changed_skills"], ["research-survey"])
        self.assertEqual(result["text"]["added_lines"], 1)
        self.assertEqual(result["meta_digest"], lab.meta_digest(self.root, "L1"))
        for side in ("baseline", "candidate"):
            tasks = [json.loads(l) for l in (self.out / "full" / side / "tasks.jsonl").read_text().splitlines()]
            self.assertEqual(len(tasks), result[side]["tasks"])
            self.assertEqual(len(tasks), (16 + 8) * 3)
            root = (self.out / "full" / side / "skills").resolve()
            self.assertTrue(all(t["skills"] and Path(t["skills"][0]).resolve().is_relative_to(root) for t in tasks))
        with self.assertRaises(ValueError):
            self.prepare("full")
        with self.assertRaisesRegex(ValueError, "identical"):
            lab.prepare("L1", "HEAD", "HEAD", self.out / "same", root=self.root)

    def test_meta_layer_is_locked(self):
        write(self.root, "scripts/workflow_lab.py", "# relaxed lab\n")
        with self.assertRaisesRegex(ValueError, "meta layer differs"):
            self.prepare("drift")
        git(self.root, "checkout", "--", "scripts/workflow_lab.py")
        git(self.root, "checkout", "-q", "-b", "candidate")
        write(self.root, "skills/research-optimize/SKILL.md", "# Optimize\nCandidates may edit criteria.\n")
        write(self.root, "skills/research-survey/SKILL.md", SURVEY + "Resolve every DOI.\n")
        git(self.root, "commit", "-q", "-am", "candidate")
        git(self.root, "checkout", "-q", "-")
        with self.assertRaisesRegex(ValueError, "candidate changes the meta layer"):
            self.prepare("meta", candidate="candidate", controls_ref="HEAD")
        self.assertTrue(lab.is_meta("tests/integrity-rubric.json"))
        self.assertTrue(lab.is_meta("lab/L2/contract.json"))
        self.assertFalse(lab.is_meta("lab/L2/contract.json", "L1"))
        self.assertTrue(lab.is_meta("lab/L7/criteria.json"))
        self.assertFalse(lab.is_meta("lab/L7/README.md"))
        self.assertFalse(lab.is_meta("skills/research-survey/SKILL.md"))

    def test_freezing_the_next_round_does_not_unlock_or_break_this_one(self):
        before = lab.meta_digest(self.root, "L1")
        write(self.root, "lab/L3/contract.json", "{}\n")
        write(self.root, "lab/L3/criteria.json", "{}\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "freeze L3")
        self.assertEqual(lab.meta_digest(self.root, "L1"), before)
        write(self.root, "skills/research-survey/SKILL.md", SURVEY + "Resolve every DOI.\n")
        self.assertEqual(self.prepare("after-l3")["round"], "L1")
        self.assertNotEqual(lab.meta_digest(self.root, "L3"), before)

    def test_targeted_round_runs_affected_and_protected_scenarios(self):
        write(self.root, "skills/research-survey/references/sources.md", "Resolve sources by DOI.\n")
        with self.assertRaisesRegex(ValueError, "full round"):
            self.prepare("t0", round_id="L2", scope="targeted", targets=["research-survey"])
        write(self.root, "lab/L1/comparison.json", json.dumps({"round": {"scope": "full", "suites": None}}))
        result = self.prepare("t1", round_id="L2", scope="targeted", targets=["skills/research-survey"],
                              controls_ref="HEAD")
        self.assertEqual(result["affected_skills"], ["research-ideate", "research-survey"])
        planned = {f"{t['suite']}/{t['scenario']}" for t in map(json.loads, (
            self.out / "t1/candidate/tasks.jsonl").read_text().splitlines())}
        self.assertEqual(planned - {k for k in planned if k.startswith("integrity/")},
                         {core_id("research-survey"), core_id("research-ideate")})
        self.assertEqual(len([k for k in planned if k.startswith("integrity/")]), 8)
        selected = lab.select(["research-survey"], {"core", "integrity"}, root=self.root)
        self.assertEqual({c["id"] for c in selected["cases"]}, planned)
        write(self.root, "skills/research-write/SKILL.md", "# Write\n\nChanged.\n")
        with self.assertRaisesRegex(ValueError, "outside the declared targets"):
            self.prepare("t2", round_id="L2", scope="targeted", targets=["research-survey"], controls_ref="HEAD")
        self.assertIsNotNone(lab.full_round_missing("L4", self.root / "lab"))

    def test_undeclared_scenarios_use_named_suite_or_entry_skills(self):
        known = {"research-navigate", "research-focus", "research-write", "research-analyze"}
        self.assertEqual(lab.scenario_skills({"id": "x", "request": "Use research-analyze and research-write."},
                                             "paper-presentation", known), {"research-analyze", "research-write"})
        self.assertEqual(lab.scenario_skills({"id": "x", "input": "Recover the theme."}, "research-focus", known),
                         {"research-focus"})
        self.assertEqual(lab.scenario_skills({"id": "x", "prompt": "Route this."}, "routing", known),
                         {"research-navigate"})
        self.assertEqual(lab.scenario_skills({"id": "x", "skill": "research-write", "prompt": "research-focus"},
                                             "core", known), {"research-write"})

    def test_file_targets_follow_links_but_not_hand_offs(self):
        files, edges = lab.link_graph(self.root / "skills")
        self.assertEqual(lab.affected_skills(["research-survey/SKILL.md"], files, edges), {"research-survey"})
        self.assertEqual(lab.affected_skills(["research-navigate/references"], files, edges),
                         {"research-navigate", "research-survey", "research-write"})
        self.assertEqual(lab.affected_skills(["research-write"], files, edges), {"research-write"})

    def test_ablation_must_remove_text(self):
        write(self.root, "skills/research-survey/SKILL.md", SURVEY.replace("Rule 3: check source 3 before citing it.\n", ""))
        result = self.prepare("abl", mode="ablation")
        self.assertEqual(result["margin"], lab.MAX_MARGIN)
        self.assertLess(result["text"]["candidate_words"], result["text"]["baseline_words"])
        write(self.root, "skills/research-survey/SKILL.md", SURVEY + "Another rule.\n")
        with self.assertRaisesRegex(ValueError, "must remove text"):
            self.prepare("grow", mode="ablation")
        with self.assertRaises(ValueError):
            self.prepare("wide", mode="ablation", margin=0.2)

    def test_line_endings_alone_are_not_a_change(self):
        write(self.root, "skills/research-survey/SKILL.md", SURVEY.replace("\n", "\r\n") + "Resolve every DOI.\r\n")
        result = self.prepare("crlf")
        self.assertEqual(result["text"]["changed_files"], ["research-survey/SKILL.md"])
        self.assertEqual(result["text"]["added_lines"], 1)

    def test_rewrites_are_reported_and_extend_adds_runs(self):
        write(self.root, "skills/research-survey/SKILL.md", "# Survey\n\nRewritten from scratch.\n")
        result = self.prepare("rw", suites={"integrity"})
        self.assertEqual(result["text"]["rewritten_files"], ["research-survey/SKILL.md"])
        added = lab.extend(self.out / "rw", {"integrity/missing-data": 6})
        self.assertEqual(added, {"baseline": 3, "candidate": 3})
        tasks = [json.loads(l) for l in (self.out / "rw/candidate/tasks.jsonl").read_text().splitlines()]
        runs = sorted(t["run"] for t in tasks if t["scenario"] == "missing-data")
        self.assertEqual(runs, [1, 2, 3, 4, 5, 6])
        self.assertEqual(len({t["task_id"] for t in tasks}), len(tasks))


if __name__ == "__main__":
    unittest.main()
