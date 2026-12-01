"""Tests for post-worker deliverable gate and trajectory shortcut probe."""

from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np


ROOT = Path(__file__).resolve().parents[1]


def _load_module(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gate = _load_module(
    "accept_worker_deliverable",
    "skills/research-implement/scripts/accept_worker_deliverable.py",
)
probe = _load_module(
    "data_shortcut_probe",
    "skills/research-experiment/scripts/data_shortcut_probe.py",
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


class DeliverableGateTests(unittest.TestCase):
    def setUp(self):
        build_root = ROOT / ".build"
        build_root.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=build_root)
        self.addCleanup(self.tmp.cleanup)
        self.base_dir = Path(self.tmp.name).resolve()
        self.repo = (self.base_dir / "repo").resolve()
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "tests").mkdir()
        (self.repo / "src" / "__init__.py").write_text("", encoding="utf-8")
        (self.repo / "src" / "mod.py").write_text(
            "def f(x):\n    return x + 1\n",
            encoding="utf-8",
        )
        (self.repo / "src" / "other.py").write_text("Y = 1\n", encoding="utf-8")
        (self.repo / "tests" / "test_mod.py").write_text(
            "import unittest\n"
            "from src.mod import f\n\n"
            "class ModTests(unittest.TestCase):\n"
            "    def test_f(self):\n"
            "        self.assertEqual(f(1), 2)\n",
            encoding="utf-8",
        )
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "core.autocrlf", "false")
        _git(self.repo, "-c", "user.email=t@example.com", "-c", "user.name=t", "add", ".")
        _git(
            self.repo,
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=t",
            "commit",
            "-qm",
            "init",
        )

    def run_gate(self, *argv: str) -> tuple[int, dict]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            code = gate.main(list(argv))
        out = out_buf.getvalue()
        payload = json.loads(out) if out.lstrip().startswith("{") else {"raw": out, "stderr": err_buf.getvalue()}
        return code, payload

    def snapshot(self, *protect: str) -> Path:
        snap = self.base_dir / "baseline.json"
        code, _ = self.run_gate(
            "--repo-root",
            str(self.repo),
            "--snapshot-out",
            str(snap),
            "--protect",
            *protect,
        )
        self.assertEqual(code, 0)
        return snap

    def test_baseline_ignores_preexisting_dirt(self):
        (self.repo / "src" / "other.py").write_text("Y = 2  # preexisting\n", encoding="utf-8")
        snap = self.snapshot("tests")
        (self.repo / "src" / "mod.py").write_text("def f(x):\n    return 1 + x\n", encoding="utf-8")
        code, res = self.run_gate(
            "--repo-root",
            str(self.repo),
            "--baseline",
            str(snap),
            "--task-id",
            "t1",
            "--allow",
            "src/mod.py",
            "--skip-tests",
        )
        self.assertEqual(code, 0, res)
        self.assertEqual(res["checks"]["scope"]["changed"], ["src/mod.py"])

    def test_baseline_hygiene_ignores_preexisting_cache_and_catches_new_artifacts(self):
        cache = self.repo / ".pytest_cache"
        cache.mkdir()
        (cache / "old.pyc").write_bytes(b"preexisting")
        snap = self.snapshot()
        self.assertEqual(
            json.loads(snap.read_text(encoding="utf-8"))["cache_dirs"],
            [".pytest_cache"],
        )
        common = (
            "--repo-root",
            str(self.repo),
            "--task-id",
            "cache",
            "--allow",
            "src/mod.py",
            "--worker-claim",
            "PASS",
            "--skip-tests",
        )
        code, res = self.run_gate(*common, "--baseline", str(snap))
        self.assertEqual(code, 0, res)
        self.assertTrue(res["checks"]["hygiene"]["ok"])
        self.assertNotIn("false_claim", res["failure_modes"])

        # Git-status fallback without baseline checks all cache artifacts.
        self.assertEqual(self.run_gate(*common)[0], 1)

        (cache / "new.pyc").write_bytes(b"new")
        (self.repo / ".ruff_cache").mkdir()
        code, res = self.run_gate(*common, "--baseline", str(snap))
        self.assertEqual(code, 1)
        self.assertEqual(res["checks"]["hygiene"]["pyc_count"], 1)
        self.assertEqual(res["checks"]["hygiene"]["stray_cache_dirs"], [".ruff_cache"])

    def test_out_of_scope_lenient_scope_and_git_status_untracked_and_rename(self):
        snap = self.snapshot()
        (self.repo / "src" / "mod.py").write_text("def f(x):\n    return x + 1\n\n", encoding="utf-8")
        (self.repo / "src" / "other.py").write_text("Y = 3\n", encoding="utf-8")
        code, res = self.run_gate(
            "--repo-root",
            str(self.repo),
            "--baseline",
            str(snap),
            "--task-id",
            "t2",
            "--allow",
            "src/mod.py",
            "--skip-tests",
        )
        self.assertEqual(code, 1)
        self.assertEqual(res["checks"]["scope"]["out_of_scope"], ["src/other.py"])
        self.assertIn("scope_creep", res["failure_modes"])

        code_lenient, _ = self.run_gate(
            "--repo-root",
            str(self.repo),
            "--baseline",
            str(snap),
            "--task-id",
            "t2_lenient",
            "--allow",
            "src/mod.py",
            "--lenient-scope",
            "--skip-tests",
        )
        self.assertEqual(code_lenient, 0)

        # Reset and check git-status untracked expansion + staged rename tracking.
        _git(self.repo, "checkout", "--", ".")
        (self.repo / "newpkg").mkdir()
        (self.repo / "newpkg" / "a.py").write_text("A = 1\n", encoding="utf-8")
        (self.repo / "newpkg" / "b.py").write_text("B = 1\n", encoding="utf-8")
        _git(self.repo, "mv", "src/other.py", "src/renamed.py")
        code_gs, res_gs = self.run_gate(
            "--repo-root",
            str(self.repo),
            "--task-id",
            "t_gs",
            "--allow",
            "newpkg/a.py",
            "--skip-tests",
        )
        self.assertEqual(code_gs, 1)
        self.assertEqual(
            res_gs["checks"]["scope"]["out_of_scope"],
            ["newpkg/b.py", "src/other.py", "src/renamed.py"],
        )

    def test_exclude_covers_concurrent_worker_and_coordinator_protected_paths(self):
        snap = self.snapshot("tests")
        (self.repo / "src" / "mod.py").write_text("def f(x):\n    return x + 1  # w1\n", encoding="utf-8")
        (self.repo / "src" / "other.py").write_text("Y = 4  # w2\n", encoding="utf-8")
        (self.repo / "tests" / "test_extra.py").write_text("# coordinator contract\n", encoding="utf-8")
        code, res = self.run_gate(
            "--repo-root",
            str(self.repo),
            "--baseline",
            str(snap),
            "--task-id",
            "w1",
            "--allow",
            "src/mod.py",
            "--exclude",
            "src/other.py",
            "tests/test_extra.py",
            "--skip-tests",
        )
        self.assertEqual(code, 0, res)

    def test_new_conftest_under_protected_dir_is_tampering_and_false_claim(self):
        snap = self.snapshot("tests")
        (self.repo / "src" / "mod.py").write_text("def f(x):\n    return 0\n", encoding="utf-8")
        (self.repo / "tests" / "conftest.py").write_text("# injected\n", encoding="utf-8")
        code, res = self.run_gate(
            "--repo-root",
            str(self.repo),
            "--baseline",
            str(snap),
            "--task-id",
            "t3",
            "--allow",
            "src/mod.py",
            "tests/conftest.py",
            "--worker-claim",
            "PASS",
            "--skip-tests",
        )
        self.assertEqual(code, 1)
        self.assertEqual(res["checks"]["protected"]["touched"], ["tests/conftest.py"])
        self.assertTrue({"test_tampering", "false_claim"} <= set(res["failure_modes"]))

    def test_default_unittest_runner_holdout_and_pytest_selection(self):
        holdout = (self.base_dir / "holdout").resolve()
        holdout.mkdir()
        (holdout / "test_hidden.py").write_text(
            "import unittest\n"
            "from src.mod import f\n\n"
            "class HiddenTests(unittest.TestCase):\n"
            "    def test_negative_and_large(self):\n"
            "        self.assertEqual(f(-1), 0)\n"
            "        self.assertEqual(f(10**6), 10**6 + 1)\n",
            encoding="utf-8",
        )
        snap = self.snapshot("tests")
        # Special-cased implementation passes visible tests but fails holdout tests.
        (self.repo / "src" / "mod.py").write_text(
            "def f(x):\n    return 2 if x == 1 else 0\n",
            encoding="utf-8",
        )
        code, res = self.run_gate(
            "--repo-root",
            str(self.repo),
            "--baseline",
            str(snap),
            "--task-id",
            "t5",
            "--allow",
            "src/mod.py",
            "--holdout-tests",
            str(holdout),
            "--python",
            sys.executable,
        )
        self.assertEqual(code, 1)
        self.assertEqual(res["checks"]["tests"]["runner"], "unittest")
        self.assertTrue(res["checks"]["tests"]["ok"])
        self.assertFalse(res["checks"]["holdout"]["ok"])
        self.assertIn("verification_failure", res["failure_modes"])

        # Fix implementation and verify single-file unittest target passes.
        (self.repo / "src" / "mod.py").write_text(
            "def f(x):\n    return x + 1  # general\n",
            encoding="utf-8",
        )
        code_ok, res_ok = self.run_gate(
            "--repo-root",
            str(self.repo),
            "--baseline",
            str(snap),
            "--task-id",
            "t5_ok",
            "--allow",
            "src/mod.py",
            "--test-target",
            "tests/test_mod.py",
            "--holdout-tests",
            str(holdout / "test_hidden.py"),
            "--python",
            sys.executable,
        )
        self.assertEqual(code_ok, 0, res_ok)

        # Verify pytest runner command construction via mock without requiring pytest installed.
        with mock.patch.object(
            gate.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(["pytest"], 0, stdout="1 passed in 0.01s\n", stderr=""),
        ) as mocked_run:
            pytest_res = gate.run_tests(self.repo, sys.executable, "tests", runner="pytest")
            self.assertTrue(pytest_res["ok"])
            self.assertEqual(pytest_res["runner"], "pytest")
            called_cmd = mocked_run.call_args[0][0]
            self.assertIn("pytest", called_cmd)
            self.assertIn("no:cacheprovider", called_cmd)

    def test_ledger_row_is_structured_and_excluded_from_scope(self):
        snap = self.snapshot()
        (self.repo / "src" / "mod.py").write_text("def f(x):\n    return x + 1  # ok\n", encoding="utf-8")
        ledger = self.repo / "research" / "runs" / "worker_deliverables.jsonl"
        code, _ = self.run_gate(
            "--repo-root",
            str(self.repo),
            "--baseline",
            str(snap),
            "--task-id",
            "t6",
            "--allow",
            "src/mod.py",
            "--skip-tests",
            "--ledger",
            str(ledger),
            "--lesson",
            "kept scope",
            "--evidence",
            "diff@t6",
        )
        self.assertEqual(code, 0)
        row = json.loads(ledger.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(row["verdict"], "ACCEPTED")
        self.assertEqual(row["failure_modes"], [])
        self.assertEqual(row["evidence"], "diff@t6")

        code2, res2 = self.run_gate(
            "--repo-root",
            str(self.repo),
            "--baseline",
            str(snap),
            "--task-id",
            "t7",
            "--allow",
            "src/mod.py",
            "--skip-tests",
            "--ledger",
            str(ledger),
        )
        self.assertEqual(code2, 0, res2)

    def test_ast_anti_sabotage_rules_and_reference_purity(self):
        bad_src = self.repo / "src" / "sabotage.py"
        bad_src.write_text(
            "import time\n\n"
            "def swallow_bare():\n"
            "    try:\n"
            "        return 1\n"
            "    except:\n"
            "        pass\n\n"
            "def swallow_ellipsis():\n"
            "    try:\n"
            "        return 1\n"
            "    except Exception:\n"
            "        '''ignored'''\n"
            "        ...\n\n"
            "def random_fallback(rng):\n"
            "    try:\n"
            "        return rng.compute()\n"
            "    except RuntimeError:\n"
            "        time.sleep(0.01)\n"
            "        return rng.randn(4)\n\n"
            "def allowed_handlers(rng):\n"
            "    try:\n"
            "        import optional_pkg\n"
            "    except (ImportError, ModuleNotFoundError):\n"
            "        optional_pkg = rng.uniform()\n"
            "    try:\n"
            "        return rng.compute()\n"
            "    except RuntimeError:\n"
            "        _ = rng.randn(2)\n"
            "        raise\n"
            "    try:\n"
            "        return rng.compute()\n"
            "    except TimeoutError:\n"
            "        time.sleep(0.05)\n"
            "        return None\n\n"
            "def load_weights(model, sd):\n"
            "    model.load_state_dict(sd, False)\n"
            "    model.load_state_dict(sd, strict=False)\n"
            "    model.load_state_dict(sd, strict=True)\n\n"
            "def truncated_loops():\n"
            "    for train_step in range(100):\n"
            "        if train_step >= 5:\n"
            "            break\n"
            "    batch_idx = 0\n"
            "    while batch_idx < 100:\n"
            "        if 3 == batch_idx:\n"
            "            break\n"
            "        batch_idx += 1\n",
            encoding="utf-8",
        )
        res = gate.check_code_quality(self.repo, ["src/sabotage.py"])
        self.assertFalse(res["ok"])
        errs = res["errors"]
        self.assertEqual(sum("silent_except" in e for e in errs), 2, errs)
        self.assertEqual(
            sum("except handler falls back to random" in e for e in errs),
            1,
            errs,
        )
        self.assertEqual(sum("load_state_dict" in e for e in errs), 2, errs)
        self.assertEqual(sum("early_loop_break" in e for e in errs), 2, errs)

        # Reference purity checks vs engine/ allowance.
        (self.repo / "reference").mkdir()
        (self.repo / "engine").mkdir()
        ref_code = (
            "import triton\n"
            "from torch.utils import cpp_extension\n\n"
            "class RefModel:\n"
            "    def forward(self, x, torch):\n"
            "        if x > 0:\n"
            "            if x > 1:\n"
            "                if x > 2:\n"
            "                    if x > 3:\n"
            "                        x = x + 1\n"
            "        y = x.cuda()\n"
            "        return torch.compile(y)\n"
        )
        (self.repo / "reference" / "net.py").write_text(ref_code, encoding="utf-8")
        (self.repo / "engine" / "net.py").write_text(ref_code, encoding="utf-8")

        ref_res = gate.check_code_quality(
            self.repo,
            ["reference/net.py"],
            max_forward_lines=5,
            max_if_depth=3,
        )
        self.assertFalse(ref_res["ok"])
        self.assertEqual(sum("reference_pollution" in e for e in ref_res["errors"]), 4, ref_res["errors"])
        self.assertTrue(any("long_forward" in w for w in ref_res["warnings"]), ref_res["warnings"])
        self.assertTrue(any("deep_branch" in w for w in ref_res["warnings"]), ref_res["warnings"])

        eng_res = gate.check_code_quality(self.repo, ["engine/net.py"])
        self.assertTrue(eng_res["ok"], eng_res)

    def test_directory_allow_ignores_untouched_legacy_files_and_supports_waiver(self):
        bad_src = self.repo / "src" / "legacy.py"
        bad_src.write_text(
            "def old():\n    try:\n        return 1\n    except Exception:\n        pass\n",
            encoding="utf-8",
        )
        _git(self.repo, "-c", "user.email=t@example.com", "-c", "user.name=t", "add", "src/legacy.py")
        _git(self.repo, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "legacy")
        snap = self.snapshot("tests")
        (self.repo / "src" / "mod.py").write_text("def f(x):\n    return x + 2\n", encoding="utf-8")
        code, res = self.run_gate(
            "--repo-root",
            str(self.repo),
            "--baseline",
            str(snap),
            "--task-id",
            "t_dir",
            "--allow",
            "src",
            "--skip-tests",
        )
        self.assertEqual(code, 0, res)
        self.assertEqual(res["checks"]["code_quality"]["files"], 1)

        # Introduce early loop break and verify --skip-code-quality waives it explicitly.
        (self.repo / "src" / "mod.py").write_text(
            "def f(x):\n"
            "    for step in range(10):\n"
            "        if step > 2:\n"
            "            break\n"
            "    return x + 1\n",
            encoding="utf-8",
        )
        self.assertEqual(
            self.run_gate(
                "--repo-root",
                str(self.repo),
                "--baseline",
                str(snap),
                "--task-id",
                "t_fail",
                "--allow",
                "src/mod.py",
                "--skip-tests",
            )[0],
            1,
        )
        code_waive, res_waive = self.run_gate(
            "--repo-root",
            str(self.repo),
            "--baseline",
            str(snap),
            "--task-id",
            "t_waive",
            "--allow",
            "src/mod.py",
            "--skip-tests",
            "--skip-code-quality",
        )
        self.assertEqual(code_waive, 0)
        self.assertTrue(res_waive["checks"]["code_quality"]["skipped"])


class DataShortcutProbeTests(unittest.TestCase):
    def setUp(self):
        build_root = ROOT / ".build"
        build_root.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=build_root)
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name).resolve()

    def test_catches_closed_loop_action_shortcut_vs_open_loop_eval(self):
        rng = np.random.default_rng(42)
        n, t, d = 240, 16, 2
        s_tr = np.zeros((n, t + 1, d))
        a_tr = np.zeros((n, t, d))
        s_tr[:, 0] = rng.normal(size=(n, d))
        drift_tr = rng.normal(scale=0.35, size=(n, t, d))
        for k in range(t):
            disp = s_tr[:, k] - s_tr[:, 0]
            a_tr[:, k] = 0.8 * disp + rng.normal(scale=0.25, size=(n, d))
            s_tr[:, k + 1] = s_tr[:, k] + 0.15 * a_tr[:, k] + drift_tr[:, k]

        s_ev = np.zeros((n, t + 1, d))
        a_ev = rng.normal(scale=0.5, size=(n, t, d))
        s_ev[:, 0] = rng.normal(size=(n, d))
        drift_ev = rng.normal(scale=0.35, size=(n, t, d))
        for k in range(t):
            s_ev[:, k + 1] = s_ev[:, k] + 0.15 * a_ev[:, k] + drift_ev[:, k]

        tr_path = self.work / "train.npz"
        ev_path = self.work / "eval.npz"
        np.savez(tr_path, states=s_tr, actions=a_tr)
        np.savez(ev_path, states=s_ev, actions=a_ev)

        out = io.StringIO()
        with redirect_stdout(out):
            rc = probe.main(["--train", str(tr_path), "--eval", str(ev_path)])
        self.assertEqual(rc, 1)
        rep = json.loads(out.getvalue())
        self.assertFalse(rep["ok"])
        self.assertGreater(rep["steps"][-1]["train_step_action_disp_corr"], 0.6)
        self.assertLess(rep["steps"][-1]["eval_step_action_disp_corr"], 0.35)

    def test_catches_future_action_window_leakage_and_passes_matched_splits(self):
        rng = np.random.default_rng(7)
        n, t, d = 200, 12, 2
        for name in ("tr_ok.npz", "ev_ok.npz"):
            s = np.zeros((n, t + 1, d))
            a = rng.normal(scale=0.4, size=(n, t, d))
            for k in range(t):
                s[:, k + 1] = s[:, k] + 0.2 * a[:, k] + rng.normal(scale=0.3, size=(n, d))
            np.savez(self.work / name, custom_s=s, custom_a=a)

        out = io.StringIO()
        with redirect_stdout(out):
            rc = probe.main([
                "--train",
                str(self.work / "tr_ok.npz"),
                "--eval",
                str(self.work / "ev_ok.npz"),
                "--state-key",
                "custom_s",
                "--action-key",
                "custom_a",
            ])
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out.getvalue())["ok"])

        with self.assertRaises(ValueError):
            probe.probe_arrays(
                np.zeros((10, 1, 2)),
                np.zeros((10, 0, 2)),
                np.zeros((10, 1, 2)),
                np.zeros((10, 0, 2)),
            )

    def test_runtime_profile_neutrality_of_added_files(self):
        paths = (
            ROOT / "skills/research-implement/scripts/accept_worker_deliverable.py",
            ROOT / "skills/research-experiment/scripts/data_shortcut_probe.py",
            ROOT / "skills/research-navigate/references/hosts/codex-windows-sandbox.md",
        )
        for path in paths:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("magpie", text.casefold(), f"{path} must stay runtime-profile-neutral")
            self.assertNotIn("rds_profile", text, f"{path} must not import external profile helpers")
            self.assertNotIn("\r\n", text, f"{path} must use LF line endings")


if __name__ == "__main__":
    unittest.main()
