---
name: coverage-init
description: "Set up dotnet-coverage-kit in a .NET repo for the first time. Use when the user says 'init coverage', 'set up coverage', 'set up coverage backfill', or 'scaffold the coverage manifest'. Writes one small config file (about 40 lines), runs the first report, and shows what is covered, what still needs unit tests and what goes to QA. Nobody classifies files: the kit's scanner does that on every run. For a repo that already has a manifest, use coverage-redo."
---

# coverage-init

Read `${CLAUDE_PLUGIN_ROOT}/rules/unit-scope.base.md` first. Work on a branch off the production branch,
with a clean tree. Set up and report only; generate tests in a later turn.

1. **Check the projects.** They must be SDK-style `.csproj`. Stop and say so if not.
2. **Write `.claude/coverage/refs/coverage-manifest.yml`** from `templates/coverage-manifest.yml`. Find the
   values, do not ask for them:
   - `vendored_paths`: folders holding another team's code. Prove it (licence header, or the same files in
     another repo). Never mark a file vendored because of its name or folder.
   - `not_product`: samples and one-off tools that are never deployed. Check the deploy pipeline or
     Dockerfiles before adding one.
   - `test_project_exclude`: test projects that cannot run offline.
3. **Copy `templates/coverage.runsettings`** to `.claude/coverage/refs/` only if the repo needs to change it.
4. **Write `.claude/coverage/refs/unit-testing.md`:** test stack, where tests live, shared fixtures. At most
   40 lines, only what the base rules do not say.
5. **Add to `.gitignore`:** `coverage/`, `.claude/coverage/reports/*` and
   `!.claude/coverage/reports/qa-descriptions.json` (the QA wording is kept by hand and committed).
6. **Run the report** (`coverage-report` skill) and word the QA list.
7. **Show the user** every `vendored_paths` and `not_product` entry with its proof, the numbers, and the
   list of code no test project loads. Those two lists are the only scope decisions a person makes.

CI: if no workflow runs the unit tests on pull requests, offer `templates/coverage-workflow.yml`. If a
workflow calls `.claude/coverage/tools/`, replace it with the template (`coverage-redo` step 6): those old
scripts cannot read this manifest. The pre-push hook: see "CI" in the README; offer it, do not add it unasked.
