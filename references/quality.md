# Quality contract (tezca-quality)

Every Tezca FastAPI project carries the same executable quality gate. The conventions in `architecture.md`,
`testing.md` and the layer references are turned into checks with stable rule ids, so an agent (or a person)
gets "FAST-ARCH-001 app/product/product_router.py:21" instead of "please follow the architecture".

**Local first, CI enforced.** Agents run `./quality check` before they finish; a Stop hook and the git
pre-push hook run it too. None of that is the final barrier: CI runs the same validators on every pull request
and its `quality-gate` check is what a branch ruleset should require.

## Table of contents
1. Commands
2. What runs where
3. Rule catalogue
4. Unit tests, coverage and mutation
5. Reports
6. Policy and protection
7. SonarQube
8. Release verification
9. Limits (what this does not do)

## 1. Commands

`./quality <command>` is a versioned wrapper at the project root (`tools/quality/` holds the code). It finds
the project root by its own location, uses `$VIRTUAL_ENV`, then `.venv/`, then `python3`
(`QUALITY_PYTHON=/path/to/python` overrides), and returns 0 (pass), 1 (a blocking check failed or was
UNAVAILABLE), 2 (usage) or 3 (another run holds this worktree's lock).

| Command | What it does |
|---|---|
| `quick [--staged \| FILES]` | ruff lint + ruff format check + architecture. Used by the pre-commit hook on staged files. |
| `architecture` | AST layer rules (FAST-ARCH-001..014) + import-linter contracts. |
| `test` | Unit tests only, without Docker or a database (`TEST_SKIP_DB=1 pytest -m "not integration"`), JUnit + coverage XML. |
| `coverage` | `test` + coverage of the lines changed since the merge-base (gate: 80%). |
| `mutation [--full]` | mutmut on the functions changed since the merge-base (or everything). |
| `snapshots` | NOT_APPLICABLE for a backend (no UI). |
| `dependencies` | Pins, duplicates, `-r requirements.txt`, Dependabot coverage, `pip check`. |
| `policy` | Protected policy files changed, test files deleted, new skip/xfail/no-cover. |
| `check [--pre-push]` | Everything above for the local change. Agents run this before they finish. |
| `ci --base SHA` | Same as `check` for a PR or a main commit. Never fixes code. A `--base` (or `QUALITY_BASE`) that does not resolve exits 2. |
| `weekly` | Full suite on main: global coverage (informative), full mutation run, dependencies. |
| `fix` | Explicit autofix (`ruff check --fix` + `ruff format`). Never part of a verify run. |
| `baseline` | Records the current architecture violations in `quality-baseline.json` (protected; needs review). |

Make targets delegate: `make check` runs `./quality check`; `make quality-weekly` runs `./quality weekly`.

## 2. What runs where

| Where | Trigger | Command | Notes |
|---|---|---|---|
| Agent (Claude Code, Codex) | `SessionStart` | context only | Adds this contract to the agent's context. |
| Agent | `Stop`, only when app/tests/config changed | `./quality check` | Blocks the stop with the failures, at most 2 correction rounds, then the agent must report what still fails. Never runs for answers without changes. |
| git (pre-commit framework) | commit | `./quality quick --staged` | No autoformat: hooks only check. |
| git | push | `./quality check --pre-push` | Refuses uncommitted tracked changes so the result matches what is pushed. |
| CI `ci.yml` | PR opened/synchronize/reopened/labeled, push to main, manual | `./quality ci --base <base>` | Self-hosted `[self-hosted, linux, x64, tezca-quality]`; required check `quality-gate`. |
| CI `weekly.yml` | Sunday 01:00-03:59 Mexico City (per-repo offset) | `./quality weekly` + Sonar | Reports regressions, never merges. |
| CI `integration.yml` | manual | `pytest -m integration` + Docker build | GitHub-hosted; optional, outside the required CI. |

Hooks are opt-in when a project is set up (`add-validators` asks). Other agents get the same contract
through the `AGENTS.md` block and the git hooks, without hook parity.

## 3. Rule catalogue

Layer of a module = its file name: `*_router.py`, `*_service.py`, `*_repository.py`, `*_dao.py`,
`*_datasource.py`, `*_jobs.py`, `model/*_model_db.py`, `model/*_model_domain.py`; `app/core/**` is core.
Nested features (`app/project/api_key/`) follow the same names.

| Id | Rule | Usual fix |
|---|---|---|
| FAST-ARCH-001 | A router imports a dao, repository, datasource or model_db module. | Call the feature's service; expose enums through the domain model. |
| FAST-ARCH-002 | A service uses a dao or datasource outside its `build_*`/`get_*` factory. | Add the method to the repository. The factory may still build the DAO to wire the repository. |
| FAST-ARCH-003 | A router or service runs session calls (`execute`, `scalars`, `commit`, `flush`, `rollback`). | Move the query to dao + repository. |
| FAST-ARCH-004 | A dao imports or uses a session. | DAOs return statements; the repository executes them. |
| FAST-ARCH-005 | A repository commits. | `flush()` only; the request session (or `session_scope()`) commits. |
| FAST-ARCH-006 | A lower layer imports an upper one (repository → service, dao → repository, model_db → model_domain, …). | Invert the dependency; pass data down, not modules up. |
| FAST-ARCH-007 | `app/core` imports a feature (only `core/model_registry.py` may import `*_model_db`). | Core stays generic; features depend on core, never the reverse. |
| FAST-ARCH-008 | A service raises or imports `HTTPException`. | Raise a domain exception from `app/core/exceptions.py`. |
| FAST-ARCH-009 | dao/repository/datasource/model imports `fastapi` or `starlette`. | Keep HTTP types in routers (services may read `Request`). |
| FAST-ARCH-010 | An external SDK (boto3, redis, stripe, httpx, requests, …) is imported outside a datasource or `app/core`. | Wrap it in a core client or the feature datasource. The list lives in `quality.toml`. |
| FAST-ARCH-011 | `include_router` outside `app/app_router.py` (main.py may only include `app.app_router`). | Register the feature router in `app/app_router.py`. |
| FAST-ARCH-012 | Import cycle between app modules (module-level imports, `TYPE_CHECKING` excluded). | Break the cycle by moving shared types down a layer. |
| FAST-ARCH-013 | A module inside a feature folder does not follow `<feature>_<layer>.py`. | Rename it, or ask a human to add the name to `allowed_feature_modules`. |
| FAST-ARCH-014 | A jobs module uses dao/repository/datasource directly. | Call `build_<feature>_service(session)` inside `session_scope()`. |
| FAST-ARCH-020 | import-linter contract: `app.core` never imports `app.app_router`. | Same as 007. |
| FAST-STYLE-001/002/003 | ruff T201 (`print`), DTZ003 (`datetime.utcnow`), TID252 (relative import). | Logger, `datetime.now(UTC)`, absolute imports. |
| RUFF-&lt;code&gt; | Any other ruff rule from `pyproject.toml`. | Fix the code (`./quality fix` for safe autofixes). |
| FAST-FMT-001 | File not formatted. | `./quality fix`. |
| FAST-TYPE-001 | mypy error. | Fix the types; do not add `# type: ignore` to pass. |
| FAST-TEST-001 | A unit test failed. | Decide whether the code or the test is wrong; never weaken the assertion to pass. |
| FAST-TEST-002 | No unit tests collected. | Add unit tests (DAO, service, router mapping). |
| FAST-COV-001 | Changed executable lines below 80% covered by unit tests. | Test the new branches; router lines are covered by router mapping tests (see `testing.md`). |
| FAST-MUT-001 | Mutation score below the threshold. | Add assertions that would fail if the logic changed (boundaries, error branches). |
| FAST-MUT-002 | A surviving mutant (`mutmut show <name>` prints the change). | Same; equivalent mutants are excluded only with a human-approved justification. |
| FAST-MUT-003 | Mutants timed out or errored. | Infrastructure, not test quality; reported separately and never counted as killed. |
| FAST-DEP-001..004 | Unpinned requirement, Dependabot gap, `pip check` failure, duplicate/missing `-r requirements.txt`. | Pin with `==`; keep one source per package. |
| FAST-POL-001 | A protected policy file changed. | Revert, or get a human to approve (PR label `quality-policy-approved`). |
| FAST-POL-002 | A test file was deleted. | Restore it, or get approval. |
| FAST-POL-003 | A new `skip`/`xfail`/`pytest.skip()`/`# pragma: no cover`. | Fix the cause instead; approval needed to keep it. |
| FAST-INFRA-001/002 | A tool timed out or crashed. | Never a pass; fix the environment or raise the timeout with approval. |

## 4. Unit tests, coverage and mutation

- **Selection:** unit = every test not marked `integration`. The template `conftest.py` marks any test that uses
  `db_session` or `client` as `integration` automatically and skips the database when `TEST_SKIP_DB=1`.
- **Coverage:** `pytest-cov` with branch coverage, `relative_files = true` so paths stay `app/...` for Sonar.
  The gate is the coverage of *changed* executable lines since the merge-base (80%, Backend profile). Global
  coverage is informative and only reported weekly. No changed executable lines = NOT_APPLICABLE, not 100%.
- **Mutation:** mutmut 3.10, `[tool.mutmut]` in `pyproject.toml`. PR/local runs mutate only the functions and
  methods whose lines changed (`module.x_func__mutmut_*`, `module.xǁClassǁmethod__mutmut_*`); weekly runs
  everything. mutmut works on a copy in `mutants/`, never on the worktree.
  Score = killed / (killed + survived + no tests). Timeouts, segfaults and suspicious results are reported
  apart and never counted as killed. Initial threshold 60% and **non-blocking** (`[mutation] blocking = false`)
  until a human approves the measured baseline; then flip it in `quality.toml`.
  `process_isolation = "fork"` is the default; use `"forkserver"` if forked workers crash (macOS, grpc).

## 5. Reports

`quality-reports/` (git-ignored) holds `results.json`, `junit.xml` and `coverage.xml`; `mutants/` holds
mutmut's data. `results.json`:

```json
{
  "schema_version": "1.0", "quality_version": "1.0.0", "command": "ci", "status": "FAIL",
  "commit": "<HEAD sha>", "base": "<merge-base sha>", "dirty_worktree": false, "generated_at": "...",
  "steps": [
    {"id": "architecture", "tool": "tezca-ast", "status": "FAIL", "blocking": true, "scope": "project",
     "version": null, "duration": 0.3, "evidence": "...", "metrics": {"violations": 1, "baselined": 0},
     "artifacts": [], "findings": [{"rule_id": "FAST-ARCH-001", "message": "...", "path": "app/x.py", "line": 21}]}
  ]
}
```

Statuses: `PASS`, `FAIL`, `NOT_APPLICABLE` (nothing to check, with the reason), `UNAVAILABLE` (the tool could
not run). UNAVAILABLE on a blocking step fails the run. Evidence is redacted (tokens, passwords, env secrets).

## 6. Policy and protection

Protected (list in `quality.toml` → `[policy] protected`): `quality`, `quality.toml`, `quality-baseline.json`,
`tools/quality/**`, `.github/**`, `sonar-project.properties`, `.pre-commit-config.yaml`, `pyproject.toml`,
every `conftest.py`, the alternative tool configs (`ruff.toml`/`.ruff.toml` anywhere, `mypy.ini`, `pytest.ini`,
`setup.cfg`, `tox.ini`, `.coveragerc`, `.importlinter`) and the agent hooks (`.claude/settings.json`,
`.codex/**`). Agents fix code and tests; they never change these to get green. The baseline counts each
fingerprint, so a second copy of a baselined violation is a new violation.

In CI the approval is the `quality-policy-approved` label: on a pull request it is read from the event, and on
a push to `main` the job looks up the merged PR of that commit (`pull-requests: read`) and checks its labels.

Enforcement layers, from weakest to strongest:
1. `./quality policy` (local and CI): fails on protected changes unless approved.
2. CODEOWNERS for the same paths (generated when `add-validators` gets an owner).
3. A branch ruleset on `main`: require PRs, the `quality-gate` status check, code-owner review, no bypass for
   agent identities. CODEOWNERS alone does not block anything; rulesets on private repositories depend on the
   GitHub plan. If the plan does not allow them, report it and keep merging manually; do not claim enforcement.

Tokens stay separate: Sonar analysis token (`SONAR_TOKEN`, per project), agent credentials and release
credentials are different secrets. None is written into templates, hooks or logs.

## 7. SonarQube

SonarQube Community at `https://sonar.home.tezcacode.com` (installed 26.12.0.136340), private project, stable
key per repo. Admin provisioning is separate from the agent: create the project, assign gate **Tezca Backend**
(new code: coverage ≥ 80%, duplication ≤ 3%, 0 new issues, hotspots reviewed) and profile **Tezca Python**
(inherits *Sonar way extended*), generate the project's analysis token, set secret `SONAR_TOKEN`, variable
`SONAR_HOST_URL` and variable `SONAR_ENABLED=true`.

Community analyses `main` after merge and weekly only. Pull requests are **not** analysed by Sonar and there is
no Sonar PR gate; the PR gate is CI (`quality-gate`: linters, architecture, diff coverage, mutation). The scan
waits for the real quality gate (`sonar.qualitygate.wait=true`, 600 s timeout); an upload alone is not success.
PR analysis may come later only after validating a branch plugin for the exact Sonar version (not installed
automatically).

## 8. Release verification

Releases build on GitHub-hosted runners and must not repeat the whole battery, but they must prove that the
exact SHA being released passed `quality-gate` and is on `main`. The start-fast-api `release.yml` has this job;
for an existing project add it before the build job (and `needs: verify-sha` on the build):

```yaml
  verify-sha:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      checks: read
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          fetch-depth: 0
          persist-credentials: false
      - name: Tag commit is on main and passed quality-gate
        env:
          GH_TOKEN: ${{ github.token }}
          SHA: ${{ github.sha }}
          DEFAULT_BRANCH: ${{ github.event.repository.default_branch }}
        run: |
          git merge-base --is-ancestor "$SHA" "origin/$DEFAULT_BRANCH" || { echo "::error::$SHA is not on $DEFAULT_BRANCH"; exit 1; }
          # A previous release's own commit ([skip ci], so no quality-gate) only rewrites "# release-image"
          # lines in docker-compose.<env>.yml. Check what it changed, not its message, and verify its parent.
          checked="$SHA"
          for _ in $(seq 1 20); do
            files=$(git diff-tree --no-commit-id --name-only -r "$checked")
            parents=$(git rev-list --parents -n 1 "$checked" | wc -w)
            other=$(git diff -U0 "$checked^" "$checked" -- 'docker-compose.*.yml' 2>/dev/null | grep -E '^[+-] ' | grep -v 'release-image' || true)
            if [ "$parents" -eq 2 ] && [ -n "$files" ] && ! echo "$files" | grep -qvE '^docker-compose\.(dev|prod)\.yml$' && [ -z "$other" ]; then
              echo "$checked only updates release image tags; checking its parent"
              checked=$(git rev-parse "$checked^")
            else
              break
            fi
          done
          conclusion=$(gh api "repos/$GITHUB_REPOSITORY/commits/$checked/check-runs?check_name=quality-gate" --jq '[.check_runs[] | .conclusion] | first // "missing"')
          [ "$conclusion" = "success" ] || { echo "::error::quality-gate on $checked is '$conclusion'"; exit 1; }
```

Protect release tags with a tag ruleset and production with a GitHub environment that needs approval. Never
deploy production without that approval, and never open ports to reach a private server.

## 9. Limits (what this does not do)

- Out of scope: integration tests in the required CI, Testcontainers in CI, E2E, CodeQL, secret scanning,
  Gitleaks, Docker on the quality runner, test databases and a daily nightly.
- Hooks are not a sandbox. `PreToolUse` path protection is not installed by default.
- The self-hosted runner is persistent: CI skips pull requests from forks, keeps `contents: read`, never uses
  `pull_request_target`, and checks out without persisted credentials. Restrict the runner group to
  authorised private repositories. The Simplarix runner PAT is not a job secret; protect and rotate it.
- Dependabot replaces no scanner; it opens weekly update PRs and GitHub security updates/alerts are enabled in
  repository settings. Nothing is auto-merged.
