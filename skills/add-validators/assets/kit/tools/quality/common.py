"""Shared pieces of tezca-quality: config, git helpers, results and the report schema."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
import time
import tomllib
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

QUALITY_VERSION = "1.0.0"
REPORT_SCHEMA_VERSION = "1.0"

PASS = "PASS"
FAIL = "FAIL"
NOT_APPLICABLE = "NOT_APPLICABLE"
UNAVAILABLE = "UNAVAILABLE"


# ---------------------------------------------------------------- config


@dataclass
class Config:
    root: Path
    data: dict[str, Any]

    @classmethod
    def load(cls, root: Path) -> Config:
        path = root / "quality.toml"
        if not path.exists():
            raise SystemExit(f"quality: {path} not found (run the add-validators skill first)")
        with path.open("rb") as fh:
            return cls(root=root, data=tomllib.load(fh))

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    @property
    def source_dir(self) -> str:
        return str(self.get("source_dir", "app"))

    @property
    def tests_dir(self) -> str:
        return str(self.get("tests_dir", "tests"))

    @property
    def reports(self) -> Path:
        return self.root / str(self.get("reports_dir", "quality-reports"))

    def timeout(self, step: str, default: int = 600) -> int:
        return int(self.get(f"timeouts.{step}", default))


# ---------------------------------------------------------------- results


@dataclass
class Finding:
    rule_id: str
    message: str
    path: str | None = None
    line: int | None = None


@dataclass
class StepResult:
    id: str
    tool: str
    status: str
    blocking: bool = True
    scope: str = "project"
    version: str | None = None
    duration: float = 0.0
    evidence: str = ""
    findings: list[Finding] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    artifacts: list[str] = field(default_factory=list)

    @property
    def fails_run(self) -> bool:
        return self.blocking and self.status in (FAIL, UNAVAILABLE)


# ---------------------------------------------------------------- redaction

_SECRET_PATTERNS = [
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"sq[pau]_[A-Za-z0-9]{20,}"),  # SonarQube tokens
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"(?i)(password|passwd|secret|token)(\s*[=:]\s*)\S+"),
]


def redact(text: str) -> str:
    for name, value in os.environ.items():
        if value and len(value) >= 8 and re.search(r"TOKEN|SECRET|PASSWORD|KEY", name):
            text = text.replace(value, "***")
    for pattern in _SECRET_PATTERNS:
        if pattern.groups >= 2:
            text = pattern.sub(lambda m: m.group(1) + m.group(2) + "***", text)
        else:
            text = pattern.sub("***", text)
    return text


# ---------------------------------------------------------------- processes


@dataclass
class ProcResult:
    code: int
    output: str
    timed_out: bool
    duration: float


def run(cmd: list[str], cwd: Path, timeout: int, env: dict[str, str] | None = None) -> ProcResult:
    start = time.monotonic()
    merged = os.environ.copy()
    if env:
        merged.update(env)
    try:
        proc = subprocess.run(cmd, cwd=cwd, env=merged, capture_output=True, text=True, timeout=timeout, check=False)
        out = (proc.stdout or "") + (proc.stderr or "")
        return ProcResult(proc.returncode, out, False, time.monotonic() - start)
    except subprocess.TimeoutExpired as exc:
        raw = exc.stdout or b""
        out = raw.decode(errors="replace") if isinstance(raw, bytes) else raw
        return ProcResult(124, out, True, time.monotonic() - start)
    except FileNotFoundError as exc:
        return ProcResult(127, str(exc), False, time.monotonic() - start)


def tool_path(name: str) -> str | None:
    """Find a console script next to the running interpreter first (the project venv), then on PATH."""
    import shutil
    import sys

    candidate = Path(sys.executable).parent / name
    if candidate.exists():
        return str(candidate)
    return shutil.which(name)


def tool_version(cmd: list[str], cwd: Path) -> str | None:
    res = run(cmd, cwd, timeout=60)
    if res.code != 0:
        return None
    match = re.search(r"\d+\.\d+(\.\d+)?", res.output)
    return match.group(0) if match else res.output.strip()[:40]


# ---------------------------------------------------------------- git


def git(root: Path, *args: str) -> str | None:
    res = run(["git", *args], root, timeout=60)
    return res.output.strip() if res.code == 0 else None


def head_sha(root: Path) -> str | None:
    return git(root, "rev-parse", "HEAD")


def is_dirty(root: Path) -> bool:
    status = git(root, "status", "--porcelain")
    return bool(status)


class BaseError(Exception):
    """An explicit base (--base / QUALITY_BASE) that git cannot resolve."""


def resolve_base(root: Path, cfg: Config, explicit: str | None) -> str | None:
    """Merge-base SHA to diff against.

    An explicit --base / QUALITY_BASE must resolve, or BaseError is raised: silently falling back to
    origin/<default> would compare HEAD with itself on main and pass every diff-based check.
    Without an explicit base: origin/<default>, then <default>, else None (whole files count).
    """
    explicit = explicit or os.environ.get("QUALITY_BASE")
    if explicit:
        sha = git(root, "merge-base", "HEAD", explicit)
        if not sha:
            raise BaseError(f"base '{explicit}' cannot be resolved in this clone (fetch more history?)")
        return sha
    branch = str(cfg.get("base.default_branch", "main"))
    for ref in (f"origin/{branch}", branch):
        sha = git(root, "merge-base", "HEAD", ref)
        if sha:
            return sha
    return None


def changed_files(root: Path, base: str | None, include_worktree: bool = True) -> list[str]:
    """Files changed since base (committed, staged, unstaged and untracked)."""
    files: set[str] = set()
    if base:
        out = (
            git(root, "diff", "--name-only", base)
            if include_worktree
            else git(root, "diff", "--name-only", base, "HEAD")
        )
        files.update(filter(None, (out or "").splitlines()))
    if include_worktree:
        out = git(root, "diff", "--name-only", "HEAD") or ""
        files.update(filter(None, out.splitlines()))
        out = git(root, "ls-files", "--others", "--exclude-standard") or ""
        files.update(filter(None, out.splitlines()))
    return sorted(files)


def staged_files(root: Path) -> list[str]:
    out = git(root, "diff", "--cached", "--name-only", "--diff-filter=ACMR") or ""
    return sorted(filter(None, out.splitlines()))


# Fixed prefixes: diff.noprefix / diff.mnemonicPrefix in the user's git config would otherwise change "+++ b/".
DIFF_PREFIXES = ("--src-prefix=a/", "--dst-prefix=b/")

_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def changed_lines(root: Path, base: str | None, prefix: str, include_worktree: bool = True) -> dict[str, set[int]]:
    """Added/modified line numbers per file under prefix, compared with base. No base: every line counts."""
    result: dict[str, set[int]] = {}
    if base is None:
        for path in (root / prefix).rglob("*.py"):
            rel = path.relative_to(root).as_posix()
            result[rel] = set(range(1, len(path.read_text(errors="replace").splitlines()) + 1))
        return result
    args = ["diff", "-U0", "--no-color", "--no-ext-diff", *DIFF_PREFIXES, base]
    if not include_worktree:
        args.append("HEAD")
    diff = git(root, *args, "--", prefix) or ""
    current: str | None = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else None
        elif current and (m := _HUNK.match(line)):
            start, count = int(m.group(1)), int(m.group(2) or "1")
            if count:
                result.setdefault(current, set()).update(range(start, start + count))
    if include_worktree:
        untracked = git(root, "ls-files", "--others", "--exclude-standard", "--", prefix) or ""
        for rel in filter(None, untracked.splitlines()):
            path = root / rel
            if path.suffix == ".py" and path.exists():
                result[rel] = set(range(1, len(path.read_text(errors="replace").splitlines()) + 1))
    return {k: v for k, v in result.items() if k.endswith(".py")}


def matches_any(path: str, patterns: list[str]) -> bool:
    for pattern in patterns:
        if fnmatch.fnmatch(path, pattern):
            return True
        if pattern.endswith("/**") and path.startswith(pattern[:-3] + "/"):
            return True
    return False


# ---------------------------------------------------------------- report


def write_report(cfg: Config, command: str, base: str | None, steps: list[StepResult], status: str) -> Path:
    cfg.reports.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "quality_version": QUALITY_VERSION,
        "command": command,
        "status": status,
        "commit": head_sha(cfg.root),
        "base": base,
        "dirty_worktree": is_dirty(cfg.root),
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "steps": [],
    }
    for step in steps:
        data = asdict(step)
        data["evidence"] = redact(step.evidence)[-4000:]
        for finding in data["findings"]:
            finding["message"] = redact(finding["message"])
        payload["steps"].append(data)
    path = cfg.reports / "results.json"
    path.write_text(json.dumps(payload, indent=2) + "\n")
    return path
