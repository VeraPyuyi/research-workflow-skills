import contextlib
import copy
import io
from datetime import date
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/research-navigate/scripts"
sys.path.insert(0, str(SCRIPTS))


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


props = load("propositions")
records = load("check_records")

NONE = {"relationship": "none", "coverage": "literature.jsonl and two arXiv searches; nothing covers this"}
TREE = {
    "schema_version": 1, "thesis_version": "T1", "root": "P0",
    "nodes": [
        {"id": "P0", "statement": "Weight-tied loops extrapolate without tuning", "kind": "empirical",
         "reuse": NONE},
        {"id": "P1", "statement": "The loop map is contractive", "kind": "theory", "parent": "P0", "route": "R1",
         "tractable": True, "claim_ids": ["C1"],
         "reuse": {"relationship": "direct", "sources": ["lit:smith2020"], "audit_ref": "research/reuse.md#P1"}},
        {"id": "P2", "statement": "Extrapolation holds at 64x on task A", "kind": "empirical", "parent": "P0",
         "route": "R1", "tractable": True, "depends_on": ["P1"], "reuse": NONE},
        {"id": "P3", "statement": "The error bound transfers to the trained model", "kind": "theory",
         "parent": "P0", "route": "R1",
         "reuse": {"relationship": "needs-argument", "sources": ["lit:lee2021"], "audit_ref": "research/reuse.md#P3"}},
        {"id": "P3a", "statement": "The trained Jacobian norm stays below 1", "kind": "empirical", "parent": "P3",
         "route": "R2", "tractable": True, "role": "connection", "reuse": NONE},
        {"id": "P4", "statement": "The effect survives a second architecture", "kind": "empirical",
         "parent": "P0", "route": "R1", "tractable": True},
    ],
    "routes": [
        {"id": "R1", "node": "P0", "status": "active", "falsifier": "no gain beyond 8x on task A",
         "budget": "40 GPU hours", "last_progress": "2026-11-28"},
        {"id": "R2", "node": "P3", "status": "active", "falsifier": "Jacobian norm above 1 on held-out inputs",
         "deadline": "2026-12-20"},
    ],
}
CLAIMS = [{"claim_id": "C1", "status": "supported", "source_ids": ["smith2020"], "run_ids": []}]
LITERATURE = [{"id": "smith2020", "verified": "resolved", "read_depth": "full"},
              {"id": "lee2021", "verified": "resolved", "read_depth": "section"},
              {"id": "kim2022", "verified": "unresolved", "read_depth": "abstract"}]


def run(tree=None, claims=None, literature=None, today=None):
    tree = tree or TREE
    claims = CLAIMS if claims is None else claims
    errors, warnings, index = props.check(tree, claims, LITERATURE if literature is None else literature)
    return errors, warnings, (props.agenda(tree, index, today) if not errors else None)


def node(tree, nid):
    return next(n for n in tree["nodes"] if n["id"] == nid)


class PropositionTreeTests(unittest.TestCase):
    def test_valid_tree_gives_a_prioritized_agenda(self):
        errors, warnings, result = run()
        self.assertEqual(errors, [])
        agenda = result["agenda"]
        self.assertEqual(result["next"]["item"], "reuse_unchecked")
        self.assertEqual(result["next"]["node"], "P4")
        self.assertEqual([e["node"] for e in agenda["ready_leaves"]], ["P3a", "P2"])
        self.assertEqual([e["node"] for e in agenda["contribution_check"]], ["P1"])
        self.assertEqual(result["root_status"], "open")

    def test_status_comes_from_claims_and_parents_need_their_own_claim(self):
        claims = CLAIMS + [{"claim_id": "C3a", "status": "supported", "run_ids": ["r1"]}]
        tree = copy.deepcopy(TREE)
        node(tree, "P3a")["claim_ids"] = ["C3a"]
        _, _, result = run(tree, claims)
        self.assertEqual([e["node"] for e in result["agenda"]["ready_to_compose"]], ["P3"])
        claims.append({"claim_id": "C3", "status": "limited", "run_ids": ["r1"], "source_ids": ["lee2021"]})
        node(tree, "P3")["claim_ids"] = ["C3"]
        _, _, result = run(tree, claims)
        self.assertEqual(result["agenda"]["ready_to_compose"], [])
        index = props.check(tree, claims, LITERATURE)[2]
        self.assertEqual(index["status"]["P3"], "limited")
        self.assertEqual(index["status"]["P0"], "open")

    def test_refuted_child_asks_for_a_resplit_and_retired_routes_keep_results(self):
        claims = CLAIMS + [{"claim_id": "C2", "status": "contradicted", "run_ids": ["r2"]}]
        tree = copy.deepcopy(TREE)
        node(tree, "P2")["claim_ids"] = ["C2"]
        _, _, result = run(tree, claims)
        self.assertEqual(result["next"]["item"], "resplit")
        self.assertEqual(result["agenda"]["resplit"][0]["refuted"], ["P2"])
        tree["routes"][0].update(status="retired", retired_reason="P2 refuted at 64x")
        _, _, result = run(tree, claims)
        self.assertEqual(result["agenda"]["reusable_from_retired"][0]["settled"], ["P1"])
        self.assertEqual([e["node"] for e in result["agenda"]["too_big"]], ["P0"])

    def test_reuse_rules(self):
        cases = {
            "must be resolved": lambda t: node(t, "P1")["reuse"].update(sources=["lit:kim2022"]),
            "needs audit_ref": lambda t: node(t, "P1")["reuse"].pop("audit_ref"),
            "do not cite the reused sources": lambda t: node(t, "P1")["reuse"].update(
                sources=["lit:smith2020", "lit:lee2021"]),
            "role 'connection'": lambda t: node(t, "P3a").pop("role"),
            "what was searched": lambda t: node(t, "P2")["reuse"].pop("coverage"),
            "split before checking reuse": lambda t: node(t, "P3").pop("reuse"),
            "must start with": lambda t: node(t, "P3")["reuse"].update(sources=["smith2020"]),
            "is not in claims.jsonl": lambda t: node(t, "P3")["reuse"].update(sources=["claim:C9"]),
        }
        for expected, mutate in cases.items():
            tree = copy.deepcopy(TREE)
            for n in tree["nodes"]:
                if isinstance(n.get("reuse"), dict):
                    n["reuse"] = dict(n["reuse"])
            mutate(tree)
            with self.subTest(expected=expected):
                errors = run(tree)[0]
                self.assertTrue(any(expected in e for e in errors), errors)

    def test_analogy_cannot_support_and_model_change_needs_a_decision(self):
        tree = copy.deepcopy(TREE)
        node(tree, "P1")["reuse"] = {"relationship": "analogy", "sources": ["lit:smith2020"]}
        self.assertTrue(any("analogy cannot support" in e for e in run(tree)[0]))
        tree = copy.deepcopy(TREE)
        node(tree, "P4")["reuse"] = {"relationship": "model-change", "sources": ["lit:lee2021"]}
        result = run(tree)[2]
        self.assertEqual(result["next"]["item"], "decision_needed")
        node(tree, "P4")["reuse"]["decision_ref"] = "DECISIONS.md#2026-12-01"
        self.assertEqual(run(tree)[2]["agenda"]["decision_needed"], [])

    def test_structure_errors(self):
        tree = copy.deepcopy(TREE)
        node(tree, "P1")["depends_on"] = ["P2"]
        self.assertTrue(any("cycle" in e for e in run(tree)[0]))
        tree = copy.deepcopy(TREE)
        node(tree, "P3")["tractable"] = True
        self.assertTrue(any("may not be split" in e for e in run(tree)[0]))
        tree = copy.deepcopy(TREE)
        tree["routes"][1].pop("falsifier")
        self.assertTrue(any("falsifier" in e for e in run(tree)[0]))
        tree = copy.deepcopy(TREE)
        node(tree, "P2")["route"] = "R2"
        self.assertTrue(any("route on its parent" in e for e in run(tree)[0]))
        self.assertTrue(any("unknown claim" in e for e in run(claims=[])[0]))
        tree = copy.deepcopy(TREE)
        node(tree, "P1")["claim_ids"] = "C1"
        self.assertTrue(any("must be a list" in e for e in run(tree)[0]))

    def test_route_health_and_reanchoring(self):
        result = run(today=date(2026, 12, 21))[2]
        issues = {e["route"]: e["issue"] for e in result["agenda"]["route_health"]}
        self.assertEqual(issues, {"R1": "no progress since 2026-11-28", "R2": "past deadline"})
        tree = copy.deepcopy(TREE)
        tree["thesis_version"] = "T2"
        node(tree, "P2")["anchored"] = "T1"
        self.assertEqual([e["node"] for e in run(tree)[2]["agenda"]["reanchor"]], ["P2"])

    def test_cli_and_records_check(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            base = Path(tmp) / "research"
            (base / "analysis").mkdir(parents=True)
            (base / "propositions.json").write_text(json.dumps(TREE))
            (base / "analysis/claims.jsonl").write_text("".join(json.dumps(c) + "\n" for c in CLAIMS))
            (base / "literature.jsonl").write_text("".join(json.dumps(r) + "\n" for r in LITERATURE))
            self.assertEqual(props.main(["agenda", "--project", tmp, "--today", "2026-12-01"]), 0)
            self.assertFalse(any(p.startswith("propositions:") for p in records.check(tmp, "M1")))
            broken = copy.deepcopy(TREE)
            node(broken, "P3").pop("reuse")
            (base / "propositions.json").write_text(json.dumps(broken))
            self.assertEqual(props.main(["check", "--project", tmp]), 1)
            self.assertTrue(any(p.startswith("propositions:") for p in records.check(tmp, "M1")))
            (Path(tmp) / "plan").mkdir()
            (Path(tmp) / "plan/tree.json").write_text(json.dumps(TREE))
            (base / "STATE.json").write_text(json.dumps({"record_paths": {"propositions": "plan/tree.json"}}))
            self.assertEqual(props.main(["check", "--project", tmp]), 0)


if __name__ == "__main__":
    unittest.main()
