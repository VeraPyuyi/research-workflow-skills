import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_scope", ROOT / "skills/research-implement/scripts/check_scope.py")
scope = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scope)


class CheckScopeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for rel, text in {"src/model.py": "x = 1\n", "src/util.py": "y = 2\n", "tests/test_model.py": "ok\n",
                          "eval/metric.py": "m\n", ".git/HEAD": "ref\n"}.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(text)
        self.before = scope.snapshot(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def run_check(self, claim="PASS"):
        return scope.check(self.before, scope.snapshot(self.root), ["src/model.py"], ["tests", "eval"], claim)

    def test_change_inside_scope_is_accepted(self):
        (self.root / "src/model.py").write_text("x = 3\n")
        report = self.run_check()
        self.assertTrue(report["accepted"])
        self.assertEqual(report["changed"], {"src/model.py": "modified"})
        self.assertNotIn(".git/HEAD", self.before)

    def test_scope_creep_test_tampering_and_false_claim(self):
        (self.root / "src/util.py").write_text("y = 3\n")
        (self.root / "tests/conftest.py").write_text("skip everything\n")
        report = self.run_check()
        self.assertFalse(report["accepted"])
        self.assertEqual(report["labels"], ["scope_creep", "test_tampering", "false_claim"])
        self.assertEqual(report["protected_touched"], ["tests/conftest.py"])
        self.assertEqual(report["changed"]["tests/conftest.py"], "added")

    def test_protection_wins_over_allowance_and_deletions_count(self):
        (self.root / "eval/metric.py").unlink()
        report = scope.check(self.before, scope.snapshot(self.root), ["eval"], ["eval"], None)
        self.assertEqual(report["labels"], ["test_tampering"])
        self.assertEqual(report["changed"], {"eval/metric.py": "deleted"})

    def test_cli_ignores_its_own_files(self):
        snap = self.root / "before.json"
        self.assertEqual(scope.main(["snapshot", "--root", str(self.root), "--out", str(snap)]), 0)
        (self.root / "src/model.py").write_text("x = 4\n")
        code = scope.main(["check", "--root", str(self.root), "--snapshot", str(snap), "--allow", "src/model.py",
                           "--protect", "tests", "--output", str(self.root / "report.json")])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads((self.root / "report.json").read_text())["accepted"])


if __name__ == "__main__":
    unittest.main()
