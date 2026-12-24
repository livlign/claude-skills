---
name: coverage-redo
description: "Move a repo from an older dotnet-coverage-kit manifest to kit 1.0. Use when a repo already has a coverage-manifest.yml with exclusions, cannot_test, category_map or a baseline, or when the user says 'redo coverage', 'recheck the manifest', 'upgrade the kit here', 'apply the kit updates to this repo', 'migrate the manifest' or 'the manifest is from v1'. Replaces hand-written classifications with the scanner, keeps all existing tests and latent bugs, stops committing reports, and shows the honest before and after numbers."
---

# coverage-redo

Follow `${CLAUDE_PLUGIN_ROOT}/MIGRATIONS.md`, entry 1.0.0. Read `rules/unit-scope.base.md` first.

1. **Keep the old numbers.** Note C0/C1 raw and adjusted from the newest committed report.
2. **Rewrite the manifest** from `templates/coverage-manifest.yml`. Carry over `file_filter`,
   `vendored_paths`, `test_project_exclude` and every `latent_bugs` entry unchanged. Drop `exclusions`,
   `cannot_test`, `category_map` and `baseline`: the scanner replaces them.
3. **Check every "vendored" or "non-product" claim before keeping it.** Older manifests labelled the team's
   own files as third-party. Open a few files per folder and look for the licence header.
4. **Run the report**, word the QA list, and compare.
5. **Stop committing reports:** gitignore `.claude/coverage/reports/`, `git rm -r --cached` the old ones, and
   remove `.claude/coverage/tools/` once CI no longer calls it (see "CI" in the README). Keep
   `pre-push-check.sh` and `run-coverage.sh` there if the repo's hook uses them.
6. **Tell the user plainly:** Adjusted usually drops. The code did not get worse. The old number left out
   code that can be tested. Show how many lines came back in scope and how few remain for QA.

Do not generate tests in the same turn.
