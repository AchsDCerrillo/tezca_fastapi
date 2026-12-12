"""The Stop hook skips unchanged states, blocks at most twice, then lets the agent report."""

import json
import shutil
import subprocess
from pathlib import Path

from conftest import KIT, git

FAKE_QUALITY = """#!/usr/bin/env bash
mkdir -p quality-reports
if [ -f .fail ]; then
  echo '{"steps":[{"id":"architecture","status":"FAIL","blocking":true,"evidence":"",
  "findings":[{"rule_id":"FAST-ARCH-001","path":"app/x_router.py","line":3,"message":"router imports a dao"}]}]}' \\
    > quality-reports/results.json
  exit 1
fi
echo '{"steps":[]}' > quality-reports/results.json
"""


def hook(root: Path, event: str, payload: dict) -> dict | None:
    out = subprocess.run(
        ["python3", str(root / "tools/quality/agent_hook.py"), event],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return json.loads(out) if out else None


def setup(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "tools/quality").mkdir(parents=True)
    (root / "app").mkdir()
    shutil.copy(KIT / "tools/quality/agent_hook.py", root / "tools/quality/agent_hook.py")
    (root / "quality").write_text(FAKE_QUALITY)
    (root / "quality").chmod(0o755)
    (root / "app/x.py").write_text("x = 1\n")
    (root / ".gitignore").write_text("quality-reports/\n.fail\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    return root


def test_session_start_adds_context(tmp_path: Path) -> None:
    out = hook(setup(tmp_path), "session-start", {"session_id": "s"})
    assert out and "FAST-ARCH" in out["hookSpecificOutput"]["additionalContext"]


def test_no_changes_means_no_check(tmp_path: Path) -> None:
    root = setup(tmp_path)
    hook(root, "session-start", {"session_id": "s"})
    (root / ".fail").touch()  # would fail if the check ran
    assert hook(root, "stop", {"session_id": "s", "stop_hook_active": False}) is None


def test_failures_block_twice_then_release(tmp_path: Path) -> None:
    root = setup(tmp_path)
    hook(root, "session-start", {"session_id": "s"})
    (root / ".fail").touch()
    (root / "app/x.py").write_text("x = 2\n")
    first = hook(root, "stop", {"session_id": "s", "stop_hook_active": False})
    second = hook(root, "stop", {"session_id": "s", "stop_hook_active": True})
    third = hook(root, "stop", {"session_id": "s", "stop_hook_active": True})
    assert first["decision"] == "block" and "FAST-ARCH-001 app/x_router.py:3" in first["reason"]
    assert second["decision"] == "block" and "round 2 of 2" in second["reason"]
    assert "decision" not in third and "do not claim success" in third["systemMessage"]


def test_passing_state_is_remembered(tmp_path: Path) -> None:
    root = setup(tmp_path)
    hook(root, "session-start", {"session_id": "s"})
    (root / "app/x.py").write_text("x = 3\n")
    assert hook(root, "stop", {"session_id": "s", "stop_hook_active": False}) is None
    (root / ".fail").touch()  # same files as the passing run: the check is not repeated
    assert hook(root, "stop", {"session_id": "s", "stop_hook_active": False}) is None
