---
name: validate-tests
description: Make the unit-test side of the Tezca quality gate pass for real - run `./quality test`, `./quality coverage` and `./quality mutation`, then fix failing unit tests (FAST-TEST), cover the changed lines that unit tests never run (FAST-COV-001, 80% of changed lines) and kill surviving mutants (FAST-MUT, mutmut) by adding meaningful assertions - boundaries, error branches, returned values - without Docker or a database, and without weakening, skipping or deleting tests. Use this skill whenever a quality run reports test failures, low diff coverage or surviving mutants, when the user asks to "raise coverage", "kill the mutants", "the tests are too weak", "why did mutation testing fail", or right after writing a feature's service/router code in a project that has `./quality` - even if they only say "add tests".
---

# validate-tests

Coverage says a line ran; mutation testing says a test would notice if the line were wrong. The gate asks for
both on the code you changed, so this skill is about writing tests that pin behaviour, not tests that touch
lines. All of it runs as unit tests: no Docker, no Postgres (`TEST_SKIP_DB=1 pytest -m "not integration"`).

**Read first:** `testing.md` and `quality.md` in `${CLAUDE_PLUGIN_ROOT}/references/` (`../../references/` from
this skill's base directory). `testing.md` has the four unit levels (DAO statements, services with mocked
repositories, router mapping with an overridden service, pure helpers) and their examples.

## Step 1: Run and read
```bash
./quality coverage          # unit tests + coverage of changed lines vs the merge-base
./quality mutation          # mutmut on the functions you changed
```
`quality-reports/results.json` lists FAST-TEST-001 (failing test, with its message), FAST-COV-001 (file and
uncovered changed line ranges) and FAST-MUT-002 (surviving mutant names). `mutmut show <name>` prints the
exact change a surviving mutant made.

## Step 2: Failing tests (FAST-TEST-001)
Decide which side is wrong before editing anything. Read the test's intent and the code's contract
(`service.md` error table, the endpoint spec):
- **Test mistake** (wrong fixture, outdated expectation after an agreed change): fix the test.
- **Code bug:** fix the code. If the expected behaviour is ambiguous, ask the user instead of encoding the
  current behaviour as correct.
- A test that needs the database belongs to the integration level: it uses `db_session`/`client` and is marked
  `integration` automatically. Unit runs never start a database, so don't try to make them.

## Step 3: Uncovered changed lines (FAST-COV-001)
For each range, find which level should own it:
- **Service logic, rules, error branches:** service tests with `AsyncMock(spec=Repository)`; one test per rule
  and per raised exception.
- **Router lines:** router mapping tests that override `get_<feature>_service` with an `AsyncMock` and call the
  app through `httpx.ASGITransport` - status codes, body mapping, validation errors and the standard error body.
  No database is involved.
- **DAO statements:** compile the statement and assert on the SQL.
- **Repository code:** a fake/mocked `AsyncSession` (assert which statement was executed, that it flushes and
  never commits). Real SQL behaviour stays in integration tests; don't fake it.
- Lines that only run at import time or behind real infrastructure (engine creation, provider clients) are
  wiring; keep them small so they don't dominate the diff.

## Step 4: Surviving mutants (FAST-MUT-002)
A survivor is a change to the code that no test noticed. Look at the mutation and ask what assertion would
have failed:
- `>=` became `>`: add the boundary case (exactly at the limit).
- A constant or default changed: assert the exact value the business rule promises.
- A returned field changed: assert on that field, not just the status code.
- A raised exception or its `code` changed: assert the exception type and its `code`.
- `no tests` means no unit test even reached the function; that's a coverage gap first.

Equivalent mutants (changes that cannot alter behaviour) exist; don't contort tests for them. List them with a
one-line justification in your report so a human can approve excluding them. Timeouts and errors
(FAST-MUT-003) are infrastructure: report them, never count them as killed.

## Rules that keep the gate honest
- Never delete, skip or `xfail` tests, add `# pragma: no cover`, loosen assertions, or edit thresholds and
  policy files to pass. `./quality policy` flags those changes (FAST-POL) and a human has to approve them.
- Don't write tests that assert nothing (calling a function without checking its result) just to cover lines;
  mutation testing exposes them and they cost the user trust.
- Keep tests independent and readable: arrange / act / assert, small helpers instead of hidden fixtures.

## Step 5: Re-run and report
Run `./quality check` (two correction rounds at most, like `validate-quality`). Report tests added per level,
diff coverage before → after, mutation score before → after with remaining survivors (and any you consider
equivalent, with the reason), and bugs found in the code.
