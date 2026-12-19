"""One function per validator. Each returns a StepResult and never hides a tool failure as a pass."""

from __future__ import annotations

import ast
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import architecture
from common import (
    DIFF_PREFIXES,
    FAIL,
    NOT_APPLICABLE,
    PASS,
    UNAVAILABLE,
    Config,
    Finding,
    StepResult,
    changed_files,
    changed_lines,
    git,
    matches_any,
    run,
    tool_path,
    tool_version,
)

PY = sys.executable


def _unavailable(step_id: str, tool: str, why: str, blocking: bool = True) -> StepResult:
    return StepResult(step_id, tool, UNAVAILABLE, blocking=blocking, evidence=why)


def _timeout(step_id: str, tool: str, seconds: int, output: str, blocking: bool = True) -> StepResult:
    return StepResult(
        step_id,
        tool,
        FAIL,
        blocking=blocking,
        evidence=f"timed out after {seconds}s (a timeout is reported as a failure, not a pass)\n{output[-2000:]}",
        findings=[Finding("FAST-INFRA-001", f"{tool} timed out after {seconds}s")],
    )


def _module_available(module: str) -> bool:
    res = run([PY, "-c", f"import {module}"], Path.cwd(), timeout=60)
    return res.code == 0


# ---------------------------------------------------------------- lint / format / types


def ruff_lint(cfg: Config, files: list[str] | None = None) -> StepResult:
    if not _module_available("ruff"):
        return _unavailable(
            "lint", "ruff", "ruff is not installed in this environment (pip install -r requirements-dev.txt)"
        )
    targets = files if files is not None else ["."]
    if files is not None and not files:
        return StepResult("lint", "ruff", NOT_APPLICABLE, evidence="no Python files in scope")
    timeout = cfg.timeout("lint", 300)
    res = run([PY, "-m", "ruff", "check", "--output-format", "json", "--force-exclude", *targets], cfg.root, timeout)
    if res.timed_out:
        return _timeout("lint", "ruff", timeout, res.output)
    version = tool_version([PY, "-m", "ruff", "--version"], cfg.root)
    try:
        start = res.output.index("[")
        items = json.loads(res.output[start:])
    except ValueError:
        if res.code == 0:
            return StepResult("lint", "ruff", PASS, version=version, duration=res.duration)
        return StepResult(
            "lint",
            "ruff",
            FAIL,
            version=version,
            duration=res.duration,
            evidence=res.output[-3000:],
            findings=[Finding("FAST-INFRA-002", "ruff did not produce a readable report")],
        )
    style = {"T201": "FAST-STYLE-001", "DTZ003": "FAST-STYLE-002", "TID252": "FAST-STYLE-003"}
    findings = [
        Finding(
            style.get(item.get("code") or "", f"RUFF-{item.get('code')}"),
            f"{item.get('code')}: {item.get('message')}",
            Path(item["filename"]).resolve().relative_to(cfg.root.resolve()).as_posix(),
            (item.get("location") or {}).get("row"),
        )
        for item in items
    ]
    status = PASS if not findings and res.code == 0 else FAIL
    return StepResult(
        "lint",
        "ruff",
        status,
        version=version,
        duration=res.duration,
        findings=findings,
        scope="files" if files is not None else "project",
        evidence="" if status == PASS else res.output[-1500:] if not findings else "",
    )


def ruff_format(cfg: Config, files: list[str] | None = None) -> StepResult:
    if not _module_available("ruff"):
        return _unavailable("format", "ruff", "ruff is not installed in this environment")
    if files is not None and not files:
        return StepResult("format", "ruff format", NOT_APPLICABLE, evidence="no Python files in scope")
    timeout = cfg.timeout("lint", 300)
    cmd = [PY, "-m", "ruff", "format", "--check", "--force-exclude", "--output-format", "concise", *(files or ["."])]
    res = run(cmd, cfg.root, timeout)
    if res.timed_out:
        return _timeout("format", "ruff format", timeout, res.output)
    if "unexpected argument '--output-format'" in res.output:  # older ruff
        res = run([c for c in cmd if c not in ("--output-format", "concise")], cfg.root, timeout)
    findings = [
        Finding("FAST-FMT-001", "file is not formatted (run ./quality fix)", m.group(1), int(m.group(2)))
        for m in re.finditer(r"^(.+?\.pyi?):(\d+):\d+: unformatted", res.output, re.M)
    ] + [
        Finding("FAST-FMT-001", "file is not formatted (run ./quality fix)", m.group(1))
        for m in re.finditer(r"^Would reformat: (.+)$", res.output, re.M)
    ]
    status = PASS if res.code == 0 else FAIL
    if status == FAIL and not findings:
        findings = [Finding("FAST-INFRA-002", "ruff format failed")]
    return StepResult(
        "format",
        "ruff format",
        status,
        duration=res.duration,
        findings=findings,
        evidence="" if status == PASS else res.output[-1500:],
    )


def mypy(cfg: Config) -> StepResult:
    if not _module_available("mypy"):
        return _unavailable("typecheck", "mypy", "mypy is not installed in this environment")
    timeout = cfg.timeout("typecheck", 600)
    res = run([PY, "-m", "mypy", "--no-color-output", "--no-error-summary"], cfg.root, timeout)
    if res.timed_out:
        return _timeout("typecheck", "mypy", timeout, res.output)
    findings = []
    for m in re.finditer(r"^(.+?):(\d+)(?::\d+)?: error: (.+)$", res.output, re.M):
        findings.append(Finding("FAST-TYPE-001", m.group(3), m.group(1), int(m.group(2))))
    status = PASS if res.code == 0 else FAIL
    if status == FAIL and not findings:
        findings = [Finding("FAST-INFRA-002", "mypy failed without reporting errors")]
    return StepResult(
        "typecheck",
        "mypy",
        status,
        version=tool_version([PY, "-m", "mypy", "--version"], cfg.root),
        duration=res.duration,
        findings=findings,
        evidence="" if status == PASS else res.output[-2000:],
    )


# ---------------------------------------------------------------- architecture


def arch(cfg: Config) -> StepResult:
    start = time.monotonic()
    findings = architecture.check(cfg)
    baseline = architecture.load_baseline(cfg)
    new = architecture.new_violations(findings, baseline)
    known = len(findings) - len(new)
    return StepResult(
        "architecture",
        "tezca-ast",
        PASS if not new else FAIL,
        duration=time.monotonic() - start,
        findings=new,
        metrics={"violations": len(new), "baselined": known},
        evidence=f"{known} baselined violation(s) still present (see quality-baseline.json)" if known else "",
    )


def import_linter(cfg: Config) -> StepResult:
    exe = tool_path("lint-imports")
    if not exe:
        return _unavailable("import-contracts", "import-linter", "import-linter is not installed (lint-imports)")
    timeout = cfg.timeout("architecture", 300)
    res = run([exe, "--no-cache"], cfg.root, timeout, env={"PYTHONPATH": str(cfg.root)})
    if res.timed_out:
        return _timeout("import-contracts", "import-linter", timeout, res.output)
    findings = []
    for m in re.finditer(r"^(.+?) BROKEN$", res.output, re.M):
        name = m.group(1).strip()
        rule = re.search(r"\[(FAST-[A-Z]+-\d+)\]", name)
        findings.append(Finding(rule.group(1) if rule else "FAST-ARCH-020", f"import contract broken: {name}"))
    status = PASS if res.code == 0 else FAIL
    if status == FAIL and not findings:
        findings = [Finding("FAST-INFRA-002", "import-linter failed (configuration error?)")]
    return StepResult(
        "import-contracts",
        "import-linter",
        status,
        duration=res.duration,
        findings=findings,
        version=tool_version([exe, "--version"], cfg.root) if exe else None,
        evidence="" if status == PASS else res.output[-2500:],
    )


# ---------------------------------------------------------------- tests and coverage


def unit_tests(cfg: Config, global_coverage_blocking: bool = False) -> StepResult:
    """Unit selection only: no Docker, no database (TEST_SKIP_DB=1, -m 'not integration')."""
    if not _module_available("pytest") or not _module_available("pytest_cov"):
        return _unavailable("test", "pytest", "pytest and pytest-cov must be installed (requirements-dev.txt)")
    reports = cfg.reports
    reports.mkdir(parents=True, exist_ok=True)
    junit, cov = reports / "junit.xml", reports / "coverage.xml"
    for stale in (junit, cov):
        stale.unlink(missing_ok=True)
    timeout = cfg.timeout("test", 900)
    cmd = [
        PY,
        "-m",
        "pytest",
        cfg.tests_dir,
        "-m",
        "not integration",
        "-q",
        "-p",
        "no:cacheprovider",
        f"--junitxml={junit.relative_to(cfg.root)}",
        f"--cov={cfg.source_dir}",
        "--cov-branch",
        f"--cov-report=xml:{cov.relative_to(cfg.root)}",
        "--cov-report=term:skip-covered",
    ]
    res = run(cmd, cfg.root, timeout, env={"TEST_SKIP_DB": "1", "ENVIRONMENT": "local"})
    if res.timed_out:
        return _timeout("test", "pytest", timeout, res.output)
    version = tool_version([PY, "-m", "pytest", "--version"], cfg.root)
    findings: list[Finding] = []
    total = failures = 0
    if junit.exists():
        suite = ET.parse(junit).getroot()
        for case in suite.iter("testcase"):
            total += 1
            problem = case.find("failure")
            if problem is None:
                problem = case.find("error")
            if problem is not None:
                failures += 1
                path = (case.get("classname") or "").replace(".", "/")
                findings.append(
                    Finding(
                        "FAST-TEST-001",
                        f"{case.get('name')}: {(problem.get('message') or '')[:300]}",
                        f"{path}.py" if path else None,
                        int(case.get("line") or 0) or None,
                    )
                )
    if res.code == 5 or total == 0:
        return StepResult(
            "test",
            "pytest",
            FAIL,
            version=version,
            duration=res.duration,
            findings=[Finding("FAST-TEST-002", "no unit tests were collected (tests marked integration are excluded)")],
            evidence=res.output[-1500:],
            artifacts=[str(junit.relative_to(cfg.root))],
        )
    if res.code not in (0, 1):
        findings.append(Finding("FAST-INFRA-002", f"pytest exited with code {res.code} (collection or internal error)"))
    status = PASS if res.code == 0 and not findings else FAIL
    metrics: dict[str, float] = {"tests": total, "failed": failures}
    if cov.exists():
        rate = ET.parse(cov).getroot().get("line-rate")
        metrics["global_line_coverage"] = round(float(rate or 0) * 100, 2)
    return StepResult(
        "test",
        "pytest",
        status,
        version=version,
        duration=res.duration,
        findings=findings,
        metrics=metrics,
        artifacts=[p.relative_to(cfg.root).as_posix() for p in (junit, cov) if p.exists()],
        evidence="" if status == PASS else res.output[-3000:],
        scope="unit",
    )


def _coverage_lines(cov_xml: Path, root: Path) -> dict[str, dict[int, int]]:
    tree = ET.parse(cov_xml).getroot()
    sources = [s.text or "" for s in tree.iter("source")]
    result: dict[str, dict[int, int]] = {}
    for cls in tree.iter("class"):
        filename = cls.get("filename") or ""
        rel = filename
        for src in sources:
            candidate = Path(src) / filename
            if candidate.exists():
                try:
                    rel = candidate.resolve().relative_to(root.resolve()).as_posix()
                except ValueError:
                    rel = filename
                break
        lines = result.setdefault(rel, {})
        for line in cls.iter("line"):
            lines[int(line.get("number") or 0)] = int(line.get("hits") or 0)
    return result


def diff_coverage(cfg: Config, base: str | None, include_worktree: bool) -> StepResult:
    cov_xml = cfg.reports / "coverage.xml"
    threshold = float(cfg.get("coverage.diff_threshold", 80.0))
    blocking = bool(cfg.get("coverage.blocking", True))
    if not cov_xml.exists():
        return _unavailable(
            "diff-coverage", "coverage", "coverage.xml missing: the unit test step did not produce it", blocking
        )
    changed = changed_lines(cfg.root, base, cfg.source_dir, include_worktree)
    covered_map = _coverage_lines(cov_xml, cfg.root)
    executable = covered = 0
    findings = []
    for path, lines in sorted(changed.items()):
        hits = covered_map.get(path)
        if hits is None:
            # A changed file absent from the report was never imported by unit tests.
            src = cfg.root / path
            if src.exists() and path.endswith(".py") and not path.endswith("__init__.py"):
                exec_lines = _executable_lines(src) & lines
                executable += len(exec_lines)
                if exec_lines:
                    findings.append(
                        Finding(
                            "FAST-COV-001",
                            f"{len(exec_lines)} changed line(s) never run by unit tests",
                            path,
                            min(exec_lines),
                        )
                    )
            continue
        relevant = {n: h for n, h in hits.items() if n in lines}
        executable += len(relevant)
        covered += sum(1 for h in relevant.values() if h > 0)
        missing = sorted(n for n, h in relevant.items() if h == 0)
        if missing:
            findings.append(Finding("FAST-COV-001", f"uncovered changed lines: {_ranges(missing)}", path, missing[0]))
    scope = f"changed lines since {base[:12]}" if base else "all lines (no base found)"
    if executable == 0:
        return StepResult(
            "diff-coverage",
            "coverage",
            NOT_APPLICABLE,
            blocking=blocking,
            scope=scope,
            evidence="no executable source lines changed",
            metrics={"changed_executable_lines": 0},
        )
    pct = round(covered * 100 / executable, 2)
    status = PASS if pct >= threshold else FAIL
    return StepResult(
        "diff-coverage",
        "coverage",
        status,
        blocking=blocking,
        scope=scope,
        findings=findings if status == FAIL else [],
        metrics={
            "diff_coverage": pct,
            "threshold": threshold,
            "changed_executable_lines": executable,
            "covered": covered,
        },
        evidence=f"{covered}/{executable} changed executable lines covered ({pct}% vs {threshold}%)",
    )


def _executable_lines(path: Path) -> set[int]:
    try:
        tree = ast.parse(path.read_text())
    except SyntaxError:
        return set()
    lines = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.stmt) and not isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
                continue  # docstrings
            lines.add(node.lineno)
    return lines


def _ranges(nums: list[int]) -> str:
    out, start, prev = [], nums[0], nums[0]
    for n in [*nums[1:], None]:
        if n is not None and n == prev + 1:
            prev = n
            continue
        out.append(f"{start}-{prev}" if start != prev else str(start))
        if n is not None:
            start = prev = n
    return ", ".join(out)


def global_coverage(cfg: Config) -> StepResult:
    cov_xml = cfg.reports / "coverage.xml"
    if not cov_xml.exists():
        return _unavailable("global-coverage", "coverage", "coverage.xml missing", blocking=False)
    pct = round(float(ET.parse(cov_xml).getroot().get("line-rate") or 0) * 100, 2)
    threshold = float(cfg.get("coverage.global_threshold", 80.0))
    return StepResult(
        "global-coverage",
        "coverage",
        PASS if pct >= threshold else FAIL,
        blocking=False,
        metrics={"line_coverage": pct, "threshold": threshold},
        evidence=f"informative: global unit line coverage {pct}% (target {threshold}%)",
    )


# ---------------------------------------------------------------- mutation


def _changed_mutation_targets(cfg: Config, base: str | None, include_worktree: bool) -> tuple[list[str], str]:
    """mutmut name globs for functions/methods whose lines changed; module glob when unsure."""
    changed = changed_lines(cfg.root, base, cfg.source_dir, include_worktree)
    patterns: list[str] = []
    for rel, lines in sorted(changed.items()):
        path = cfg.root / rel
        if not path.exists() or path.name == "__init__.py":
            continue
        module = rel[:-3].replace("/", ".")
        try:
            tree = ast.parse(path.read_text())
        except SyntaxError:
            continue
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _overlaps(node, lines):
                patterns.append(f"{module}.x_{node.name}__mutmut_*")
            elif isinstance(node, ast.ClassDef):
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and _overlaps(sub, lines):
                        patterns.append(f"{module}.xǁ{node.name}ǁ{sub.name}__mutmut_*")
    return sorted(set(patterns)), "changed functions"


def _overlaps(node: ast.AST, lines: set[int]) -> bool:
    start = getattr(node, "lineno", 0)
    end = getattr(node, "end_lineno", start)
    decorators = [d.lineno for d in getattr(node, "decorator_list", [])]
    return any(n in lines for n in range(min([start, *decorators]), end + 1))


def mutation(cfg: Config, base: str | None, include_worktree: bool, full: bool) -> StepResult:
    exe = tool_path("mutmut")
    threshold = float(cfg.get("mutation.threshold", 60.0))
    blocking = bool(cfg.get("mutation.blocking", False))
    if not exe:
        return _unavailable("mutation", "mutmut", "mutmut is not installed (requirements-dev.txt)", blocking)
    patterns: list[str]
    if full:
        patterns, scope = [], "all eligible code"
    else:
        patterns, scope = _changed_mutation_targets(cfg, base, include_worktree)
        if not patterns:
            return StepResult(
                "mutation",
                "mutmut",
                NOT_APPLICABLE,
                blocking=blocking,
                scope="changed functions",
                evidence="no functions or methods changed under the source folder, so nothing to mutate "
                "(reported as N/A, not as 100%)",
            )
    timeout = cfg.timeout("mutation", 1800)
    mutants_dir = cfg.root / "mutants"
    env = {"TEST_SKIP_DB": "1", "ENVIRONMENT": "local"}
    cmd = [exe, "run", "--max-children", str(cfg.get("mutation.max_children", 2)), *patterns]
    res = run(cmd, cfg.root, timeout, env=env)
    version = tool_version([exe, "--version"], cfg.root)
    if res.timed_out:
        return _timeout("mutation", "mutmut", timeout, res.output, blocking)
    if res.code != 0:
        if patterns and "nothing matches" in res.output:
            # mutmut's only valid non-zero exit: the changed functions produced no mutants.
            return StepResult(
                "mutation",
                "mutmut",
                NOT_APPLICABLE,
                blocking=blocking,
                version=version,
                scope=scope,
                evidence="the changed functions produced no mutants (reported as N/A, not as 100%)",
            )
        return StepResult(
            "mutation",
            "mutmut",
            UNAVAILABLE,
            blocking=blocking,
            version=version,
            scope=scope,
            evidence=f"mutmut exited with code {res.code} (infrastructure failure, not counted as killed "
            "mutants; results in mutants/ may be from an earlier run)\n" + res.output[-2500:],
            findings=[Finding("FAST-MUT-003", f"mutation run failed (exit {res.code})")],
        )
    counts, survivors = _read_mutmut_meta(mutants_dir, patterns)
    killed, survived, no_tests = counts["killed"], counts["survived"], counts["no tests"]
    infra = {
        k: v
        for k, v in counts.items()
        if k not in {"killed", "survived", "no tests", "not checked", "skipped", "caught by type check"} and v
    }
    denominator = killed + survived + no_tests
    metrics = {
        "killed": killed,
        "survived": survived,
        "no_tests": no_tests,
        "threshold": threshold,
        "timeouts_and_errors": infra,
        "skipped": counts["skipped"],
        "not_checked": counts["not checked"],
    }
    findings = [
        Finding("FAST-MUT-002", f"surviving mutant {name} (run: mutmut show {name})", path)
        for name, path in survivors[:50]
    ]
    if infra:
        findings.append(Finding("FAST-MUT-003", f"mutants with timeouts/errors (not counted as killed): {infra}"))
    if denominator == 0:
        return StepResult(
            "mutation",
            "mutmut",
            NOT_APPLICABLE if not infra else UNAVAILABLE,
            blocking=blocking,
            version=version,
            scope=scope,
            metrics=metrics,
            findings=findings,
            evidence="no mutants were generated for the scope" + ("" if not infra else " (only errors)"),
        )
    score = round(killed * 100 / denominator, 2)
    metrics["score"] = score
    status = PASS if score >= threshold and not infra else FAIL
    if score >= threshold and infra:
        findings.insert(
            0,
            Finding(
                "FAST-MUT-003",
                "score reached but some mutants timed out or errored; incomplete results are not reported as success",
            ),
        )
    if score < threshold:
        findings.insert(0, Finding("FAST-MUT-001", f"mutation score {score}% below {threshold}%"))
    return StepResult(
        "mutation",
        "mutmut",
        status,
        blocking=blocking,
        version=version,
        scope=scope,
        metrics=metrics,
        findings=findings,
        artifacts=["mutants/"],
        evidence=f"score {score}% = killed {killed} / (killed {killed} + survived {survived} + "
        f"no tests {no_tests})" + ("" if blocking else " - non-blocking while measuring"),
    )


def _read_mutmut_meta(mutants_dir: Path, patterns: list[str]) -> tuple[dict[str, int], list[tuple[str, str]]]:
    import fnmatch

    status_by_code = {
        1: "killed",
        3: "killed",
        0: "survived",
        5: "no tests",
        33: "no tests",
        34: "skipped",
        35: "suspicious",
        36: "timeout",
        24: "timeout",
        -24: "timeout",
        152: "timeout",
        255: "timeout",
        37: "caught by type check",
        -11: "segfault",
        -9: "segfault",
        2: "interrupted",
        None: "not checked",
    }
    counts: dict[str, int] = {s: 0 for s in set(status_by_code.values()) | {"suspicious"}}
    survivors: list[tuple[str, str]] = []
    for meta in sorted(mutants_dir.rglob("*.py.meta")):
        rel_source = meta.relative_to(mutants_dir).as_posix()[: -len(".meta")]
        try:
            data = json.loads(meta.read_text())
        except ValueError:
            continue
        for name, code in (data.get("exit_code_by_key") or {}).items():
            if patterns and not any(fnmatch.fnmatchcase(name, p) for p in patterns):
                continue
            status = status_by_code.get(code, "suspicious")
            counts[status] = counts.get(status, 0) + 1
            if status == "survived":
                survivors.append((name, rel_source))
    return counts, survivors


# ---------------------------------------------------------------- dependencies, policy, snapshots


def dependencies(cfg: Config) -> StepResult:
    findings: list[Finding] = []
    root = cfg.root
    req_files = sorted(p for p in root.glob("requirements*.txt"))
    if not req_files and not (root / "pyproject.toml").exists():
        return StepResult("dependencies", "manifests", UNAVAILABLE, evidence="no requirements*.txt or pyproject.toml")
    seen: dict[str, str] = {}
    for req in req_files:
        for number, raw in enumerate(req.read_text().splitlines(), 1):
            line = raw.split("#", 1)[0].strip()
            if not line or line.startswith(("-r", "--requirement", "-c", "--")):
                continue
            name = re.split(r"[=<>!~\[;@ ]", line, maxsplit=1)[0].lower().replace("_", "-")
            if "==" not in line and "@" not in line:
                findings.append(Finding("FAST-DEP-001", f"'{line}' is not pinned with ==", req.name, number))
            if name in seen and seen[name] != req.name:
                findings.append(
                    Finding("FAST-DEP-004", f"{name} is declared in {seen[name]} and {req.name}", req.name, number)
                )
            seen.setdefault(name, req.name)
    dev = root / "requirements-dev.txt"
    if dev.exists() and (root / "requirements.txt").exists() and "-r requirements.txt" not in dev.read_text():
        findings.append(
            Finding("FAST-DEP-004", "requirements-dev.txt must include '-r requirements.txt'", "requirements-dev.txt")
        )
    dependabot = root / ".github" / "dependabot.yml"
    if not dependabot.exists():
        findings.append(Finding("FAST-DEP-002", "Dependabot is not configured", ".github/dependabot.yml"))
    else:
        text = dependabot.read_text()
        for eco in ("pip", "github-actions"):
            if not re.search(rf"package-ecosystem:\s*[\"']?{eco}[\"']?", text):
                findings.append(
                    Finding(
                        "FAST-DEP-002", f"Dependabot does not cover the '{eco}' ecosystem", ".github/dependabot.yml"
                    )
                )
    res = run([PY, "-m", "pip", "check"], root, cfg.timeout("dependencies", 300))
    if res.code != 0 and "No broken requirements" not in res.output:
        findings.append(Finding("FAST-DEP-003", "pip check reports broken requirements: " + res.output.strip()[:500]))
    return StepResult(
        "dependencies",
        "manifests",
        PASS if not findings else FAIL,
        findings=findings,
        evidence="validates pins, duplicates, Dependabot coverage and pip check; Dependabot alerts "
        "stay the source of vulnerability data",
    )


SKIP_PATTERN = re.compile(r"^\+.*(pytest\.mark\.(skip|xfail)|pytest\.skip\(|@unittest\.skip|# pragma: no cover)")


def policy(cfg: Config, base: str | None, include_worktree: bool) -> StepResult:
    if base is None:
        return StepResult("policy", "git", NOT_APPLICABLE, evidence="no base commit to compare against")
    approved = os.environ.get("QUALITY_POLICY_APPROVED", "").lower() in {"1", "true", "yes"}
    protected = list(cfg.get("policy.protected", []))
    files = changed_files(cfg.root, base, include_worktree)
    findings = [
        Finding("FAST-POL-001", "protected quality policy file changed", f) for f in files if matches_any(f, protected)
    ]
    # Deleted test files and newly added skips/suppressions also weaken the gate.
    deleted = (
        git(
            cfg.root,
            "diff",
            "--name-only",
            "--diff-filter=D",
            base,
            *([] if include_worktree else ["HEAD"]),
            "--",
            cfg.tests_dir,
        )
        or ""
    )
    findings += [Finding("FAST-POL-002", "test file deleted", f) for f in filter(None, deleted.splitlines())]
    diff = (
        git(
            cfg.root,
            "diff",
            "-U0",
            "--no-color",
            "--no-ext-diff",
            *DIFF_PREFIXES,
            base,
            *([] if include_worktree else ["HEAD"]),
            "--",
            cfg.source_dir,
            cfg.tests_dir,
        )
        or ""
    )
    current = None
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
        elif SKIP_PATTERN.match(line):
            findings.append(Finding("FAST-POL-003", f"new skip/suppression added: {line[1:].strip()[:120]}", current))
    if include_worktree:  # new files are not in git diff until they are added
        untracked = (
            git(cfg.root, "ls-files", "--others", "--exclude-standard", "--", cfg.source_dir, cfg.tests_dir) or ""
        )
        for rel in filter(None, untracked.splitlines()):
            path = cfg.root / rel
            if path.suffix != ".py" or not path.is_file():
                continue
            for number, text in enumerate(path.read_text(errors="replace").splitlines(), 1):
                if SKIP_PATTERN.match("+" + text):
                    findings.append(
                        Finding("FAST-POL-003", f"new skip/suppression added: {text.strip()[:120]}", rel, number)
                    )
    if not findings:
        return StepResult("policy", "git", PASS, scope=f"since {base[:12]}")
    if approved:
        return StepResult(
            "policy",
            "git",
            PASS,
            scope=f"since {base[:12]}",
            findings=[],
            evidence="policy changes present and approved by a human (QUALITY_POLICY_APPROVED / "
            "quality-policy-approved label): " + ", ".join(f.path or "" for f in findings),
        )
    return StepResult(
        "policy",
        "git",
        FAIL,
        scope=f"since {base[:12]}",
        findings=findings,
        evidence="Policy changes need human review. Revert them, or ask a maintainer to approve "
        "(label 'quality-policy-approved' on the PR).",
    )


def snapshots(cfg: Config) -> StepResult:
    return StepResult(
        "snapshots",
        "n/a",
        NOT_APPLICABLE,
        blocking=False,
        evidence="FastAPI backend: no UI, so there are no visual snapshots to verify",
    )
