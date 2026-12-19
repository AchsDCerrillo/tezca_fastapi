---
name: add-validators
description: Install or update the Tezca quality gate (tezca-quality) in a FastAPI project - an executable `./quality` wrapper with architecture rules by id (FAST-ARCH-xxx: router → service → repository → dao/datasource), ruff + format + mypy, import-linter contracts, unit tests without Docker, coverage of changed lines, mutmut mutation testing, dependency and policy checks, JSON reports, agent hooks (Claude Code / Codex Stop + SessionStart), git pre-commit/pre-push hooks, GitHub Actions CI on the tezca-quality self-hosted runner, a weekly audit, Dependabot, SonarQube config and CODEOWNERS. Idempotent, with a dry run, and it never regenerates the app or lowers a gate. Use this skill whenever the user wants validators, quality gates, linters, coverage, mutation testing, Sonar, CI checks, "make the agents follow the architecture", "clean code enforcement", "add the checks to this repo", or wants an existing FastAPI project brought up to the Tezca quality standard - even if they only say "add CI" or "add quality".
---

# add-validators

This is the entry point for existing projects; `start-fast-api` runs the same installer for new ones. The goal
is that structure and clean code are *checked*, not just described: every convention in the references turns
into a rule id an agent can read, fix and re-run, and CI enforces the same thing so skipping a local hook
changes nothing.

**Read first:** `quality.md` in `${CLAUDE_PLUGIN_ROOT}/references/` (`../../references/` from this skill's base directory): the commands, the rule catalogue, the report format and the protection model. Skim
`architecture.md` §2 if the project might not follow the Tezca layout.

**Installer:** `scripts/install_validators.py` in this skill (`<skill>` below is this skill's base directory). It copies the kit from `assets/kit/` and merges
text blocks into the project's own files. Run it with the project's Python 3.11+ (`python3`).

## Step 1: Inspect the project
Look before changing anything, because the plan you show the user is only as good as this inventory:
- Layout: `app/core/`, `app/app_router.py`, feature folders and their file names. If the app lives elsewhere,
  or layers are named differently, the FAST-ARCH rules would flag everything; ask the user for the mapping
  (which package, which names) before enforcing them, and pass `--source-dir`.
- Python version (pyproject, Dockerfile, CI), `requirements*.txt` or a lock file, `Makefile`,
  `.pre-commit-config.yaml`, `.github/workflows/*`, `tests/conftest.py`, existing `quality.toml`.
- Whether it is a git repository (diff coverage, policy and hooks need git) and the default branch name.

## Step 2: Dry run and show the plan
```bash
python3 <skill>/scripts/install_validators.py --project-dir . --dry-run [--codeowners @owner] [--agent-hooks claude,codex] [--git-hooks]
```
It prints CREATE / UPDATE / UNCHANGED / CONFLICT / SKIP / NOTE per file, with diffs. Then ask the user, in one
message:
1. **CONFLICTs:** files the kit would replace but does not manage (typically an old `ci.yml`). Show the diff
   and what changes: integration tests and the Docker build move to the optional `integration.yml`, the
   required CI runs on `[self-hosted, linux, x64, tezca-quality]`. Replace only with their yes (`--replace PATH`).
2. **Hooks (opt-in):** agent hooks for Claude Code and/or Codex (`--agent-hooks`), git hooks through pre-commit
   (`--git-hooks`). Explain that the Stop hook runs `./quality check` only after code changes and allows two
   correction rounds. Codex asks to review and trust new hooks with `/hooks`.
3. **CODEOWNERS owner** for the protected policy paths (`--codeowners @user-or-team`); without it the file is
   skipped and the report says so.
4. **Sonar key** if it should differ from the folder name (`--sonar-key`).

Destructive or policy changes (replacing files, lowering nothing, new owners) need that yes. Additive merges
(new files, marked blocks, pins for missing tools) are shown in the plan and applied together.

## Step 3: Apply
```bash
python3 <skill>/scripts/install_validators.py --project-dir . [same options] --check-idempotent
pip install -r requirements-dev.txt        # inside the project's virtualenv
pre-commit install                         # only if --git-hooks was chosen (installs commit + push hooks)
```
`--check-idempotent` applies, then plans again and fails if a second run would change anything. Never edit the
managed files by hand to make the installer pass; fix the installer input instead.

## Step 4: Measure the baseline before anything blocks
Run the checks and read the result before calling the setup done:
```bash
./quality check            # local change vs merge-base with main
./quality weekly           # whole project: global coverage, full mutation run (can take minutes)
```
- **New project:** everything should pass. If it doesn't, fix the generated code, not the gate.
- **Existing project:** expect findings. Report them grouped by rule id. Architecture debt can be recorded
  with `./quality baseline` (writes `quality-baseline.json`): only with the user's explicit approval, because
  it is a protected policy file, and with a remediation note. New code is still held to every rule. Never add
  exclusions silently and never lower a threshold to get green.
- Mutation stays **non-blocking** (`[mutation] blocking = false`) until the user approves the measured score.
- Diff coverage blocks at 80% from day one; global coverage is informative.

## Step 5: Report
- Files created / merged / skipped, and the conflicts the user resolved.
- The baseline: each step's status and metrics (`quality-reports/results.json`), findings by rule id.
- **Manual steps the agent cannot do** (say they are pending, not done):
  - Register/confirm the `tezca-quality` runner for the repository (organisation runner group) and test a real
    CI run; check that `actions/setup-python` works on it.
  - SonarQube provisioning by an admin (project, gate *Tezca Backend*, profile *Tezca Python*, token in
    `SONAR_TOKEN`, `SONAR_HOST_URL`, `SONAR_ENABLED=true`), then a first main analysis.
  - Branch ruleset on `main`: required check `quality-gate`, PRs required, code-owner review, no agent bypass;
    tag ruleset for releases. State whether the GitHub plan allows rulesets on this private repo.
  - Dependabot security updates and alerts in the repository settings.
  - `release.yml` without the `verify-sha` job: add it (snippet in `references/quality.md` §8) with approval.
- Next step: `/tezca-fastapi:validate-quality` is what agents use to run and fix the checks from now on.

## Re-running
The installer is idempotent. It records a sha256 of every managed file in
`tools/quality/install-manifest.json`: a managed file that still matches the manifest updates in place, one
that someone edited since the install is a CONFLICT (show the diff; overwrite only with `--replace PATH`).
Marked blocks (CODEOWNERS, `.pre-commit-config.yaml`) are replaced, lines outside them are kept, and
`quality.toml` is never overwritten because it holds approved policy. After a plugin update, run Step 2 again
and show the diff of managed files before applying.
