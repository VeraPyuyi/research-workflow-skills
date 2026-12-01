"""Post-worker workspace snapshot diff, AST anti-sabotage gate, and test runner.

Two-step workflow (stdlib only):

1. Before dispatching a worker, snapshot the workspace and lock protected paths:
       python -B skills/research-implement/scripts/accept_worker_deliverable.py \
           --snapshot-out <scratch>/baseline.json --protect tests research/protocol
2. After the worker exits, verify actual workspace changes on the host:
       python -B skills/research-implement/scripts/accept_worker_deliverable.py \
           --baseline <scratch>/baseline.json --task-id T1 --allow src/module.py \
           --protect tests research/protocol --worker-claim PASS \
           --ledger research/runs/worker_deliverables.jsonl

Scope is strict by default: any modified, added, renamed, or deleted path outside
``--allow`` (and not listed in ``--exclude``) rejects the deliverable. With a
baseline snapshot, preexisting uncommitted changes and cache directories are
ignored while any new tampering or cache pollution fails the gate.
"""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tokenize


sys.dont_write_bytecode = True

CACHE_DIR_NAMES = (
    "__pycache__",
    ".hypothesis",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
)
HYGIENE_IGNORED = {".git", "external"}

FAILURE_MODES = (
    "scope_creep",
    "test_tampering",
    "spec_violation",
    "verification_failure",
    "hygiene",
    "false_claim",
    "spec_misread",
    "special_casing",
    "other",
)
CHECK_TO_FAILURE = {
    "scope": "scope_creep",
    "protected": "test_tampering",
    "targets": "spec_violation",
    "code_quality": "spec_violation",
    "tests": "verification_failure",
    "pytest": "verification_failure",
    "holdout": "verification_failure",
    "hygiene": "hygiene",
}

_RANDOM_FALLBACK_FUNCS = frozenset({
    "randn",
    "rand",
    "randn_like",
    "rand_like",
    "randint",
    "randint_like",
    "normal",
    "uniform",
})
_STEP_COUNTER_NAMES = frozenset({
    "step",
    "train_step",
    "global_step",
    "eval_step",
    "batch_idx",
    "batch",
    "iter",
    "it",
    "epoch",
})


def _norm_rel(path_str: str) -> str:
    norm = path_str.replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.rstrip("/")


def _under(path: str, prefixes: list[str]) -> bool:
    return any(path == p or path.startswith(p + "/") for p in prefixes)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.quotePath=false", *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def list_workspace_files(repo_root: Path) -> list[str]:
    """Return tracked plus untracked-but-not-ignored files, one entry per file."""
    proc = _git(repo_root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "git ls-files failed")
    files = {_norm_rel(p) for p in proc.stdout.split("\0") if p}
    return sorted(f for f in files if not any(part in CACHE_DIR_NAMES for part in f.split("/")))


def take_snapshot(repo_root: Path) -> dict[str, str]:
    snap: dict[str, str] = {}
    for rel in list_workspace_files(repo_root):
        path = repo_root / rel
        if path.is_file():
            snap[rel] = _sha256(path)
    return snap


def changed_since(before: dict[str, str], after: dict[str, str]) -> list[str]:
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


def changed_from_git_status(repo_root: Path) -> list[str]:
    """Fallback without a baseline: every dirty path with untracked directories expanded."""
    proc = _git(repo_root, "status", "--porcelain=v1", "-z", "-uall")
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "git status failed")
    entries = proc.stdout.split("\0")
    changed: list[str] = []
    idx = 0
    while idx < len(entries):
        raw = entries[idx]
        idx += 1
        if len(raw) < 4:
            continue
        status, path = raw[:2], raw[3:]
        changed.append(_norm_rel(path))
        if "R" in status or "C" in status:
            if idx < len(entries) and entries[idx]:
                changed.append(_norm_rel(entries[idx]))
            idx += 1
    return sorted(set(changed))


def check_scope(
    changed: list[str],
    allowed: list[str],
    strict: bool,
    mode: str,
    exclude: list[str],
) -> dict:
    out_of_scope = [c for c in changed if not _under(c, allowed) and not _under(c, exclude)]
    return {
        "ok": (not out_of_scope) if strict else True,
        "mode": mode,
        "strict": strict,
        "excluded": exclude,
        "changed_count": len(changed),
        "changed": changed[:50],
        "out_of_scope": out_of_scope[:50],
    }


def check_protected(
    changed: list[str],
    protected: list[str],
    baseline_known: bool,
    exclude: list[str] | None = None,
) -> dict:
    """Reject any add, edit, or delete under a protected path (unless owned via ``exclude``)."""
    if not protected:
        return {"ok": True, "skipped": True}
    touched = [c for c in changed if _under(c, protected) and not _under(c, exclude or [])]
    return {
        "ok": not touched,
        "protected": protected,
        "touched": touched[:50],
        "baseline": baseline_known,
    }


def check_targets(repo_root: Path, allowed: list[str], changed: list[str] | None = None) -> dict:
    missing: list[str] = []
    syntax_errors: list[str] = []
    py_to_check: list[str] = []
    for rel in allowed:
        target = repo_root / rel
        if not target.exists():
            missing.append(rel)
            continue
        if target.is_file() and target.suffix == ".py":
            py_to_check.append(rel)
    for rel in changed or []:
        if (
            rel.endswith(".py")
            and _under(rel, allowed)
            and rel not in py_to_check
            and (repo_root / rel).is_file()
        ):
            py_to_check.append(rel)
    for rel in py_to_check:
        target = repo_root / rel
        try:
            with tokenize.open(target) as stream:
                source = stream.read()
            ast.parse(source, filename=str(target))
        except SyntaxError as exc:
            syntax_errors.append(f"{rel}:{exc.lineno}:{exc.msg}")
        except (UnicodeError, OSError) as exc:
            syntax_errors.append(f"{rel}:0:{exc}")
    return {
        "ok": not missing and not syntax_errors,
        "missing": missing,
        "syntax_errors": syntax_errors,
    }


def hygiene_paths(repo_root: Path) -> tuple[list[str], list[str]]:
    def _keep(path: Path) -> bool:
        return not any(part in HYGIENE_IGNORED for part in path.relative_to(repo_root).parts)

    pycs = sorted(p.relative_to(repo_root).as_posix() for p in repo_root.rglob("*.pyc") if _keep(p))
    caches = sorted(
        p.relative_to(repo_root).as_posix()
        for name in CACHE_DIR_NAMES
        for p in repo_root.rglob(name)
        if p.is_dir() and _keep(p)
    )
    return pycs, caches


def check_hygiene(
    repo_root: Path,
    ignore_cache_dirs: set[str] | None = None,
    ignore_pycs: set[str] | None = None,
) -> dict:
    pycs, caches = hygiene_paths(repo_root)
    if ignore_pycs is not None:
        norm_pycs = {_norm_rel(p) for p in ignore_pycs}
        pycs = [path for path in pycs if path not in norm_pycs]
    if ignore_cache_dirs is not None:
        norm_caches = {_norm_rel(p) for p in ignore_cache_dirs}
        caches = [path for path in caches if path not in norm_caches]
    result: dict = {
        "ok": not pycs and not caches,
        "pyc_count": len(pycs),
        "stray_cache_dirs": caches[:10],
    }
    if ignore_cache_dirs is not None:
        result["preexisting_cache_dirs"] = sorted(_norm_rel(p) for p in ignore_cache_dirs)
    return result


def run_tests(
    repo_root: Path,
    python_exe: str,
    target: str,
    runner: str = "unittest",
) -> dict:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(repo_root) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    if runner == "pytest":
        with tempfile.TemporaryDirectory(prefix="worker_hyp_") as hyp_dir:
            env["HYPOTHESIS_STORAGE_DIRECTORY"] = hyp_dir
            proc = subprocess.run(
                [
                    python_exe,
                    "-E",
                    "-s",
                    "-X",
                    "utf8",
                    "-B",
                    "-m",
                    "pytest",
                    "-p",
                    "no:cacheprovider",
                    "-q",
                    target,
                ],
                cwd=repo_root,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
    elif runner == "unittest":
        cand = Path(target) if Path(target).is_absolute() else (repo_root / target)
        if cand.is_file() and cand.suffix == ".py":
            cmd = [
                python_exe,
                "-E",
                "-s",
                "-X",
                "utf8",
                "-B",
                "-m",
                "unittest",
                "discover",
                "-s",
                str(cand.parent),
                "-p",
                cand.name,
            ]
        else:
            cmd = [
                python_exe,
                "-E",
                "-s",
                "-X",
                "utf8",
                "-B",
                "-m",
                "unittest",
                "discover",
                "-s",
                target,
                "-p",
                "test_*.py",
            ]
        proc = subprocess.run(
            cmd,
            cwd=repo_root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
    else:
        raise ValueError(f"Unsupported test runner: {runner!r}")

    combined = "\n".join(part for part in (proc.stdout.strip(), proc.stderr.strip()) if part)
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "runner": runner,
        "target": target,
        "summary_tail": "\n".join(combined.splitlines()[-4:]),
    }


def run_pytest(repo_root: Path, python_exe: str, target: str) -> dict:
    return run_tests(repo_root, python_exe, target, runner="pytest")


def _max_if_depth(node: ast.AST, depth: int = 0) -> int:
    best = depth
    for child in ast.iter_child_nodes(node):
        best = max(best, _max_if_depth(child, depth + 1 if isinstance(child, ast.If) else depth))
    return best


def _is_int_literal(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, int)
        and not isinstance(node.value, bool)
    )


def _is_step_name(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id.lower() in _STEP_COUNTER_NAMES


def _is_step_cap_compare(test: ast.AST) -> bool:
    if not isinstance(test, ast.Compare) or len(test.ops) != 1 or len(test.comparators) != 1:
        return False
    op, left, right = test.ops[0], test.left, test.comparators[0]
    if isinstance(op, (ast.Gt, ast.GtE, ast.Eq)) and _is_step_name(left) and _is_int_literal(right):
        return True
    if isinstance(op, (ast.Lt, ast.LtE, ast.Eq)) and _is_int_literal(left) and _is_step_name(right):
        return True
    return False


def _is_import_error_handler(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return False
    types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return bool(types) and all(
        isinstance(t, ast.Name) and t.id in ("ImportError", "ModuleNotFoundError")
        for t in types
    )


def _iter_non_sleep_calls(root: ast.AST):
    stack = [root]
    while stack:
        cur = stack.pop()
        if isinstance(cur, ast.Call):
            fn = (
                cur.func.attr
                if isinstance(cur.func, ast.Attribute)
                else (cur.func.id if isinstance(cur.func, ast.Name) else "")
            )
            if fn == "sleep":
                continue
            yield cur, fn
        stack.extend(ast.iter_child_nodes(cur))


def _is_noop_body(stmts: list[ast.stmt]) -> bool:
    rest = stmts
    if (
        len(rest) > 1
        and isinstance(rest[0], ast.Expr)
        and isinstance(rest[0].value, ast.Constant)
        and isinstance(rest[0].value.value, str)
    ):
        rest = rest[1:]
    if len(rest) != 1:
        return False
    stmt = rest[0]
    return isinstance(stmt, ast.Pass) or (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and stmt.value.value is Ellipsis
    )


def check_code_quality(
    repo_root: Path,
    targets: list[str],
    *,
    max_forward_lines: int = 80,
    max_if_depth: int = 3,
) -> dict:
    """Scan Python files for silent excepts, random fallbacks, strict=False, loop caps, and reference/ purity."""
    py_files: list[Path] = []
    seen: set[Path] = set()
    for raw in targets:
        p = Path(raw)
        cand = p if p.is_absolute() else (repo_root / p)
        items = (
            [cand]
            if cand.is_file()
            else (sorted(cand.rglob("*.py")) if cand.is_dir() else [])
        )
        for item in items:
            resolved = item.resolve()
            if "__pycache__" not in resolved.parts and resolved not in seen:
                seen.add(resolved)
                py_files.append(resolved)

    errors: list[str] = []
    warnings: list[str] = []
    for raw in targets:
        p = Path(raw)
        cand = p if p.is_absolute() else (repo_root / p)
        if not cand.exists():
            errors.append(f"missing_target  {raw}: target path does not exist")

    resolved_root = repo_root.resolve()
    for path in py_files:
        try:
            rel = path.relative_to(resolved_root).as_posix()
        except ValueError:
            rel = path.name
        in_ref = any(part.lower() == "reference" for part in path.parts)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        except SyntaxError as exc:
            errors.append(f"syntax  {rel}:{exc.lineno}:{exc.msg}")
            continue

        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                is_broad = node.type is None or (
                    isinstance(node.type, ast.Name)
                    and node.type.id in ("Exception", "BaseException")
                )
                if is_broad and _is_noop_body(node.body):
                    errors.append(
                        f"silent_except  {rel}:{node.lineno}: bare/broad except silently passes"
                    )
                reraises = bool(node.body) and isinstance(node.body[-1], ast.Raise)
                if not _is_import_error_handler(node) and not reraises:
                    for sub, fn in _iter_non_sleep_calls(node):
                        if fn in _RANDOM_FALLBACK_FUNCS:
                            errors.append(
                                f"silent_fallback  {rel}:{sub.lineno}: except handler falls back to random data/init ({fn})"
                            )
                            break

            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "load_state_dict"
            ):
                strict_false = (
                    len(node.args) >= 2
                    and isinstance(node.args[1], ast.Constant)
                    and node.args[1].value is False
                ) or any(
                    kw.arg == "strict"
                    and isinstance(kw.value, ast.Constant)
                    and kw.value.value is False
                    for kw in node.keywords
                )
                if strict_false:
                    errors.append(
                        f"silent_fallback  {rel}:{node.lineno}: load_state_dict(..., strict=False) masks missing/random weights"
                    )

            if isinstance(node, (ast.For, ast.While)):
                for stmt in node.body:
                    if (
                        isinstance(stmt, ast.If)
                        and _is_step_cap_compare(stmt.test)
                        and any(isinstance(b, ast.Break) for b in stmt.body)
                    ):
                        errors.append(
                            f"early_loop_break  {rel}:{stmt.lineno}: hardcoded step cap break truncates training/eval loop"
                        )

            if in_ref:
                if isinstance(node, ast.Import) and any(
                    alias.name.split(".")[0] == "triton" for alias in node.names
                ):
                    errors.append(
                        f"reference_pollution  {rel}:{node.lineno}: triton import belongs in engine/, not reference/"
                    )
                elif isinstance(node, ast.ImportFrom) and (
                    (
                        node.module
                        and (
                            node.module.split(".")[0] == "triton"
                            or "cpp_extension" in node.module
                        )
                    )
                    or any(alias.name == "cpp_extension" for alias in node.names)
                ):
                    mod_label = node.module or "cpp_extension"
                    errors.append(
                        f"reference_pollution  {rel}:{node.lineno}: {mod_label} belongs in engine/, not reference/"
                    )
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    attr = node.func.attr
                    val = node.func.value
                    if attr == "cuda" or (
                        attr == "compile" and isinstance(val, ast.Name) and val.id == "torch"
                    ):
                        errors.append(
                            f"reference_pollution  {rel}:{node.lineno}: .{attr}() belongs in engine/, not reference/"
                        )
                elif isinstance(node, ast.FunctionDef):
                    if (
                        node.name == "forward"
                        and (node.end_lineno or node.lineno) - node.lineno > max_forward_lines
                    ):
                        warnings.append(
                            f"long_forward  {rel}:{node.lineno}: forward() exceeds {max_forward_lines} lines"
                        )
                    if _max_if_depth(node) > max_if_depth:
                        warnings.append(
                            f"deep_branch  {rel}:{node.lineno}: {node.name}() if-nesting > {max_if_depth}"
                        )

    return {
        "ok": not errors,
        "files": len(py_files),
        "errors": errors,
        "warnings": warnings,
    }


def check_torch_module_quality(model, inputs_a, inputs_b=None) -> dict:
    """Optional PyTorch smoke check for dead parameters, non-finite gradients, and eval determinism."""
    import torch

    issues: list[str] = []
    model.train()
    model.zero_grad(set_to_none=True)
    args_a = inputs_a if isinstance(inputs_a, tuple) else (inputs_a,)
    out_a = model(*args_a)
    tensors = [t for t in (out_a if isinstance(out_a, (tuple, list)) else [out_a]) if torch.is_tensor(t)]
    if not tensors or not all(torch.isfinite(t).all() for t in tensors):
        issues.append("nonfinite_output: forward output missing or non-finite")
    else:
        loss = sum(t.float().sum() for t in tensors)
        loss.backward()
        dead, nonfinite = [], []
        for name, param in model.named_parameters():
            if not param.requires_grad:
                continue
            if param.grad is None or float(param.grad.abs().max()) == 0.0:
                dead.append(name)
            elif not torch.isfinite(param.grad).all():
                nonfinite.append(name)
        if dead:
            issues.append(f"dead_params: {', '.join(dead[:8])}")
        if nonfinite:
            issues.append(f"nonfinite_grads: {', '.join(nonfinite[:8])}")

    if inputs_b is not None:
        args_b = inputs_b if isinstance(inputs_b, tuple) else (inputs_b,)
        out_b = model(*args_b)
        tb = [t for t in (out_b if isinstance(out_b, (tuple, list)) else [out_b]) if torch.is_tensor(t)]
        if not tb or not all(torch.isfinite(t).all() for t in tb):
            issues.append("shape_probe_failed: secondary input shape produced non-finite output")

    model.eval()
    with torch.no_grad():
        e1 = model(*args_a)
        e2 = model(*args_a)
        t1 = [t for t in (e1 if isinstance(e1, (tuple, list)) else [e1]) if torch.is_tensor(t)]
        t2 = [t for t in (e2 if isinstance(e2, (tuple, list)) else [e2]) if torch.is_tensor(t)]
        if len(t1) != len(t2) or any(not torch.allclose(a, b) for a, b in zip(t1, t2)):
            issues.append("nondeterministic_eval: repeated eval() forward outputs differ")
    return {"ok": not issues, "issues": issues}


def derive_failure_modes(
    checks: dict,
    manual: list[str],
    worker_claim: str,
    verdict: str,
) -> list[str]:
    modes = [
        CHECK_TO_FAILURE[name]
        for name, res in checks.items()
        if not res["ok"] and name in CHECK_TO_FAILURE
    ]
    claimed_pass = worker_claim.strip().upper() in {"PASS", "DONE", "SUPPORTED", "FIXED", "OK"}
    if claimed_pass and verdict == "REJECTED":
        modes.append("false_claim")
    modes.extend(manual)
    return sorted(set(modes))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument(
        "--snapshot-out",
        type=Path,
        default=None,
        help="Write a pre-dispatch workspace snapshot JSON and exit.",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help="Snapshot JSON captured before worker dispatch.",
    )
    parser.add_argument("--task-id")
    parser.add_argument("--model", default="worker")
    parser.add_argument("--allow", nargs="+", default=[])
    parser.add_argument(
        "--protect",
        nargs="*",
        default=[],
        help="Paths the worker must not add, edit, or delete.",
    )
    parser.add_argument(
        "--exclude",
        nargs="*",
        default=[],
        help="Paths owned by concurrent workers or the coordinator; skipped by scope and protected checks.",
    )
    parser.add_argument(
        "--lenient-scope",
        action="store_true",
        help="Report out-of-scope edits without rejecting.",
    )
    parser.add_argument("--strict-scope", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--test-runner",
        choices=("unittest", "pytest"),
        default=None,
        help="Host test runner (defaults to unittest unless --pytest-target is passed).",
    )
    parser.add_argument("--test-target", default=None, help="Test directory or file (default: tests).")
    parser.add_argument(
        "--pytest-target",
        default=None,
        help="Alias for --test-target that selects pytest unless --test-runner is set.",
    )
    parser.add_argument("--skip-tests", action="store_true", help="Skip host test execution.")
    parser.add_argument(
        "--skip-pytest",
        dest="skip_tests",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--skip-code-quality",
        action="store_true",
        help="Skip AST anti-sabotage checks when an explicit exception is approved.",
    )
    parser.add_argument(
        "--holdout-tests",
        default=None,
        help="Tests kept outside the worker's write/read scope and run by the gate only.",
    )
    parser.add_argument("--worker-claim", default="", help="Worker self-reported status (e.g. PASS).")
    parser.add_argument("--failure-mode", nargs="*", default=[], choices=FAILURE_MODES)
    parser.add_argument("--evidence", default="", help="Reference to the log, diff, or receipt.")
    parser.add_argument("--ledger", type=Path, default=None)
    parser.add_argument("--lesson", default="")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument(
        "--code-quality",
        nargs="+",
        default=None,
        help="Run AST code-quality checks on paths and exit.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo_root = args.repo_root.resolve()
    if args.code_quality is not None:
        res = check_code_quality(repo_root, args.code_quality)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1

    protected = [_norm_rel(p) for p in args.protect]
    if args.snapshot_out is not None:
        preexisting_pycs, preexisting_cache_dirs = hygiene_paths(repo_root)
        snap = {
            "date": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "head": _git(repo_root, "rev-parse", "HEAD").stdout.strip(),
            "protected": protected,
            "files": take_snapshot(repo_root),
            "cache_dirs": sorted(preexisting_cache_dirs),
            "pycs": sorted(preexisting_pycs),
        }
        args.snapshot_out.parent.mkdir(parents=True, exist_ok=True)
        with args.snapshot_out.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(snap, ensure_ascii=False, indent=2) + "\n")
        print(f"SNAPSHOT {len(snap['files'])} files -> {args.snapshot_out}")
        return 0

    if not args.task_id or not args.allow:
        print(
            "error: --task-id and --allow are required unless --snapshot-out or --code-quality is given",
            file=sys.stderr,
        )
        return 2

    allowed = [_norm_rel(p) for p in args.allow]
    exclude = [_norm_rel(p) for p in args.exclude]
    if args.ledger is not None:
        try:
            exclude.append(_norm_rel(args.ledger.resolve().relative_to(repo_root).as_posix()))
        except ValueError:
            pass

    hygiene_options: dict = {}
    if args.baseline is not None:
        base = json.loads(args.baseline.read_text(encoding="utf-8-sig"))
        hygiene_options = {
            "ignore_cache_dirs": set(base.get("cache_dirs", [])),
            "ignore_pycs": set(base.get("pycs", [])),
        }
        protected = sorted(set(protected) | set(base.get("protected", [])))
        changed = changed_since(base["files"], take_snapshot(repo_root))
        mode = "baseline"
    else:
        changed = changed_from_git_status(repo_root)
        mode = "git-status"

    existing_py_targets = [
        rel
        for rel in sorted(
            {a for a in allowed if a.endswith(".py")}
            | {c for c in changed if c.endswith(".py") and _under(c, allowed)}
        )
        if (repo_root / rel).is_file()
    ]
    runner = args.test_runner or ("pytest" if args.pytest_target is not None else "unittest")
    test_target = args.test_target or args.pytest_target or "tests"

    checks: dict = {
        "scope": check_scope(
            changed,
            allowed,
            strict=not args.lenient_scope,
            mode=mode,
            exclude=exclude,
        ),
        "protected": check_protected(
            changed,
            protected,
            baseline_known=args.baseline is not None,
            exclude=exclude,
        ),
        "targets": check_targets(repo_root, allowed, changed),
        "code_quality": {"ok": True, "skipped": True}
        if (args.skip_code_quality or not existing_py_targets)
        else check_code_quality(repo_root, existing_py_targets),
        "tests": {"ok": True, "skipped": True, "runner": runner}
        if args.skip_tests
        else run_tests(repo_root, args.python, test_target, runner=runner),
    }
    if args.holdout_tests:
        checks["holdout"] = run_tests(
            repo_root,
            args.python,
            str(Path(args.holdout_tests).resolve()),
            runner=runner,
        )
    checks["hygiene"] = check_hygiene(repo_root, **hygiene_options)

    verdict = "ACCEPTED" if all(c["ok"] for c in checks.values()) else "REJECTED"
    result = {
        "date": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "task_id": args.task_id,
        "model": args.model,
        "verdict": verdict,
        "worker_claim": args.worker_claim,
        "failure_modes": derive_failure_modes(
            checks,
            args.failure_mode,
            args.worker_claim,
            verdict,
        ),
        "allowed_files": allowed,
        "checks": checks,
        "lesson": args.lesson,
        "evidence": args.evidence,
    }
    if args.ledger is not None:
        args.ledger.parent.mkdir(parents=True, exist_ok=True)
        with args.ledger.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(result, ensure_ascii=False) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if verdict == "ACCEPTED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
