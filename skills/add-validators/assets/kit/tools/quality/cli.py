"""tezca-quality: one entry point for every validator of a Tezca FastAPI project.

    ./quality quick [--staged | FILES...]   ruff lint + format check + architecture (pre-commit)
    ./quality architecture                  AST layer rules + import-linter contracts
    ./quality test                          unit tests (no Docker, no DB) with JUnit + coverage XML
    ./quality coverage                      unit tests + coverage of changed lines (gate)
    ./quality mutation [--full]             mutmut on changed functions (or everything)
    ./quality snapshots                     N/A for a backend (reported as NOT_APPLICABLE)
    ./quality dependencies                  pins, duplicates, Dependabot coverage, pip check
    ./quality policy                        protected policy files, deleted tests, new skips
    ./quality check [--pre-push]            everything above for the local change (agent Stop hook, pre-push)
    ./quality ci --base SHA                 same as check for a pull request / main commit; never fixes code
    ./quality weekly                        full suite: global coverage, full mutation, dependencies
    ./quality fix                           explicit autofix (ruff --fix + ruff format); not part of verify
    ./quality baseline                      record current architecture violations (protected, needs review)
    ./quality version

Exit codes: 0 all blocking checks passed, 1 a blocking check failed or was UNAVAILABLE, 2 usage error,
3 another quality run holds the lock of this worktree. Reports: quality-reports/results.json.
"""

from __future__ import annotations

import argparse
import fcntl
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import architecture
import steps
from common import (
    FAIL,
    NOT_APPLICABLE,
    PASS,
    QUALITY_VERSION,
    UNAVAILABLE,
    BaseError,
    Config,
    StepResult,
    git,
    resolve_base,
    staged_files,
    write_report,
)

COMMANDS = [
    "quick",
    "architecture",
    "test",
    "coverage",
    "mutation",
    "snapshots",
    "dependencies",
    "policy",
    "check",
    "ci",
    "weekly",
    "fix",
    "baseline",
    "version",
]

ICON = {PASS: "PASS", FAIL: "FAIL", NOT_APPLICABLE: "N/A ", UNAVAILABLE: "UNAV"}


def _py_files(cfg: Config, files: list[str]) -> list[str]:
    return [f for f in files if f.endswith(".py") and (cfg.root / f).exists()]


def plan(cfg: Config, args: argparse.Namespace, base: str | None) -> list[StepResult]:
    cmd = args.command
    worktree = cmd != "ci"
    results: list[StepResult] = []

    def add(step: StepResult) -> StepResult:
        results.append(step)
        _print_step(step)
        return step

    if cmd == "quick":
        files: list[str] | None = None
        if args.staged:
            files = _py_files(cfg, staged_files(cfg.root))
        elif args.files:
            files = _py_files(cfg, args.files)
        add(steps.ruff_lint(cfg, files))
        add(steps.ruff_format(cfg, files))
        add(steps.arch(cfg))
        return results
    if cmd == "architecture":
        add(steps.arch(cfg))
        add(steps.import_linter(cfg))
        return results
    if cmd == "test":
        add(steps.unit_tests(cfg))
        return results
    if cmd == "coverage":
        add(steps.unit_tests(cfg))
        add(steps.diff_coverage(cfg, base, worktree))
        return results
    if cmd == "mutation":
        add(steps.mutation(cfg, base, worktree, full=args.full))
        return results
    if cmd == "snapshots":
        add(steps.snapshots(cfg))
        return results
    if cmd == "dependencies":
        add(steps.dependencies(cfg))
        return results
    if cmd == "policy":
        add(steps.policy(cfg, base, worktree))
        return results

    # check / ci / weekly
    weekly = cmd == "weekly"
    add(steps.ruff_lint(cfg))
    add(steps.ruff_format(cfg))
    add(steps.mypy(cfg))
    add(steps.arch(cfg))
    add(steps.import_linter(cfg))
    tests = add(steps.unit_tests(cfg))
    if weekly:
        add(steps.global_coverage(cfg))
    else:
        add(steps.diff_coverage(cfg, base, worktree))
    if tests.status == PASS:
        add(steps.mutation(cfg, base, worktree, full=weekly or args.full))
    else:
        add(
            StepResult(
                "mutation",
                "mutmut",
                UNAVAILABLE,
                blocking=bool(cfg.get("mutation.blocking", False)),
                evidence="skipped because the unit tests are not green (mutants need a passing suite)",
            )
        )
    add(steps.dependencies(cfg))
    if not weekly:
        add(steps.policy(cfg, base, worktree))
    add(steps.snapshots(cfg))
    return results


def _print_step(step: StepResult) -> None:
    note = "" if step.blocking else " (non-blocking)"
    metrics = " ".join(f"{k}={v}" for k, v in step.metrics.items() if not isinstance(v, dict))
    print(f"[{ICON.get(step.status, step.status)}] {step.id:<17} {step.tool}{note} {metrics}".rstrip(), flush=True)
    for f in step.findings[:25]:
        where = f"{f.path}:{f.line}" if f.path and f.line else (f.path or "-")
        print(f"       {f.rule_id} {where} {f.message}")
    if len(step.findings) > 25:
        print(f"       ... {len(step.findings) - 25} more in quality-reports/results.json")
    if step.status in (FAIL, UNAVAILABLE) and not step.findings and step.evidence:
        print("       " + step.evidence.strip().splitlines()[-1][:300])


def do_fix(cfg: Config) -> int:
    code = 0
    for cmd in ([sys.executable, "-m", "ruff", "check", "--fix", "."], [sys.executable, "-m", "ruff", "format", "."]):
        print("$", " ".join(cmd[2:]), flush=True)
        code |= os.spawnv(os.P_WAIT, cmd[0], cmd)
    return 1 if code else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="quality", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help=argparse.SUPPRESS)
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("files", nargs="*", help="quick: files to check")
    parser.add_argument("--staged", action="store_true", help="quick: only staged files")
    parser.add_argument("--base", help="commit/ref to diff against (default: merge-base with main)")
    parser.add_argument("--full", action="store_true", help="mutation: all eligible code")
    parser.add_argument(
        "--pre-push",
        action="store_true",
        help="check: refuse uncommitted tracked changes so the result matches what is pushed",
    )
    args = parser.parse_args(argv)

    root = args.root.resolve()
    if args.command == "version":
        print(f"tezca-quality {QUALITY_VERSION}")
        return 0
    cfg = Config.load(root)
    if args.command == "fix":
        return do_fix(cfg)
    if args.command == "baseline":
        path = architecture.write_baseline(cfg, architecture.check(cfg))
        print(f"wrote {path.relative_to(root)}: this is a protected policy file and needs human review")
        return 0
    if args.command == "ci" and not (args.base or os.environ.get("QUALITY_BASE")):
        print("quality ci needs --base <sha> (the PR base or the previous main commit)", file=sys.stderr)
        return 2

    cfg.reports.mkdir(parents=True, exist_ok=True)
    lock = open(cfg.reports / ".lock", "w")  # noqa: SIM115 - held for the whole run
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("quality: another run is in progress in this worktree", file=sys.stderr)
        return 3

    if args.pre_push and git(root, "status", "--porcelain", "--untracked-files=no"):
        print(
            "quality: uncommitted changes in tracked files; commit or stash them so the check matches what you push",
            file=sys.stderr,
        )
        return 1
    try:
        base = resolve_base(root, cfg, args.base)
    except BaseError as exc:
        print(f"quality: {exc}", file=sys.stderr)
        return 2
    started = time.monotonic()
    print(f"tezca-quality {QUALITY_VERSION} | {args.command} | base {base[:12] if base else 'none'}", flush=True)
    results = plan(cfg, args, base)
    failed = [r for r in results if r.fails_run]
    status = FAIL if failed else PASS
    report = write_report(cfg, args.command, base, results, status)
    print(f"\n{status}: {len(results)} step(s) in {time.monotonic() - started:.1f}s; report {report.relative_to(root)}")
    if failed:
        print("Blocking: " + ", ".join(f"{r.id} ({r.status})" for r in failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
