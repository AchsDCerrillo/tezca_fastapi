#!/usr/bin/env python3
"""Install or update the tezca-quality validators in a FastAPI project, idempotently.

    python3 install_validators.py --project-dir . --dry-run            # show the plan and diffs, change nothing
    python3 install_validators.py --project-dir . [options]            # apply
    python3 install_validators.py --project-dir . --check-idempotent   # apply, then fail if a 2nd run changes anything

Options:
    --python-version 3.13        default: detected from pyproject/Dockerfile/CI, else 3.13
    --source-dir app             package to validate (default app; ask the user for non-Tezca layouts)
    --sonar-key KEY              SonarQube project key (default: the project folder name)
    --codeowners "@user"         owners for the protected policy paths (CODEOWNERS is skipped without it)
    --agent-hooks claude,codex   opt-in agent hooks (default: none)
    --git-hooks                  opt-in: wire pre-commit (quick) and pre-push (check) through pre-commit
    --replace PATH               allow replacing an existing file that the kit does not manage (repeatable)
    --weekly-cron "M H * * 0"    default: a stable Sunday 01:00-03:59 Mexico City slot derived from the repo name
    --json                       machine-readable plan on stdout

Never regenerates the app, never deletes files, never lowers thresholds. Files it does not manage are merged
(text blocks with markers) or reported as CONFLICT until --replace is given.
"""

from __future__ import annotations

import argparse
import difflib
import functools
import hashlib
import json
import re
import shutil
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent / "assets" / "kit"
MARKER = "managed-by: tezca-quality"
QUALITY_PINS = {"pytest-cov": "7.1.0", "import-linter": "2.17", "mutmut": "3.10.0"}
BASE_PINS = {"pytest": "9.1.1", "ruff": "0.16.10", "mypy": "2.4.0"}
MANIFEST = "tools/quality/install-manifest.json"
BLOCK_START, BLOCK_END = "<!-- tezca-quality:start -->", "<!-- tezca-quality:end -->"

KIT_FILES = [  # (kit path, project path, needs --codeowners)
    ("quality", "quality", False),
    ("quality.toml", "quality.toml", False),
    ("tools/quality/__init__.py", "tools/quality/__init__.py", False),
    ("tools/quality/common.py", "tools/quality/common.py", False),
    ("tools/quality/architecture.py", "tools/quality/architecture.py", False),
    ("tools/quality/steps.py", "tools/quality/steps.py", False),
    ("tools/quality/cli.py", "tools/quality/cli.py", False),
    ("tools/quality/agent_hook.py", "tools/quality/agent_hook.py", False),
    (".github/workflows/ci.yml", ".github/workflows/ci.yml", False),
    (".github/workflows/weekly.yml", ".github/workflows/weekly.yml", False),
    (".github/workflows/integration.yml", ".github/workflows/integration.yml", False),
    (".github/dependabot.yml", ".github/dependabot.yml", False),
    ("sonar-project.properties", "sonar-project.properties", False),
    (".github/CODEOWNERS", ".github/CODEOWNERS", True),
]

AGENTS_BLOCK = f"""{BLOCK_START}
## Quality contract (tezca-quality)

- Architecture: router -> service -> repository -> dao/datasource (rule ids FAST-ARCH-001..014).
- Before you finish a change, run `./quality check` and fix what it reports by rule id, file and line.
  It runs ruff, ruff format, mypy, the architecture rules, import contracts, unit tests without Docker,
  coverage of changed lines (80%), mutation testing (60%, measured) and dependency/policy checks.
- Fix code or tests. Do not edit `quality.toml`, `quality-baseline.json`, `tools/quality/`, workflows,
  quality settings in `pyproject.toml` or `CODEOWNERS`, and do not add skips to get green.
- After two failed correction rounds, stop and report what still fails. CI runs the same checks.
{BLOCK_END}
"""

PYPROJECT_TABLES = {
    "tool.coverage.run": """[tool.coverage.run]
branch = true
relative_files = true      # coverage.xml paths stay relative (SonarQube, diff coverage)
source = ["{src}"]
""",
    "tool.coverage.report": """[tool.coverage.report]
skip_empty = true
exclude_also = ["if TYPE_CHECKING:", "raise NotImplementedError"]
""",
    "tool.importlinter": """[tool.importlinter]
root_packages = ["{src}"]

[[tool.importlinter.contracts]]
name = "[FAST-ARCH-020] app/core never imports the router registry"
type = "forbidden"
source_modules = ["{src}.core"]
forbidden_modules = ["{src}.app_router"]
""",
    "tool.mutmut": """[tool.mutmut]
source_paths = ["{src}/"]
also_copy = ["main.py", "alembic.ini", "sql/"]
pytest_add_cli_args_test_selection = ["tests/", "-m", "not integration"]
pytest_add_cli_args = ["-p", "no:cacheprovider", "-q"]
process_isolation = "fork"   # switch to "forkserver" if forked workers crash (macOS, grpc, gevent)
""",
}

PRECOMMIT_BLOCK = """  # tezca-quality (managed): quick checks on staged files, the full check before every push
  - repo: local
    hooks:
      - id: tezca-quality-quick
        name: tezca-quality quick (staged files)
        entry: ./quality quick --staged
        language: system
        pass_filenames: false
        stages: [pre-commit]
      - id: tezca-quality-check
        name: tezca-quality check (before push)
        entry: ./quality check --pre-push
        language: system
        pass_filenames: false
        always_run: true
        stages: [pre-push]
"""


@dataclass
class Action:
    path: str
    kind: str  # CREATE, UPDATE, UNCHANGED, CONFLICT, SKIP, NOTE
    detail: str = ""
    new: str | None = None
    old: str | None = None
    mode: int | None = None


@dataclass
class Plan:
    actions: list[Action] = field(default_factory=list)

    def add(self, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        self.actions.append(Action(*args, **kwargs))


# ---------------------------------------------------------------- manifest


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def load_manifest(root: Path) -> dict[str, str]:
    path = root / MANIFEST
    try:
        return dict(json.loads(path.read_text()).get("files", {}))
    except (OSError, ValueError):
        return {}


# ---------------------------------------------------------------- detection


def detect_python(root: Path) -> str:
    pyproject = root / "pyproject.toml"
    if pyproject.exists():
        m = re.search(r'requires-python\s*=\s*"[>=~^]*\s*(3\.\d+)', pyproject.read_text())
        if m:
            return m.group(1)
    for rel in (".python-version", "Dockerfile", ".github/workflows/ci.yml"):
        path = root / rel
        if path.exists():
            m = re.search(r"(?:python:|PYTHON_VERSION:\s*\"?|^)(3\.\d+)", path.read_text(), re.M)
            if m:
                return m.group(1)
    return "3.13"


def weekly_cron(name: str) -> str:
    h = int(hashlib.sha256(name.encode()).hexdigest(), 16)
    return f"{h % 60} {7 + (h // 60) % 3} * * 0"  # 07:00-09:59 UTC = 01:00-03:59 Mexico City (UTC-6)


# ---------------------------------------------------------------- merges


def _append_to_list(text: str, table: str, key: str, values: list[str]) -> str:
    """Append string values to `key = [...]` inside [table], single-line or multi-line, keeping comments."""
    header = re.search(rf"(?m)^\[{re.escape(table)}\]\s*$", text)
    if not header:
        return text
    end = re.search(r"(?m)^\[", text[header.end() :])
    section_end = header.end() + end.start() if end else len(text)
    section = text[header.end() : section_end]
    match = re.search(rf"(?ms)^({re.escape(key)}\s*=\s*\[)(.*?)(\])", section)
    if not match:
        return text
    inner = match.group(2)
    items = ", ".join(f'"{v}"' for v in values)
    if "\n" not in inner:
        body = inner.rstrip(", ")
        new_inner = f"{body}, {items}" if body.strip() else items
    else:
        lines = inner.rstrip().split("\n")
        # The last value line needs a trailing comma before any comment on it.
        for idx in range(len(lines) - 1, -1, -1):
            code = lines[idx].split("#", 1)[0].rstrip()
            if code.strip():
                if not code.endswith(","):
                    comment = lines[idx][len(lines[idx].split("#", 1)[0]) :]
                    lines[idx] = code + "," + (" " + comment if comment else "")
                break
        indent = re.match(r"\s*", lines[-1] if lines[-1].strip() else "    ").group(0) or "    "
        new_inner = "\n".join(lines) + "".join(f'\n{indent}"{v}",' for v in values) + "\n"
    new_section = section[: match.start(2)] + new_inner + section[match.end(2) :]
    return text[: header.end()] + new_section + text[section_end:]


RUFF_CODES = ["T201", "DTZ003", "TID252"]


def _ruff_codes_missing(lint: dict) -> list[str]:
    have = set(lint.get("select", [])) | set(lint.get("extend-select", []))
    return [c for c in RUFF_CODES if c not in have and c[:3] not in have and c[:1] not in have and "ALL" not in have]


def merge_pyproject(text: str, src: str, plan_notes: list[str]) -> str:
    data = tomllib.loads(text) if text.strip() else {}
    out = text
    tool = data.get("tool", {})
    ruff = tool.get("ruff", {})
    # Keep the managed validator code and mutmut's copy out of the project's ruff run.
    if "ruff" in tool:
        excl = ruff.get("extend-exclude")
        needed = [p for p in ("tools/quality", "mutants") if p not in (excl or [])]
        if needed and excl is not None:
            out = _append_to_list(out, "tool.ruff", "extend-exclude", needed)
        elif needed:
            out = re.sub(
                r"(?m)^\[tool\.ruff\]\s*$",
                "[tool.ruff]\nextend-exclude = [" + ", ".join(f'"{p}"' for p in needed) + "]",
                out,
                count=1,
            )
        lint = ruff.get("lint", {})
        missing = _ruff_codes_missing(lint)
        if missing:
            if "extend-select" in lint:
                out = _append_to_list(out, "tool.ruff.lint", "extend-select", missing)
            elif "lint" in ruff:
                out = re.sub(
                    r"(?m)^\[tool\.ruff\.lint\]\s*$",
                    "[tool.ruff.lint]\nextend-select = ["
                    + ", ".join(f'"{c}"' for c in missing)
                    + "]  # tezca-quality: no print, no utcnow, absolute imports",
                    out,
                    count=1,
                )
            else:
                out += "\n[tool.ruff.lint]\nextend-select = [" + ", ".join(f'"{c}"' for c in missing) + "]\n"
        if "flake8-tidy-imports" not in lint:
            out = out.rstrip("\n") + '\n\n[tool.ruff.lint.flake8-tidy-imports]\nban-relative-imports = "all"\n'
    else:
        plan_notes.append("pyproject.toml has no [tool.ruff]: ruff runs with its defaults; consider the Tezca config")
    for dotted, block in PYPROJECT_TABLES.items():
        node = data
        for part in dotted.split("."):
            node = node.get(part, {}) if isinstance(node, dict) else {}
        if node:
            if block.format(src=src).strip() not in text:
                plan_notes.append(f"kept your existing [{dotted}]; compare it with the tezca-quality defaults")
            continue
        out = out.rstrip("\n") + "\n\n" + block.format(src=src)
    out = out if out.endswith("\n") else out + "\n"
    _verify_pyproject(out)
    return out


def _verify_pyproject(text: str) -> None:
    """Re-read the merged file: a merge that did not land is a CONFLICT, never a silent no-op."""
    data = tomllib.loads(text)
    ruff = data.get("tool", {}).get("ruff")
    if ruff is None:
        return
    excl = set(ruff.get("extend-exclude", [])) | set(ruff.get("exclude", []))
    missing = [p for p in ("tools/quality", "mutants") if p not in excl]
    codes = _ruff_codes_missing(ruff.get("lint", {}))
    if missing or codes:
        raise ValueError(
            "could not merge the ruff settings automatically (add "
            + ", ".join([*(f"extend-exclude {m}" for m in missing), *(f"extend-select {c}" for c in codes)])
            + " to pyproject.toml by hand)"
        )


def merge_requirements(text: str) -> str:
    present = {
        re.split(r"[=<>!~\[; ]", line.strip(), maxsplit=1)[0].lower()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith(("#", "-"))
    }
    adds = [f"{n}=={v}" for n, v in {**BASE_PINS, **QUALITY_PINS}.items() if n not in present]
    if not adds:
        return text
    return text.rstrip("\n") + "\n\n# Quality gates (tezca-quality)\n" + "\n".join(adds) + "\n"


def merge_makefile(text: str) -> str:
    if re.search(r"(?m)^check:.*\n\t\./quality check\s*$", text):
        return text
    new_target = "check:            ## every quality gate, same as CI (./quality check)\n\t./quality check\n"
    if re.search(r"(?m)^check:", text):
        text = re.sub(r"(?m)^check:[^\n]*\n(?:\t[^\n]*\n)*", new_target, text, count=1)
    else:
        text = text.rstrip("\n") + "\n\n" + new_target
    if "quality-weekly" not in text:
        text += "\nquality-weekly:   ## full audit: global coverage + full mutation run\n\t./quality weekly\n"
    if not re.search(r"(?m)^\.PHONY:.*\bquality-weekly\b", text):
        text = re.sub(r"(?m)^(\.PHONY:.*)$", r"\1 quality-weekly", text, count=1)
    return text


def merge_gitignore(text: str) -> str:
    adds = [p for p in ("quality-reports/", "mutants/") if not re.search(rf"(?m)^/?{re.escape(p)}\s*$", text)]
    if not adds:
        return text
    return text.rstrip("\n") + "\n\n# tezca-quality\n" + "\n".join(adds) + "\n"


def merge_precommit(text: str, notes: list[str]) -> str:
    out = text.replace("entry: ruff check --fix --force-exclude", "entry: ruff check --force-exclude")
    out = out.replace("entry: ruff format --force-exclude", "entry: ruff format --check --force-exclude")
    if "--fix" in out or re.search(r"entry:\s*ruff format(?! --check)", out):
        notes.append(".pre-commit-config.yaml still has hooks that rewrite files; review them (no silent autoformat)")
    if "default_stages" not in out:
        out = "default_stages: [pre-commit]  # file hooks run on commit; the push hook runs ./quality check\n" + out
    if "default_install_hook_types" not in out:
        out = "default_install_hook_types: [pre-commit, pre-push]\n" + out
    if "tezca-quality-quick" not in out:
        out = out.rstrip("\n") + "\n\n" + PRECOMMIT_BLOCK
    return out


def merge_agents(text: str) -> str:
    if BLOCK_START in text and BLOCK_END in text:
        return re.sub(re.escape(BLOCK_START) + r".*?" + re.escape(BLOCK_END) + r"\n?", AGENTS_BLOCK, text, flags=re.S)
    return (text.rstrip("\n") + "\n\n" if text.strip() else "") + AGENTS_BLOCK


def merge_codeowners(text: str, kit_text: str) -> str:
    body = "\n".join(line for line in kit_text.splitlines() if line and not line.startswith("#"))
    block = f"# {BLOCK_START}\n{body}\n# {BLOCK_END}\n"
    if not text.strip():
        return (
            "# Quality policy owners are managed between the tezca-quality markers; add your own lines outside.\n"
            + block
        )
    if BLOCK_START in text:
        return re.sub(r"# " + re.escape(BLOCK_START) + r".*?" + re.escape(BLOCK_END) + r"\n?", block, text, flags=re.S)
    return text.rstrip("\n") + "\n\n" + block


def hook_entries(provider: str) -> dict:
    if provider == "claude":
        cmd = 'python3 "$CLAUDE_PROJECT_DIR/tools/quality/agent_hook.py"'
    else:
        cmd = 'python3 "$(git rev-parse --show-toplevel)/tools/quality/agent_hook.py"'
    return {
        "SessionStart": [{"hooks": [{"type": "command", "command": f"{cmd} session-start", "timeout": 30}]}],
        # Larger than the hook's own 900 s budget for ./quality check, so the hook can still answer on a timeout.
        "Stop": [{"hooks": [{"type": "command", "command": f"{cmd} stop", "timeout": 960}]}],
    }


def merge_hooks_json(text: str, provider: str) -> str:
    data = json.loads(text) if text.strip() else {}
    hooks = data.setdefault("hooks", {})
    for event, groups in hook_entries(provider).items():
        existing = hooks.setdefault(event, [])
        ours = [
            h for g in existing for h in g.get("hooks", []) if "tools/quality/agent_hook.py" in h.get("command", "")
        ]
        if ours:
            for hook in ours:  # keep the user's entry, refresh the values the kit owns
                hook["timeout"] = groups[0]["hooks"][0]["timeout"]
            continue
        existing.extend(groups)
    return json.dumps(data, indent=2) + "\n"


# ---------------------------------------------------------------- plan


def build_plan(root: Path, args: argparse.Namespace) -> Plan:
    plan = Plan()
    notes: list[str] = []
    src = args.source_dir
    name = root.name
    values = {
        "PYTHON_VERSION": args.python_version or detect_python(root),
        "SONAR_PROJECT_KEY": args.sonar_key or name,
        "PROJECT_NAME": name,
        "WEEKLY_CRON": args.weekly_cron or weekly_cron(name),
        "CODEOWNERS": args.codeowners or "",
    }

    if not (root / src).is_dir():
        plan.add(src, "CONFLICT", f"source folder '{src}/' not found: ask the user which package holds the app")
    if not ((root / src / "core").is_dir() and (root / src / "app_router.py").exists()):
        plan.add(
            src,
            "NOTE",
            "not a standard Tezca layout (app/core + app/app_router.py): confirm the layer mapping "
            "with the user before enforcing FAST-ARCH rules; record exceptions in the baseline",
        )

    manifest = load_manifest(root)
    installed: dict[str, str] = {}
    for kit_rel, rel, needs_owner in KIT_FILES:
        kit_text = (KIT / kit_rel).read_text()
        rendered = re.sub(r"\{\{([A-Z_]+)\}\}", lambda m: values.get(m.group(1), m.group(0)), kit_text)
        if kit_rel == "quality.toml" and src != "app":
            rendered = rendered.replace('source_dir = "app"', f'source_dir = "{src}"')
        if kit_rel == "sonar-project.properties" and src != "app":
            rendered = rendered.replace("sonar.sources=app,main.py", f"sonar.sources={src}")
        dest = root / rel
        mode = 0o755 if rel == "quality" else None
        if needs_owner and not args.codeowners:
            plan.add(rel, "SKIP", "no --codeowners given: ask the user who reviews policy changes")
            continue
        if rel == ".github/CODEOWNERS":
            # Always a marked block, so owners the team adds per folder survive every reinstall.
            current = dest.read_text() if dest.exists() else ""
            merged = merge_codeowners(current, rendered)
            kind = "UNCHANGED" if merged == current else ("UPDATE" if current else "CREATE")
            plan.add(rel, kind, "managed block", merged, current or None)
            continue
        if not dest.exists():
            plan.add(rel, "CREATE", "", rendered, None, mode)
            if kit_rel != "quality.toml":  # approved policy, never tracked or replaced
                installed[rel] = sha256(rendered)
            continue
        current = dest.read_text()
        if kit_rel == "quality.toml":
            # quality.toml holds approved policy (thresholds, blocking flags): never overwrite it.
            plan.add(rel, "UNCHANGED", "" if current == rendered else "approved policy kept as is")
            continue
        recorded = manifest.get(rel)
        if current == rendered:
            plan.add(rel, "UNCHANGED")
            installed[rel] = sha256(rendered)
        elif recorded and recorded == sha256(current):
            # Exactly what the kit installed last time: safe to update.
            plan.add(rel, "UPDATE", "managed file", rendered, current, mode)
            installed[rel] = sha256(rendered)
        elif rel in args.replace:
            plan.add(rel, "UPDATE", "replacing a changed file (approved with --replace)", rendered, current, mode)
            installed[rel] = sha256(rendered)
        elif MARKER in current or rel.startswith("tools/quality/") or rel == "quality":
            plan.add(
                rel,
                "CONFLICT",
                "changed since tezca-quality installed it (a team edit or a Dependabot update): show the diff to "
                f"the user; rerun with --replace {rel} if they approve",
                rendered,
                current,
            )
        else:
            plan.add(
                rel,
                "CONFLICT",
                "exists and is not managed by tezca-quality: show the diff to the user; rerun "
                f"with --replace {rel} if they approve",
                rendered,
                current,
            )

    # Record what the kit wrote, so the next run can tell its own files from files the team changed.
    if installed:
        manifest_text = (
            json.dumps(
                {
                    "comment": "sha256 of each file as tezca-quality installed it (managed)",
                    "files": dict(sorted(installed.items())),
                },
                indent=2,
            )
            + "\n"
        )
        dest = root / MANIFEST
        current_manifest = dest.read_text() if dest.exists() else None
        if current_manifest == manifest_text:
            plan.add(MANIFEST, "UNCHANGED")
        else:
            plan.add(MANIFEST, "UPDATE" if current_manifest else "CREATE", "", manifest_text, current_manifest)

    # merged files
    merges = [
        ("pyproject.toml", lambda t: merge_pyproject(t, src, notes), True),
        ("requirements-dev.txt", merge_requirements, False),
        ("Makefile", merge_makefile, False),
        (".gitignore", merge_gitignore, True),
        ("AGENTS.md", merge_agents, True),
    ]
    if args.git_hooks:
        merges.append((".pre-commit-config.yaml", lambda t: merge_precommit(t, notes), True))
    else:
        notes.append("git hooks not wired (opt-in --git-hooks): pre-commit quick / pre-push check")
    providers = [p for p in (args.agent_hooks or "").split(",") if p]
    for provider in providers:
        rel = ".claude/settings.json" if provider == "claude" else ".codex/hooks.json"
        merges.append((rel, functools.partial(merge_hooks_json, provider=provider), True))
    if not providers:
        notes.append("agent hooks not installed (opt-in --agent-hooks claude,codex)")
    for rel, fn, create in merges:
        dest = root / rel
        if not dest.exists() and not create:
            plan.add(rel, "SKIP", "file not present")
            continue
        current = dest.read_text() if dest.exists() else ""
        try:
            merged = fn(current)
        except (ValueError, tomllib.TOMLDecodeError) as exc:
            plan.add(rel, "CONFLICT", str(exc))
            continue
        if merged == current:
            plan.add(rel, "UNCHANGED")
        else:
            plan.add(rel, "UPDATE" if current else "CREATE", "merged", merged, current)

    conftest = root / "tests" / "conftest.py"
    if conftest.exists() and "TEST_SKIP_DB" not in conftest.read_text():
        notes.append(
            "tests/conftest.py does not honour TEST_SKIP_DB: unit runs may try to start a database. "
            "Copy the guard from the start-fast-api template conftest (with the user's approval)"
        )
    ci_old = root / ".github" / "workflows" / "ci.yml"
    if ci_old.exists() and "services:" in ci_old.read_text() and MARKER not in ci_old.read_text():
        notes.append(
            "the existing ci.yml runs integration tests/Docker; the managed ci.yml keeps them out of the "
            "required CI and integration.yml offers them manually"
        )
    release = root / ".github" / "workflows" / "release.yml"
    if release.exists() and "verify-sha" not in release.read_text():
        notes.append(
            "release.yml does not verify that the tagged SHA passed quality-gate on main; add the "
            "verify-sha job from references/quality.md (not changed automatically)"
        )
    for note in notes:
        plan.add("-", "NOTE", note)
    return plan


def apply(root: Path, plan: Plan) -> None:
    for action in plan.actions:
        if action.kind not in {"CREATE", "UPDATE"} or action.new is None:
            continue
        dest = root / action.path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(action.new)
        if action.mode:
            dest.chmod(action.mode)


def show(plan: Plan, diffs: bool) -> None:
    order = {"CONFLICT": 0, "CREATE": 1, "UPDATE": 2, "SKIP": 3, "NOTE": 4, "UNCHANGED": 5}
    for a in sorted(plan.actions, key=lambda a: (order.get(a.kind, 9), a.path)):
        print(f"{a.kind:<9} {a.path}" + (f"  - {a.detail}" if a.detail else ""))
        if diffs and a.kind in {"UPDATE", "CONFLICT"} and a.new is not None and a.old is not None:
            diff = difflib.unified_diff(
                a.old.splitlines(), a.new.splitlines(), f"a/{a.path}", f"b/{a.path}", lineterm="", n=2
            )
            for line in list(diff)[:120]:
                print("    " + line)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project-dir", type=Path, default=Path.cwd())
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--check-idempotent", action="store_true")
    p.add_argument("--python-version")
    p.add_argument("--source-dir", default="app")
    p.add_argument("--sonar-key")
    p.add_argument("--codeowners")
    p.add_argument("--agent-hooks", default="")
    p.add_argument("--git-hooks", action="store_true")
    p.add_argument("--replace", action="append", default=[])
    p.add_argument("--weekly-cron")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    root = args.project_dir.resolve()
    if not root.is_dir():
        print(f"project dir not found: {root}", file=sys.stderr)
        return 2

    plan = build_plan(root, args)
    if args.json:
        print(json.dumps([{"path": a.path, "kind": a.kind, "detail": a.detail} for a in plan.actions], indent=2))
    else:
        show(plan, diffs=args.dry_run)
    conflicts = [a for a in plan.actions if a.kind == "CONFLICT"]
    if args.dry_run:
        return 1 if conflicts else 0
    if conflicts:
        print(f"\n{len(conflicts)} conflict(s): nothing written. Resolve them with the user first.", file=sys.stderr)
        return 1
    apply(root, plan)
    if args.check_idempotent:
        again = build_plan(root, args)
        changed = [a for a in again.actions if a.kind in {"CREATE", "UPDATE", "CONFLICT"}]
        if changed:
            print("NOT idempotent: " + ", ".join(f"{a.kind} {a.path}" for a in changed), file=sys.stderr)
            return 1
        print("idempotent: a second run changes nothing")
    if shutil.which("git") and not (root / ".git").exists():
        print("note: not a git repository yet; diff coverage, policy and hooks need git")
    return 0


if __name__ == "__main__":
    sys.exit(main())
