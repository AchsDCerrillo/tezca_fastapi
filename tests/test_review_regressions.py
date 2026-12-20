"""Regression tests for the PR #2 review: each case once let the gate pass without checking anything."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import architecture
import steps
from common import FAIL, NOT_APPLICABLE, PASS, UNAVAILABLE, BaseError, Config, ProcResult, changed_lines, resolve_base
from conftest import INSTALLER, KIT, TEMPLATES, git, write


def commit(root: Path, msg: str = "c") -> None:
    git(root, "add", "-A")
    git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", msg)


# ---------------------------------------------------------------- base and diff


def test_explicit_base_that_cannot_resolve_is_an_error(project: Path, monkeypatch) -> None:
    cfg = Config.load(project)
    with pytest.raises(BaseError):
        resolve_base(project, cfg, "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef")
    monkeypatch.setenv("QUALITY_BASE", "no-such-ref")
    with pytest.raises(BaseError):
        resolve_base(project, cfg, None)


def test_cli_exits_2_on_unresolvable_base(project: Path) -> None:
    res = subprocess.run(
        [sys.executable, str(KIT / "tools/quality/cli.py"), "--root", str(project), "policy", "--base", "deadbeef"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 2 and "cannot be resolved" in res.stderr


@pytest.mark.parametrize("option", ["diff.mnemonicPrefix", "diff.noprefix"])
def test_diff_prefix_settings_do_not_hide_changes(project: Path, option: str) -> None:
    write(project, "app/calc.py", "x = 1\n")
    commit(project)
    git(project, "checkout", "-qb", "feature")
    git(project, "config", option, "true")
    write(project, "app/calc.py", "x = 1\ny = 2\n")
    write(project, "tests/test_x.py", "import pytest\n\n\n@pytest.mark.skip\ndef test_x() -> None:\n    pass\n")
    commit(project)
    cfg = Config.load(project)
    base = resolve_base(project, cfg, None)
    assert changed_lines(project, base, "app") == {"app/calc.py": {2}}
    skips = [f for f in steps.policy(cfg, base, True).findings if f.rule_id == "FAST-POL-003"]
    assert skips and skips[0].path == "tests/test_x.py"


# ---------------------------------------------------------------- mutation


def fake_mutmut(monkeypatch, code: int, output: str, timed_out: bool = False) -> None:
    monkeypatch.setattr(steps, "tool_path", lambda name: "/usr/bin/mutmut")
    monkeypatch.setattr(steps, "tool_version", lambda cmd, cwd: "3.10.0")
    monkeypatch.setattr(steps, "run", lambda *a, **k: ProcResult(code, output, timed_out, 0.1))


def mutation_project(project: Path) -> Config:
    write(project, "app/calc.py", "def f(x: int) -> int:\n    return x + 1\n")
    return Config.load(project)


def test_mutmut_crash_is_unavailable_not_na(project: Path, monkeypatch) -> None:
    cfg = mutation_project(project)
    fake_mutmut(monkeypatch, 1, "Traceback: ImportError boom")
    result = steps.mutation(cfg, None, True, full=False)
    assert result.status == UNAVAILABLE and result.findings[0].rule_id == "FAST-MUT-003"


def test_mutmut_no_matching_mutants_is_na(project: Path, monkeypatch) -> None:
    cfg = mutation_project(project)
    fake_mutmut(monkeypatch, 1, "AssertionError: Filtered for specific mutants, but nothing matches")
    assert steps.mutation(cfg, None, True, full=False).status == NOT_APPLICABLE


def test_mutation_timeout_respects_non_blocking(project: Path, monkeypatch) -> None:
    cfg = mutation_project(project)
    assert cfg.get("mutation.blocking") is False
    fake_mutmut(monkeypatch, 124, "", timed_out=True)
    result = steps.mutation(cfg, None, True, full=False)
    assert result.status == FAIL and result.blocking is False and not result.fails_run


# ---------------------------------------------------------------- baseline and policy


def test_baseline_counts_occurrences(project: Path) -> None:
    repo = "async def a(session):\n    await session.commit()\n"
    write(project, "app/product/product_repository.py", repo)
    cfg = Config.load(project)
    architecture.write_baseline(cfg, architecture.check(cfg))
    assert steps.arch(cfg).status == PASS
    write(
        project, "app/product/product_repository.py", repo + "\n\nasync def b(session):\n    await session.commit()\n"
    )
    result = steps.arch(cfg)
    assert result.status == FAIL and result.metrics == {"violations": 1, "baselined": 1}


@pytest.mark.parametrize("rel", ["ruff.toml", "app/.ruff.toml", "mypy.ini", ".coveragerc", ".claude/settings.json"])
def test_alternative_tool_configs_are_protected(project: Path, rel: str) -> None:
    git(project, "checkout", "-qb", "feature")
    cfg = Config.load(project)
    base = resolve_base(project, cfg, None)
    write(project, rel, "x\n")
    result = steps.policy(cfg, base, True)
    assert result.status == FAIL and any(f.path == rel for f in result.findings)


# ---------------------------------------------------------------- agent hook


def hook_repo(tmp_path: Path, source_dir: str = "app") -> Path:
    root = tmp_path / "repo"
    (root / "tools/quality").mkdir(parents=True)
    (root / source_dir).mkdir()
    shutil.copy(KIT / "tools/quality/agent_hook.py", root / "tools/quality/agent_hook.py")
    (root / "quality.toml").write_text(f'source_dir = "{source_dir}"\ntests_dir = "tests"\n')
    (root / "quality").write_text("#!/usr/bin/env bash\nexit 1\n")
    (root / "quality").chmod(0o755)
    (root / source_dir / "a.py").write_text("x = 1\n")
    git(root, "init", "-q", "-b", "main")
    commit(root)
    return root


def hook(root: Path, event: str, payload: dict) -> dict | None:
    out = subprocess.run(
        ["python3", str(root / "tools/quality/agent_hook.py"), event],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return json.loads(out) if out else None


def test_compact_keeps_the_session_starting_point(tmp_path: Path) -> None:
    root = hook_repo(tmp_path)
    hook(root, "session-start", {"session_id": "s", "source": "startup"})
    (root / "app/a.py").write_text("x = 2\n")
    hook(root, "session-start", {"session_id": "s", "source": "compact"})
    out = hook(root, "stop", {"session_id": "s", "stop_hook_active": False})
    assert out and out["decision"] == "block"


def test_hook_watches_the_configured_source_dir(tmp_path: Path) -> None:
    root = hook_repo(tmp_path, source_dir="src")
    hook(root, "session-start", {"session_id": "s"})
    (root / "src/a.py").write_text("x = 2\n")
    out = hook(root, "stop", {"session_id": "s", "stop_hook_active": False})
    assert out and out["decision"] == "block"


# ---------------------------------------------------------------- installer


def install(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(INSTALLER), "--project-dir", str(root), *args], capture_output=True, text=True, check=False
    )


def scaffold(tmp_path: Path) -> Path:
    root = tmp_path / "svc"
    shutil.copytree(TEMPLATES, root)
    git(root, "init", "-q", "-b", "main")
    return root


def test_multiline_ruff_lists_are_merged(tmp_path: Path) -> None:
    import tomllib

    root = scaffold(tmp_path)
    text = (root / "pyproject.toml").read_text()
    text = text.replace('extend-exclude = ["sql/versions"]', 'extend-exclude = [\n    "sql/versions",  # alembic\n]')
    text = text.replace("[tool.ruff.lint]\n", '[tool.ruff.lint]\nextend-select = [\n    "C4"\n]\n')
    (root / "pyproject.toml").write_text(text)
    assert install(root, "--check-idempotent").returncode == 0
    ruff = tomllib.loads((root / "pyproject.toml").read_text())["tool"]["ruff"]
    assert {"sql/versions", "tools/quality", "mutants"} <= set(ruff["extend-exclude"])
    assert {"C4", "T201", "DTZ003", "TID252"} <= set(ruff["lint"]["extend-select"])


def test_unmergeable_pyproject_is_a_conflict(tmp_path: Path) -> None:
    root = scaffold(tmp_path)
    text = (root / "pyproject.toml").read_text()
    text = text.replace('extend-exclude = ["sql/versions"]', 'extend-exclude = ["sql/versions" # ]\n]')
    (root / "pyproject.toml").write_text(text)
    res = install(root)
    assert res.returncode == 1 and "CONFLICT  pyproject.toml" in res.stdout


def test_team_lines_in_codeowners_survive_reinstall(tmp_path: Path) -> None:
    root = scaffold(tmp_path)
    assert install(root, "--codeowners", "@owner").returncode == 0
    owners = root / ".github/CODEOWNERS"
    owners.write_text(owners.read_text() + "/app/billing/ @payments\n")
    assert install(root, "--codeowners", "@owner", "--check-idempotent").returncode == 0
    assert "/app/billing/ @payments" in owners.read_text()


def test_edited_managed_file_is_a_conflict(tmp_path: Path) -> None:
    root = scaffold(tmp_path)
    assert install(root).returncode == 0
    dependabot = root / ".github/dependabot.yml"
    dependabot.write_text(dependabot.read_text() + "  - package-ecosystem: docker\n    directory: /\n")
    res = install(root)
    assert res.returncode == 1 and "CONFLICT  .github/dependabot.yml" in res.stdout
    assert "package-ecosystem: docker" in dependabot.read_text()
    assert install(root, "--replace", ".github/dependabot.yml").returncode == 0


def test_hook_timeout_leaves_room_and_is_refreshed(tmp_path: Path) -> None:
    root = scaffold(tmp_path)
    (root / ".claude").mkdir()
    old = {
        "hooks": {
            "Stop": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "timeout": 900,
                            "command": 'python3 "$CLAUDE_PROJECT_DIR/tools/quality/agent_hook.py" stop',
                        }
                    ]
                }
            ]
        }
    }
    (root / ".claude/settings.json").write_text(json.dumps(old))
    assert install(root, "--agent-hooks", "claude").returncode == 0
    stop = json.loads((root / ".claude/settings.json").read_text())["hooks"]["Stop"]
    assert len(stop) == 1 and stop[0]["hooks"][0]["timeout"] == 960
