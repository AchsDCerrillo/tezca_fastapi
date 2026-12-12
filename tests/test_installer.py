"""The installer is idempotent, merges instead of overwriting, and stops on unmanaged conflicts."""

import json
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

from conftest import INSTALLER, TEMPLATES, git


def install(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(INSTALLER), "--project-dir", str(root), *args], capture_output=True, text=True, check=False
    )


def scaffold(tmp_path: Path) -> Path:
    root = tmp_path / "svc"
    shutil.copytree(TEMPLATES, root)
    for rel in ("app/__init__.py", "tests/__init__.py"):
        (root / rel).touch()
    git(root, "init", "-q", "-b", "main")
    return root


def test_new_project_install_is_idempotent(tmp_path: Path) -> None:
    root = scaffold(tmp_path)
    res = install(
        root,
        "--codeowners",
        "@owner",
        "--agent-hooks",
        "claude,codex",
        "--git-hooks",
        "--python-version",
        "3.13",
        "--check-idempotent",
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert "idempotent" in res.stdout
    for rel in (
        "quality",
        "quality.toml",
        "tools/quality/cli.py",
        ".github/workflows/ci.yml",
        ".github/workflows/weekly.yml",
        ".github/dependabot.yml",
        "sonar-project.properties",
        ".github/CODEOWNERS",
        "AGENTS.md",
        ".claude/settings.json",
        ".codex/hooks.json",
    ):
        assert (root / rel).exists(), rel
    assert (root / "quality").stat().st_mode & 0o111
    data = tomllib.loads((root / "pyproject.toml").read_text())
    assert data["tool"]["coverage"]["run"]["relative_files"] is True
    assert "mutmut" in data["tool"] and "importlinter" in data["tool"]
    assert {"T201", "DTZ003", "TID252"} <= set(data["tool"]["ruff"]["lint"]["extend-select"])
    assert "./quality check" in (root / "Makefile").read_text()
    reqs = (root / "requirements-dev.txt").read_text()
    assert "mutmut==" in reqs and "pytest-cov==" in reqs and "import-linter==" in reqs
    ci = (root / ".github/workflows/ci.yml").read_text()
    assert not re.search(r"(?<!\$)\{\{[A-Z_]+\}\}", ci) and "tezca-quality]" in ci and "pull_request_target" not in ci
    hooks = json.loads((root / ".claude/settings.json").read_text())["hooks"]
    assert {"SessionStart", "Stop"} <= hooks.keys()
    precommit = (root / ".pre-commit-config.yaml").read_text()
    assert "--fix" not in precommit and "tezca-quality-check" in precommit


def test_existing_settings_are_preserved(tmp_path: Path) -> None:
    root = scaffold(tmp_path)
    (root / ".claude").mkdir()
    (root / ".claude/settings.json").write_text(json.dumps({"permissions": {"allow": ["Bash(ls)"]}}))
    (root / "AGENTS.md").write_text("# Team notes\nKeep this.\n")
    assert install(root, "--agent-hooks", "claude").returncode == 0
    settings = json.loads((root / ".claude/settings.json").read_text())
    assert settings["permissions"] == {"allow": ["Bash(ls)"]} and "Stop" in settings["hooks"]
    assert (root / "AGENTS.md").read_text().startswith("# Team notes\nKeep this.\n")


def test_unmanaged_ci_is_a_conflict_until_replaced(tmp_path: Path) -> None:
    root = scaffold(tmp_path)
    (root / ".github/workflows/ci.yml").write_text("name: CI\non: push\njobs: {}\n")
    res = install(root)
    assert res.returncode == 1 and "CONFLICT" in res.stdout
    assert (root / ".github/workflows/ci.yml").read_text() == "name: CI\non: push\njobs: {}\n"
    assert not (root / "quality").exists(), "nothing is written while a conflict is open"
    assert install(root, "--replace", ".github/workflows/ci.yml").returncode == 0
    assert "managed-by: tezca-quality" in (root / ".github/workflows/ci.yml").read_text()


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    root = scaffold(tmp_path)
    before = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if ".git/" not in p.as_posix())
    assert install(root, "--dry-run").returncode == 0
    after = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if ".git/" not in p.as_posix())
    assert before == after


def test_approved_policy_is_never_overwritten(tmp_path: Path) -> None:
    root = scaffold(tmp_path)
    assert install(root).returncode == 0
    policy = (root / "quality.toml").read_text().replace("blocking = false", "blocking = true")
    (root / "quality.toml").write_text(policy)
    assert install(root).returncode == 0
    assert (root / "quality.toml").read_text() == policy
