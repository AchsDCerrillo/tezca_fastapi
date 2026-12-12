"""Policy, diff coverage, report schema and redaction, on a real git repository."""

import json
from pathlib import Path

import steps
from common import FAIL, NOT_APPLICABLE, PASS, Config, StepResult, redact, resolve_base, write_report
from conftest import git, write


def commit(root: Path, msg: str = "c") -> None:
    git(root, "add", "-A")
    git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", msg)


def test_policy_flags_protected_files_skips_and_deleted_tests(project: Path, monkeypatch) -> None:
    write(project, "tests/test_a.py", "def test_a() -> None:\n    assert True\n")
    commit(project)
    git(project, "checkout", "-qb", "feature")
    cfg = Config.load(project)
    base = resolve_base(project, cfg, None)
    assert steps.policy(cfg, base, True).status == PASS

    (project / "quality.toml").write_text((project / "quality.toml").read_text().replace("80.0", "10.0"))
    write(project, "tests/test_b.py", "import pytest\n\n\n@pytest.mark.skip\ndef test_b() -> None:\n    pass\n")
    (project / "tests/test_a.py").unlink()
    result = steps.policy(cfg, base, True)
    assert result.status == FAIL
    assert {f.rule_id for f in result.findings} == {"FAST-POL-001", "FAST-POL-002", "FAST-POL-003"}

    monkeypatch.setenv("QUALITY_POLICY_APPROVED", "1")
    assert steps.policy(cfg, base, True).status == PASS


def coverage_xml(path: Path, hits: dict[int, int]) -> None:
    lines = "".join(f'<line number="{n}" hits="{h}"/>' for n, h in hits.items())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'<?xml version="1.0"?><coverage line-rate="0.5"><sources><source>.</source></sources>'
        f'<packages><package><classes><class filename="app/calc.py"><lines>{lines}</lines></class>'
        f"</classes></package></packages></coverage>"
    )


def test_diff_coverage_counts_only_changed_executable_lines(project: Path, monkeypatch) -> None:
    write(project, "app/calc.py", "def a() -> int:\n    return 1\n")
    commit(project)
    git(project, "checkout", "-qb", "feature")
    cfg = Config.load(project)
    base = resolve_base(project, cfg, None)

    coverage_xml(cfg.reports / "coverage.xml", {1: 1, 2: 1})
    assert steps.diff_coverage(cfg, base, True).status == NOT_APPLICABLE  # nothing changed: N/A, not 100%

    write(
        project,
        "app/calc.py",
        "def a() -> int:\n    return 1\n\n\ndef b(x: int) -> int:\n    if x:\n        return 2\n    return 3\n",
    )
    coverage_xml(cfg.reports / "coverage.xml", {1: 1, 2: 1, 5: 1, 6: 1, 7: 0, 8: 1})
    result = steps.diff_coverage(cfg, base, True)
    assert result.status == FAIL and result.metrics["diff_coverage"] == 75.0
    assert result.findings[0].rule_id == "FAST-COV-001" and result.findings[0].line == 7

    coverage_xml(cfg.reports / "coverage.xml", {1: 1, 2: 1, 5: 1, 6: 1, 7: 1, 8: 1})
    assert steps.diff_coverage(cfg, base, True).status == PASS


def test_report_schema_and_redaction(project: Path, monkeypatch) -> None:
    monkeypatch.setenv("SONAR_TOKEN", "squ_abcdefghijklmnopqrstuvwxyz0123")
    cfg = Config.load(project)
    step = StepResult("lint", "ruff", FAIL, evidence="token squ_abcdefghijklmnopqrstuvwxyz0123 password=hunter22")
    path = write_report(cfg, "check", None, [step], FAIL)
    data = json.loads(path.read_text())
    assert {"schema_version", "commit", "base", "status", "steps", "dirty_worktree"} <= data.keys()
    s = data["steps"][0]
    assert {"id", "tool", "status", "blocking", "findings", "metrics", "artifacts", "duration"} <= s.keys()
    assert "squ_abc" not in s["evidence"] and "hunter22" not in s["evidence"]
    assert "hunter22" not in redact("PASSWORD: hunter22")


def test_dependencies_require_pins_and_dependabot(project: Path) -> None:
    (project / "requirements.txt").write_text("fastapi==1.0\nrequests\n")
    (project / "requirements-dev.txt").write_text("pytest==9.0\n")
    result = steps.dependencies(Config.load(project))
    rules = {f.rule_id for f in result.findings}
    assert result.status == FAIL and {"FAST-DEP-001", "FAST-DEP-002", "FAST-DEP-004"} <= rules


def test_snapshots_are_not_applicable_for_a_backend(project: Path) -> None:
    assert steps.snapshots(Config.load(project)).status == NOT_APPLICABLE
