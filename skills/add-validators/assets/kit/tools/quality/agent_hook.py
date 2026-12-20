"""Agent hooks for Claude Code and Codex (same JSON contract on stdin/stdout for these events).

    agent_hook.py session-start   adds the project's quality contract to the agent's context
    agent_hook.py stop            runs ./quality check when relevant files changed; blocks the stop with
                                  actionable errors, at most twice per change, then lets the agent report

Local-first, CI-enforced: this hook helps the agent fix problems before a PR, it is not the final barrier.
State lives in the worktree's own git dir (git rev-parse --git-dir), so worktrees never share it.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MAX_ROUNDS = int(os.environ.get("QUALITY_HOOK_MAX_ROUNDS", "2"))
TIMEOUT = int(os.environ.get("QUALITY_HOOK_TIMEOUT", "900"))
# The hook's own budget for ./quality check; the hook entry's timeout is larger (960 s) so the hook can
# still report a timeout itself instead of being killed silently.
FIXED_RELEVANT = (
    "main.py",
    "worker.py",
    "sql/",
    "quality",
    "quality.toml",
    "quality-baseline.json",
    "tools/quality/",
    ".github/",
    ":(glob)requirements*.txt",
    ":(glob)*.toml",
    ":(glob)*.ini",
    ":(glob)*.cfg",
    ".coveragerc",
    ".importlinter",
    "sonar-project.properties",
    ".claude/settings.json",
    ".codex/",
)


def relevant_paths() -> tuple[str, ...]:
    """Pathspecs whose changes mean the gate must run: source and tests folders from quality.toml + config."""
    source, tests = "app", "tests"
    try:
        with (ROOT / "quality.toml").open("rb") as fh:
            data = tomllib.load(fh)
        source, tests = str(data.get("source_dir", source)), str(data.get("tests_dir", tests))
    except (OSError, tomllib.TOMLDecodeError):
        pass
    return (f"{source}/", f"{tests}/", *FIXED_RELEVANT)


CONTEXT = """This project enforces the Tezca quality contract (tezca-quality).
- Layers: router -> service -> repository -> dao/datasource. Rule ids FAST-ARCH-001..014 (references/quality.md in
  the tezca-fastapi plugin; ./quality architecture lists violations by id, file and line).
- Before finishing a code change, ./quality check must pass: ruff, ruff format, mypy, architecture, import
  contracts, unit tests without Docker (-m "not integration"), 80% coverage of changed lines, mutation score
  (60%, measured), dependencies and policy.
- Fix the code or the tests. Never edit quality.toml, quality-baseline.json, tools/quality/, workflows,
  pyproject quality settings or CODEOWNERS to get green, and never add skip/xfail/no-cover to pass.
- A Stop hook runs ./quality check after code changes and asks for at most two correction rounds; after
  that, report what still fails instead of claiming success."""


def git(*args: str) -> str:
    res = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False)
    return res.stdout if res.returncode == 0 else ""


def state_path() -> Path:
    git_dir = git("rev-parse", "--git-dir").strip()
    base = (ROOT / git_dir) if git_dir else ROOT / ".quality-state"
    path = base / "tezca-quality"
    path.mkdir(parents=True, exist_ok=True)
    return path / "hook-state.json"


def load_state() -> dict:
    try:
        return json.loads(state_path().read_text())
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    state_path().write_text(json.dumps(state, indent=2))


def fingerprint() -> str:
    """Hash of HEAD + every relevant tracked change + relevant untracked files' content."""
    digest = hashlib.sha256()
    digest.update(git("rev-parse", "HEAD").encode())
    relevant = relevant_paths()
    digest.update(git("diff", "HEAD", "--no-color", "--no-ext-diff", "--", *relevant).encode())
    for rel in sorted(filter(None, git("ls-files", "--others", "--exclude-standard", "--", *relevant).splitlines())):
        path = ROOT / rel
        digest.update(rel.encode())
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()


def read_input() -> dict:
    try:
        return json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return {}


def session_start(payload: dict) -> int:
    state = load_state()
    sessions = state.setdefault("sessions", {})
    # SessionStart also fires on resume/compact: keep the original starting point, or the agent's own
    # changes would become the new "unchanged" state and the Stop hook would skip the check.
    sessions.setdefault(str(payload.get("session_id", "default")), {"start": fingerprint(), "rounds": 0})
    # keep the file small
    state["sessions"] = dict(list(sessions.items())[-20:])
    save_state(state)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": CONTEXT}}))
    return 0


def summarize(report: Path, output: str) -> str:
    try:
        data = json.loads(report.read_text())
    except (OSError, ValueError):
        return output[-3000:]
    lines = []
    for step in data.get("steps", []):
        if step.get("blocking") and step.get("status") in ("FAIL", "UNAVAILABLE"):
            last = (step.get("evidence") or "").strip().splitlines()[-1:] or [""]
            lines.append(f"- {step['id']}: {step['status']} {last[0][:200]}".rstrip())
            for f in step.get("findings", [])[:15]:
                where = f"{f.get('path')}:{f.get('line')}" if f.get("line") else (f.get("path") or "")
                lines.append(f"    {f['rule_id']} {where} {f['message'][:200]}")
    return "\n".join(lines) or output[-3000:]


def stop(payload: dict) -> int:
    state = load_state()
    sid = str(payload.get("session_id", "default"))
    session = state.setdefault("sessions", {}).setdefault(sid, {"start": None, "rounds": 0})
    if not payload.get("stop_hook_active"):
        session["rounds"] = 0  # a new turn starts a new correction chain
    current = fingerprint()
    if current == session.get("start") or current == state.get("last_pass"):
        return 0  # nothing relevant changed in this session, or this exact state already passed
    try:
        proc = subprocess.run(
            [str(ROOT / "quality"), "check"], cwd=ROOT, capture_output=True, text=True, timeout=TIMEOUT, check=False
        )
        code, output = proc.returncode, proc.stdout + proc.stderr
    except subprocess.TimeoutExpired:
        code, output = 124, f"./quality check timed out after {TIMEOUT}s"
    if code == 0:
        state["last_pass"] = current
        session["rounds"] = 0
        save_state(state)
        return 0
    if code == 3:  # another run holds this worktree's lock; do not loop on it
        print(json.dumps({"systemMessage": "tezca-quality: another quality run is in progress; check skipped."}))
        return 0
    session["rounds"] = int(session.get("rounds", 0)) + 1
    save_state(state)
    details = summarize(ROOT / "quality-reports" / "results.json", output)
    if session["rounds"] > MAX_ROUNDS:
        print(
            json.dumps(
                {
                    "systemMessage": f"tezca-quality: ./quality check still fails after {MAX_ROUNDS} automatic "
                    "correction rounds. Report the remaining failures; do not claim success.\n" + details[:2000]
                }
            )
        )
        return 0
    reason = (
        f"./quality check failed (correction round {session['rounds']} of {MAX_ROUNDS}). Fix the code or "
        "the tests, then finish. Do not edit quality policy files, baselines or thresholds, and do not add "
        "skips to get green. If a failure is outside your change or needs a human decision, explain it "
        "instead.\n" + details
    )
    print(json.dumps({"decision": "block", "reason": reason[:6000]}))
    return 0


def main() -> int:
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    payload = read_input()
    if event == "session-start":
        return session_start(payload)
    if event == "stop":
        return stop(payload)
    print(f"unknown event {event!r}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
