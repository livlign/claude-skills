# dotnet-coverage-kit

Unit test coverage for .NET services, with one rule: what a unit test can reach gets covered, and what it
cannot reach goes to QA with a reason and proof.

```
Can be unit tested       lines (C0) 100%, branches (C1) 95% or more
Cannot be unit tested    on the QA list, with reason and proof
No logic to test         not counted: plain properties, interfaces, generated code, vendored code
```

## Use it

```
/plugin marketplace add livlign/claude-skills
/plugin install dotnet-coverage-kit@livlign
```

| Skill | When |
|---|---|
| `coverage-init` | first time in a repo |
| `coverage-redo` | the repo has an older manifest |
| `coverage-report` | see the numbers, the gaps and the QA list |
| `generate-tests` | close the gaps |

The report without Claude, from the repo root: `bash <kit>/scripts/unit-report.sh`. It needs the .NET SDK (8 or
newer) and Python with PyYAML.

## How it decides

1. `run-coverage.sh` runs every test project and records which lines ran.
2. `scanner/` reads the source. Everything is testable until every route to a statement runs through
   something in `scanner/blockers.json`, such as a Redis connection the code opens itself.
3. `unit-report.py` joins the two. If a test ran a line past a blocker, the blocker is disproved and the code
   counts as testable.

No one labels files, and no label can hide code. Add a blocker only in this kit, with a reason a
non-developer understands and a fixture test; every repo then gets the same answer.

## What a repo keeps in git

- `.claude/coverage/refs/coverage-manifest.yml`: about 40 lines of settings, plus suspected bugs.
- `.claude/coverage/refs/unit-testing.md`: how tests are written here.
- `.claude/coverage/refs/coverage.runsettings`: only if it differs from the kit's.
- `.claude/coverage/reports/qa-descriptions.json`: plain-language wording for the QA list, written by hand.

Reports, the QA list and the scripts are not committed, and a run writes nothing git tracks. Any commit can
produce its own report again.

## Backfill a repo

`generate-tests` drives it; the steps, for reference:

1. `backfill-plan.py`: gaps.json into chunks of about 1,500 missing lines.
2. `backfill-setup.py`: one repo copy per chunk (detached worktree plus sibling repos).
3. `workflows/coverage-backfill.workflow.js`: per chunk, generate, mutation review, fix, re-check.
4. `backfill-merge.py`: tests back into the repo, production code checked untouched, latent bugs into the
   manifest, gap reasons for the report.

`measure.py` gives a quick per-file check while writing tests.

## CI

CI builds and runs the unit tests; it does not need the kit. `templates/coverage-workflow.yml` is that job:
red means a build failure or a failing test.

Coverage is measured outside CI. A developer runs `unit-report.sh` before a PR. On UAT release day, the team's
tester runs it on the release branch and adds the numbers (C0/C1, tests passed and failed, latent bugs) and that
run's `QA-HANDOVER.html` to the QA report. Keep that run's `qa-handover.json` with the QA report, and set
`PREVIOUS` to it on the next release to mark which QA items are new or gone.

The checks in `gate.enforce` (`diff`: every changed testable line is covered; `target`: the repo is at target;
`reflection`: no test calls private code through reflection) make `unit-report.sh` exit 1. They only block a
merge if a repo later adds the report to CI.

The optional pre-push hook builds and tests before Claude pushes. It is the one part a repo copies:
`pre-push-check.sh` and `run-coverage.sh` to `.claude/coverage/tools/`, with the settings shown at the top of the file.

## Work on the kit

```
python -m unittest discover -s scripts/tests -p "test_*.py"
python scripts/tests/test_coverage_gate.py
```

`scripts/report.sh`, `coverage-gate.py` and `kit-sync.py` still serve repos on the older manifest. See
`MIGRATIONS.md`.
