---
name: generate-tests
description: "Generate unit tests for a .NET service until everything that can be unit tested is covered. Use when the user asks to 'generate tests', 'backfill tests', 'characterize this service', 'close the gaps', 'get to 100%', or 'add tests for' a target. Takes its worklist from the coverage report's gaps.json. Works in characterization mode (pin today's behaviour of existing code) or spec mode (assert intended behaviour of new or changed code), can fan out over a user-chosen number of parallel agents, and never takes code out of scope."
---

# generate-tests

Read first: `${CLAUDE_PLUGIN_ROOT}/rules/unit-testing.base.md`, `rules/unit-scope.base.md`, and the repo's
`.claude/coverage/refs/unit-testing.md`.

Older manifest (no `schema_version: 2`)? Stop and offer `coverage-redo`. Its worklist hides testable code.

## Worklist

Run the report if `.claude/coverage/reports/<date>/gaps.json` is missing or older than the code. Every entry
in it can be unit tested: file, uncovered lines per method, missed branches. Code in report section 4 (no test
project loads it) also counts: create or extend a test project for it first.

Order by risk: money, sign-in, permissions and data changes first, then the most missing lines. Keep files of
one service together so they share a fixture.

## Loop, per file

1. Read the whole class and its existing tests. Reuse the existing fixture; extract one if two test classes
   would build the same mocks.
2. Write the tests for all its gaps at once, then build and run once. Existing code: run, capture, fill. New
   or changed code: expected values come from the requirement.
3. One test per behaviour, with several assertions on the result. Do not write a test that only proves a mock
   returns what it was told to.
4. Re-measure: `python ${CLAUDE_PLUGIN_ROOT}/scripts/measure.py <test projects> -- <source files>` for a quick check. Continue until no listed
   line or visible branch of the file is missing.
5. Stuck? Try the techniques in `unit-scope.base.md`. Still stuck: leave the gap visible and report the exact
   call that stops it. If it truly cannot be unit tested, the fix is a new entry in the kit's
   `scanner/blockers.json`, proposed to the user.

Suspected bug: pin what the code does now and add it to `latent_bugs` in the manifest with severity (scale in
`unit-testing.base.md`; cross-studio access and weakened security checks are A), target,
summary and the test's name. Never change production code in a backfill.

## Many files

Ask how many agents to run at once before fanning out: more agents finish sooner and cost more (a
40k-line repo took about 10M agent tokens over two 5-hour usage windows). Then, from the repo root:

1. `python ${CLAUDE_PLUGIN_ROOT}/scripts/backfill-plan.py` splits gaps.json (and the projects no test
   loads) into chunks of about 1,500 missing lines in `coverage/backfill/chunks.json`. Show the plan.
2. `python ${CLAUDE_PLUGIN_ROOT}/scripts/backfill-setup.py` gives every chunk its own repo copy (a
   detached worktree of the current state, plus copies of sibling repos the build references) and
   prints the path of `folders.json`.
3. Run `${CLAUDE_PLUGIN_ROOT}/workflows/coverage-backfill.workflow.js` with
   `{kit, root, chunksFile, folders, concurrency}` (`folders` and `root` from folders.json, all paths
   absolute). Each chunk: generate, hostile review that mutates production code, fix, re-check of the
   mutations that survived. Every stage saves its result under `<root>/results/`.
   Stopped half way? Run it again with `start: {chunk: "verify" | "fix" | "recheck" | "done"}` from the
   result files that exist. Do not use Workflow resume: chunks finish out of order.
4. `python ${CLAUDE_PLUGIN_ROOT}/scripts/backfill-merge.py` copies the tests back. It stops if a chunk
   touched production code or two chunks wrote the same file differently, adds new test projects to the
   solution, appends pinned latent bugs to the manifest and writes the gap reasons the report shows.
5. Build the solution, run the full report, check its "Tests that call private code" section is empty,
   then `backfill-setup.py --remove`.

Builds in parallel folders: pass `-nr:false -p:UseSharedCompilation=false`. The shared compiler
server hangs under many parallel builds; if a build sits at 0% CPU, end the VBCSCompiler process you
started.

## Before you finish

Run the full report once. Check a sample of the new tests by breaking the code they cover: they must fail.
Restore the code. Report C0/C1 before and after, what is still uncovered and why, and new latent bugs. Do not
commit unless asked.
