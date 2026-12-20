---
name: start-fast-api
description: Scaffold a new production-ready FastAPI project (or bring an existing one up to standard) using the Tezca layered architecture - app/core (pydantic-settings config, async SQLAlchemy engine, base models, domain exceptions + one JSON error format, JSON logging, request-id middleware), app/app_router.py, a pytest harness (testcontainers Postgres, rollback per test), ruff + mypy + pre-commit + Makefile, the tezca-quality gate enabled by default (./quality wrapper with architecture rules by id, unit tests without Docker, diff coverage, mutation testing, policy checks, agent and git hooks, CI on the tezca-quality runner, weekly audit, Dependabot, SonarQube config), GitHub Actions releases (on each published release - verify the SHA passed the gate, Docker build, push to Docker Hub/GHCR/ECR/any registry, and the new image tag committed into docker-compose.<env>.yml), Alembic migrations in sql/, Dockerfile, docker-compose with an automatic migrate step, .env files and a README with build/push commands. PostgreSQL by default; MySQL/SQLite on request; optional integrations (S3, R2, CloudFront, Redis, Stripe/payments, JWT security, Cognito, Secrets Manager, SES). Use this skill whenever the user wants to start, bootstrap, init, create or set up a FastAPI / Python API / backend project, asks for "the base project", "project skeleton", "core folder", or wants Docker + Alembic + config added to a FastAPI repo that lacks them - even if they don't say "scaffold".
---

# start-fast-api

Creates the foundation every other Tezca skill builds on. Once this skill has run, `add-new-feature`, `add-core` and the `work-*` skills can drop features into the project without guessing where things go.

## Where things are
- **Shared conventions:** `${CLAUDE_PLUGIN_ROOT}/references/`. This is `../../references/` relative to this skill's base directory. Read `architecture.md` before you start; it defines the tree you are about to create.
- **File templates:** `assets/templates/` in this skill. Copy them verbatim, then replace the `{{PLACEHOLDERS}}`.
- **Database-specific values:** `references/databases.md` in this skill.
- **CI/CD (release flow, registry login blocks):** `references/ci.md` in this skill.
- **Quality gate:** `quality.md` in `${CLAUDE_PLUGIN_ROOT}/references/`, and the installer `${CLAUDE_PLUGIN_ROOT}/skills/add-validators/scripts/install_validators.py`. New projects get the validators by default through that installer, the same code path existing projects use, so CI, hooks and quality config are never duplicated in this skill's templates.
- **Integration recipes:** `${CLAUDE_PLUGIN_ROOT}/references/integrations/*.md`.

## Step 1: Inspect the target directory

Work in the current working directory unless the user names another one. Run the detection commands from `architecture.md` §5.

- **Empty or new directory:** continue.
- **Existing project:** list what already exists (core files, Alembic, Docker, routers, where `Base` lives) and which pieces are missing. Ask the user whether to:
  - (a) add only the missing pieces, adapting to the existing code;
  - (b) restructure toward the Tezca layout; or
  - (c) stop.

  Never overwrite an existing file without showing the user what would change and getting a yes. Their working code matters more than template purity.

## Step 2: Ask what to build

Ask in **one** message, grouped. Offer the default for each question so the user can just say "defaults". Don't invent answers the user didn't give; a wrong guess here spreads into every later file.

1. **Project name**, plus a one-line description for the README.
2. **Database:** PostgreSQL (default), MySQL or SQLite.
3. **Integrations** to add now: S3, Cloudflare R2, CloudFront, Redis, background jobs (ARQ, needs Redis), payments (Stripe or another provider), JWT security (own auth), AWS Cognito, AWS Secrets Manager, email (SES or other), shared HTTP client for 3rd-party APIs, or none.
   For each chosen integration, ask its details in this same round (see the "Ask before writing" step in `add-core`), e.g. local MinIO or not, a Redis compose service, Secrets Manager at startup or runtime. That way add-core doesn't have to ask again.
4. **Container registry** for the README push commands and CI: AWS ECR (needs account id + region), Docker Hub (user/org), GHCR (org), or other.
5. **CI/CD:** GitHub Actions (default yes). This means `ci.yml` for PRs, plus `release.yml`, which publishes the image on each GitHub release and commits the new tag into `docker-compose.<env>.yml`. Ask:
   - whether the release pipeline is wanted (default yes);
   - whether the default branch is protected (then a `RELEASE_BOT_TOKEN` secret is needed);
   - whether the tag convention `-dev`/`-st` → dev, otherwise prod, fits, or which environments they use.
6. **Python version** for the Docker image, CI and tooling (default `3.13`).
7. **Global API prefix** (default none; e.g. `/api/v1`).
8. **Quality gate** (on by default; see `quality.md`):
   - agent hooks for Claude Code and/or Codex: a Stop hook that runs `./quality check` after code changes, with at most two correction rounds (default: Claude Code);
   - git hooks through pre-commit: quick checks on commit, the full check before push (default yes);
   - the GitHub user or team that reviews quality-policy changes (CODEOWNERS);
   - the SonarQube project key (default: the project slug).

## Step 3: Generate the files

Derive the values:
- `PROJECT_SLUG`: kebab-case for the image/compose name.
- `DATABASE_NAME`: snake_case.
- Database placeholders: from `references/databases.md`.
- `FASTAPI_VERSION`: from the templates' `requirements.txt`.

Copy every file under `assets/templates/` to the project, keeping relative paths:

```
main.py  alembic.ini  requirements.txt  requirements-dev.txt  pyproject.toml  Makefile
Dockerfile  docker-compose.yml  README.md  .env.example  .gitignore  .dockerignore
.pre-commit-config.yaml  .github/workflows/release.yml (skip if declined)
docker-compose.prod.yml  docker-compose.dev.yml (deployment compose files the release updates)
scripts/entrypoint.sh
app/__init__.py (create empty)  app/app_router.py
app/core/{__init__,config,database,models,model_registry,logging,middleware,exceptions,error_handlers}.py
sql/env.py  sql/script.py.mako  sql/versions/.gitkeep (create empty)
tests/__init__.py (create empty)  tests/conftest.py  tests/test_health.py
```

Then:
- Replace every `{{PLACEHOLDER}}`. Afterwards, `grep -rnE "\{\{[A-Z_]+\}\}" .` must find nothing. (GitHub Actions `${{ ... }}` expressions and Mako `${...}` in `sql/script.py.mako` are legitimate; leave them.)
- **CI/CD:** follow `references/ci.md`.
  - In `release.yml`, replace the `# {{REGISTRY_LOGIN_STEPS}}` line with the chosen registry's login block.
  - Set `IMAGE_REPOSITORY` everywhere: `release.yml`, `docker-compose.{prod,dev}.yml`, README.
  - Adapt the `integration.yml` database service (installed with the quality gate) if the database isn't Postgres.
  - Add or remove environments if the user's tag convention differs.
  - Keep the `# release-image` markers in the deployment compose files; the release job rewrites only those lines.
  - If the user declined the release pipeline, skip `release.yml` and the deployment compose files.
- **Port clashes:** check the host ports are free (`lsof -i :8000`, the DB port, etc.). If one is taken, change only the host side of the compose mapping (e.g. `"18000:8000"`, or `DATABASE_PORT=55432` → `"55432:5432"`) and mention it in the README.
- Run `chmod +x scripts/entrypoint.sh`.
- Create `.env.dev` from `.env.example`, with local-friendly values (`DATABASE_HOST=localhost`, the compose host port).
- Create `.env.prod` with the same keys, `ENVIRONMENT=prod`, `DEBUG=false` and `LOG_LEVEL=INFO`. Set `DATABASE_PORT` to the engine's default (5432/3306), not the local host port. Leave `DATABASE_HOST` and every secret/password empty for the user to fill. Both files are git-ignored.
- Set `api_prefix` default in `config.py` if the user chose one.
- **README registry block:** fill `IMAGE_REPOSITORY`, `REGISTRY_LOGIN` and `CI_SECRETS`:

| Registry | `IMAGE_REPOSITORY` | `REGISTRY_LOGIN` | `CI_SECRETS` |
|---|---|---|---|
| ECR | `<account>.dkr.ecr.<region>.amazonaws.com/<slug>` | `aws ecr get-login-password --region <region> \| docker login --username AWS --password-stdin <account>.dkr.ecr.<region>.amazonaws.com`, plus a comment: `aws ecr create-repository --repository-name <slug>` (first time only) | `AWS_ROLE_ARN` (OIDC role with ECR push) |
| Docker Hub | `<user>/<slug>` | `docker login` | `DOCKERHUB_USERNAME`, `DOCKERHUB_TOKEN` |
| GHCR | `ghcr.io/<org>/<slug>` | `echo $GITHUB_TOKEN \| docker login ghcr.io -u <user> --password-stdin` | none (uses the workflow's `GITHUB_TOKEN`) |
| Other | `<host>/<path>/<slug>` | `docker login <host>` | `REGISTRY_USERNAME`, `REGISTRY_PASSWORD` |

- **Quality gate (default on):** after the files above exist, `git init` if needed and run the validator installer, so the project starts with the same gate as every other Tezca repo:
  ```bash
  python3 ${CLAUDE_PLUGIN_ROOT}/skills/add-validators/scripts/install_validators.py --project-dir . \
    --python-version <PYTHON_VERSION> --sonar-key <PROJECT_SLUG> --codeowners <owner> \
    --agent-hooks claude --git-hooks --check-idempotent
  ```
  It adds `./quality`, `tools/quality/`, `quality.toml`, `ci.yml`, `weekly.yml`, `integration.yml`, `dependabot.yml`, `sonar-project.properties`, CODEOWNERS, the `AGENTS.md` block, the hooks, and merges the quality settings into `pyproject.toml`, `requirements-dev.txt`, `Makefile`, `.gitignore` and `.pre-commit-config.yaml`. Use the answers from Step 2 for the options (drop `--agent-hooks`/`--git-hooks` if declined, drop `--codeowners` if no owner was given). Never edit the generated quality files to make a check pass.
- **Integrations:** for each chosen one, follow the `add-core` workflow (read `${CLAUDE_PLUGIN_ROOT}/skills/add-core/SKILL.md` and the matching integration reference). That workflow adds the core class, the settings, the env keys, the requirements, any compose service, and lifespan cleanup. Fill `INTEGRATIONS_LIST` in the README.

### Why these choices (so you can explain them, or adapt when asked)
- **One transaction per request:** `get_session` commits or rolls back for the whole request, so repositories only `flush`.
- **No `create_all` at startup:** Alembic owns the schema. Startup DDL can't alter tables and races with migrations.
- **The `migrate` compose service:** it runs `alembic upgrade head` from the same image before `api` starts (`service_completed_successfully`). Every `docker compose up --build` therefore applies new migrations automatically. `RUN_MIGRATIONS=true` does the same for single-container deploys.
- **The `.dockerignore` excludes `.env.*`:** secrets never get baked into images; compose and the runtime inject them.
- **Domain exceptions + `error_handlers.py`:** services raise `NotFoundError`/`ConflictError`/…, never HTTP types, so the same logic runs from routes, jobs and scripts. Every error reaches clients as `{"detail", "code", "request_id"}`.
- **Two test levels:** unit tests (DAO, service, router mapping) need no database and are what the quality gate runs everywhere; API tests run the Alembic migrations against a throwaway Postgres (testcontainers locally, the optional `integration.yml` in CI), so a broken migration still has a test. A test that uses `db_session`/`client` is marked `integration` automatically; each runs in a rolled-back transaction.
- **Quality gate by default:** conventions only hold if something checks them. `./quality check` turns the architecture into rule ids (FAST-ARCH-xxx) and adds coverage of changed lines and mutation testing, locally (agent Stop hook, pre-push) and in CI, where `quality-gate` is the required check.
- **Release pipeline:** `release.yml` refuses to publish a commit that isn't on `main` or didn't pass `quality-gate`, then builds on GitHub-hosted runners without repeating the test battery. The compose file in git records which image each environment should run; deploying is `pull && up -d` on the server, with migrations applied by the `migrate` service.
- **`session_scope()`** is the unit of work for code outside HTTP (see `${CLAUDE_PLUGIN_ROOT}/references/background_jobs.md`).
- **`model_registry.py`:** Alembic only sees models whose modules are imported, and this file is where they are imported.

## Step 4: Verify

```bash
python -m venv .venv && . .venv/bin/activate && make install     # dev deps + pre-commit (commit + push hooks)
./quality fix                                                      # explicit format of the generated files
git add -A && git commit -m "Initial Tezca FastAPI scaffold"       # the gate diffs against main
./quality check                                                    # must pass: lint, types, architecture, unit tests, coverage, policy
./quality weekly                                                   # baseline of the whole project (global coverage, full mutation run)
make test                                                          # integration tests too; needs Docker (testcontainers)
python -c "import main; print('import ok')"
```
The project needs to be a git repository (diff coverage, policy and hooks use git); ask before running `git init` or committing. pre-commit only checks files git knows about. If `./quality check` fails on generated code, fix the code (use the `validate-quality` skill); never the gate.
If Docker is running, and only with the user's go-ahead, because it starts containers:
```bash
docker compose up --build -d && sleep 5 && curl -s localhost:8000/health && curl -s localhost:8000/health/db
docker compose logs migrate | tail -5
```
Fix anything that fails before reporting.

## Step 5: Report
Finish with:
- the tree of created and modified files;
- which integrations were added;
- the `./quality check` result per step (and the weekly baseline: global coverage, mutation score), from `quality-reports/results.json`;
- the quality-gate checklist from the add-validators skill's report step: runner registration, SonarQube provisioning, branch/tag rulesets, Dependabot security updates (pending manual steps, not done);
- the commands to run next (`make run`, `make up`, `make test`, first migration);
- the CI/CD checklist from `references/ci.md`: secrets to create (Docker Hub token, `AWS_ROLE_ARN`, `RELEASE_BOT_TOKEN` if the branch is protected) and how to ship (`gh release create v0.1.0 --generate-notes`).

Suggest the natural next step: `/tezca-fastapi:add-new-feature` to create the first feature (it comes with tests and finishes with `./quality check`).
