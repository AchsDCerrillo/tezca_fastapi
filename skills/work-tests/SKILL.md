---
name: work-tests
description: Write or extend tests for a Tezca FastAPI project - DAO statement tests (no DB), service unit tests with mocked repositories (business rules, boundaries and domain exceptions), router mapping tests with the service mocked (no DB), and API tests against a real Postgres (testcontainers or CI service) through httpx; also sets up the test harness (tests/conftest.py, pytest config, requirements-dev) when it's missing and fixes failing tests. Use whenever the user asks to test a feature/endpoint/service, "add tests", "cover this", "why is this test failing", wants coverage before a refactor, or after building a feature without tests.
---

# work-tests

Tests are how the plugin's promises are kept: the DAO builds the right SQL, the service enforces each rule with the right domain exception, and the API returns the right status and error body against the real database and migrations.

**Read first:** in `${CLAUDE_PLUGIN_ROOT}/references/` (`../../references/` from this skill's base directory):
- `testing.md`: the three levels, the harness, full examples;
- `service.md`: the error table (which exception means which status/code);
- `architecture.md`: test tree;
- `quality.md`: unit vs integration selection, the diff-coverage (80% of changed lines) and mutation gates.

## Step 1: Check the harness
Check that the harness pieces exist:
- `tests/conftest.py`;
- `[tool.pytest.ini_options]` in `pyproject.toml` (`asyncio_mode = "auto"`, `pythonpath = ["."]`);
- `requirements-dev.txt` with pytest, pytest-asyncio, httpx and testcontainers;
- the `TEST_SKIP_DB` guard and the automatic `integration` marking in `conftest.py` (template), so unit runs never start a database.

If any is missing, copy it from `${CLAUDE_PLUGIN_ROOT}/skills/start-fast-api/assets/templates/` (`tests/conftest.py`, `pyproject.toml`, `requirements-dev.txt`), merging into existing files instead of overwriting them. Adapt `conftest.py` if the database isn't Postgres (see `testing.md`). Run `pip install -r requirements-dev.txt`.

## Step 2: Decide what to test (ask only what the code can't tell you)
Read the feature's DAO, repository, service, router and domain models. From them, derive:
- **DAO tests:** one per `select_*` with filters (assert `WHERE`/`ORDER BY`/`LIMIT`), plus updates/deletes targeting the right rows.
- **Service tests:** one per business rule and per raised exception (`NotFoundError`, `ConflictError`, `BusinessRuleError` with its `code`…), plus the happy path's returned model.
- **Router mapping tests (no DB):** per endpoint, status code, body mapping, the standard error body for a domain exception and one validation error, with `get_<feature>_service` overridden by an `AsyncMock`. These are what cover router lines in the quality gate.
- **API tests (integration):** per endpoint, the happy path and each documented error status against the real database. Add one validation-error test per create/update model, and auth (401/403) when the route is protected.
- **Assertions that survive mutation testing:** boundaries (at the limit and one past it), exact computed values, exception type and `code`.

Show the user the planned test list grouped by file. Ask only about behavior the code leaves ambiguous; for example, whether an expected edge case is intentionally unhandled. Don't encode current bugs as expected behavior: if the code looks wrong, say so and ask.

## Step 3: Write the tests
- **Location:** `tests/<feature path>/test_<feature>_{dao,service,api}.py`, plus `__init__.py` in each new folder.
- **Shape:** follow the examples in `testing.md`:
  - `AsyncMock(spec=Repository)` for service tests, with `SimpleNamespace` rows;
  - an `api` fixture with the service overridden for router mapping tests (don't name it `client`: that fixture is the database-backed one);
  - the `client` fixture for API tests, with `pytestmark = pytest.mark.integration`;
  - small `create_<entity>` helpers instead of fixtures that hide data.
- **Assertions:** assert the status **and** the body's `code`, because clients rely on the code.
- **External services:** override their dependency getters, or use `httpx.MockTransport`. Never call real providers.
- **Style:** keep tests independent and readable (arrange / act / assert), with no shared mutable state.

## Step 4: Run and fix
```bash
./quality coverage                      # unit tests without Docker + coverage of the changed lines
./quality mutation                      # mutmut on the changed functions
pytest tests/<feature path> -q          # integration level: Docker running, or TEST_DATABASE_* set
./quality check                         # the whole gate (tests are linted and type-checked too)
```
- **Failing test:** decide whether the test or the code is wrong. Fix test mistakes directly. For code bugs, show the failure and propose the fix; apply it if the user agrees.
- **Docker unavailable:** `./quality test` runs the unit tests only; say the API tests still need a database.
- **Low diff coverage or surviving mutants:** follow the `validate-tests` skill. Never delete, skip or weaken tests to pass; `./quality policy` flags that.

## Step 5: Report
- the number of tests per level, and the run result (pass/fail counts, duration);
- bugs found in the code, if any;
- remaining gaps (e.g. auth not covered because no auth dependency exists yet).
