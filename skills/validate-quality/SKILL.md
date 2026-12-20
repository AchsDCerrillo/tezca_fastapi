---
name: validate-quality
description: Run the Tezca quality gate (`./quality check`) on a FastAPI project, read the failures by rule id, file and line (FAST-ARCH, RUFF, FAST-TYPE, FAST-COV, FAST-MUT, FAST-DEP, FAST-POL), fix the implementation or the tests, and re-run - at most two automatic correction rounds, then report what still fails instead of claiming success. Use this skill before finishing ANY code change in a project that has a `quality` wrapper or `quality.toml`, when a Stop hook, pre-push hook or CI `quality-gate` check failed, when the user asks to "run the checks", "make CI green", "fix the lint/architecture/coverage errors", "validate before the PR", or after add-new-feature / work-* skills finish their code - even if the user doesn't mention quality.
---

# validate-quality

The checks exist so that structure and clean code don't depend on anyone remembering them. This skill is the
loop an agent runs at the end of every change: run, read, fix the real cause, run again. What makes it useful
is what it refuses to do: it never edits the policy to pass, because a green result obtained that way hides
exactly the problem the gate was built to show.

**Read first:** `quality.md` in `${CLAUDE_PLUGIN_ROOT}/references/` (`../../references/` from this skill's base
directory) for the rule catalogue, then the layer reference a finding points to (`router.md`, `service.md`,
`repository.md`, `dao.md`, `testing.md`, …).

If the project has no `./quality` wrapper, it has no gate yet: offer `/tezca-fastapi:add-validators` and stop.

## Step 1: Run the gate
```bash
./quality check            # everything, for the change since the merge-base with main
```
Narrower commands are faster while iterating on one kind of problem: `./quality quick`, `architecture`,
`test`, `coverage`, `mutation`, `dependencies`, `policy`. Finish with a full `./quality check`, because the
pieces interact (a fix for a lint error can drop coverage).

Exit code 3 means another run holds the worktree lock: wait for it rather than starting a second run.

## Step 2: Read the report
`quality-reports/results.json` has one entry per step with `status`, `blocking`, `evidence`, `metrics` and
`findings` (`rule_id`, `path`, `line`, `message`). Only blocking steps with FAIL or UNAVAILABLE fail the run;
non-blocking steps (mutation while it is being measured, global coverage) are still worth acting on when the
fix is cheap.

Group the findings by rule id and work out the cause before touching code. A single wrong import can produce
an architecture finding, a cycle and a coverage drop at once.

## Step 3: Fix the cause, not the symptom
- **FAST-ARCH-xxx:** move the code to the right layer, as the catalogue's "usual fix" says. A router that needs
  data gets it from its service; a service that needs a query gets a repository method (and a DAO statement).
  Don't silence a rule by renaming a file into another layer.
- **RUFF-xxx / FAST-FMT-001:** `./quality fix` applies the safe autofixes and formatting explicitly; review the
  diff. Fix the rest by hand.
- **FAST-TYPE-001:** fix the types. A `# type: ignore` is a last resort with a specific code and a reason, and
  never a way to make a new error disappear.
- **FAST-TEST-001 / FAST-COV-001 / FAST-MUT-xxx:** use the `validate-tests` skill; it covers deciding whether
  the code or the test is wrong and how to kill surviving mutants.
- **FAST-DEP-xxx:** pin with `==`, keep each package in one requirements file, run `pip check`.
- **FAST-POL-xxx:** you changed something protected (policy files, deleted tests, added a skip). Revert it. If
  the change is genuinely needed, stop and ask the user: a human approves it (PR label
  `quality-policy-approved`), never the agent.
- **UNAVAILABLE / FAST-INFRA-xxx:** a tool is missing, crashed or timed out. Install the dev requirements in the
  project's virtualenv (`pip install -r requirements-dev.txt`) and retry once. Don't count it as a pass and
  don't raise timeouts yourself.

Things never to do, whatever the pressure to get green: edit `quality.toml`, `quality-baseline.json`,
`tools/quality/`, `.github/`, CODEOWNERS, Sonar config or the quality sections of `pyproject.toml`; add
`skip`/`xfail`/`# pragma: no cover`; delete or weaken tests; set `QUALITY_POLICY_APPROVED`; add entries to the
baseline. These are the moves the policy check exists to catch, and they break the user's trust in the gate.

## Step 4: Re-run, at most two rounds
After each round of fixes, run `./quality check` again. Two automatic correction rounds is the limit (the Stop
hook counts them too). If it still fails after the second round, or the failure is outside your change, needs
a product decision, or comes from the environment, stop and report instead of trying a third time.

## Step 5: Report
- Final status of each step (PASS / FAIL / N/A / UNAVAILABLE) and the key metrics: diff coverage %, mutation
  score and survivors, number of tests.
- What you fixed, by rule id.
- What still fails, with the rule id, file and line, why you stopped, and what decision or access it needs.
  Don't describe a red or partial run as success, and say plainly when a check was N/A or UNAVAILABLE.
