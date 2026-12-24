---
name: coverage-report
description: "Produce the unit test coverage report (C0/C1) and the QA handover list for a .NET service. Use when the user asks for a 'coverage report', 'coverage status', 'what's covered', 'C0 C1 numbers', 'what can't be unit tested', 'QA list', 'QA handover', or wants to check the gate. Numbers are tool output, never estimated. Runnable any time; nothing it writes is committed."
---

# coverage-report

Read `${CLAUDE_PLUGIN_ROOT}/rules/unit-scope.base.md` first. Numbers come only from the tools.

## Run it

From the repo root:

```
bash ${CLAUDE_PLUGIN_ROOT}/scripts/unit-report.sh [solution.sln]
```

`SKIP_TESTS=1` reuses the last coverage data. `BASE=origin/master` adds the changed-lines check. If it says
the repo uses an older manifest, run `coverage-redo` first.

It writes `.claude/coverage/reports/<date>/`, which is gitignored:

- `REPORT.html`: where every line went, and the unit test gaps.
- `QA-HANDOVER.html`: what QA must cover because unit tests cannot, and what is already covered.
- `gaps.json`: the worklist for `generate-tests`.

## Word the QA list for QA

The generated wording comes from code names, which QA cannot act on. For each item in `qa-handover.json`
without an entry in `.claude/coverage/reports/qa-descriptions.json`:

1. Read the code at `proof` and the screen or job that reaches it.
2. Add `"<key>": {"title", "check", "risk"}`. `check` says what to do and what should happen, in the
   product's own words. `risk` is one sentence on what a customer would notice. No class or method names.
3. If nothing calls the code, write `{"unused": "<how you know>"}` instead. It moves off the QA list.

Run again with `SKIP_TESTS=1` to apply it. Say so if a behaviour is unclear from the code; do not guess.

## Report back

Give the two percentages against the target, the number of lines still to cover, the number of QA items
and what is new on that list, any code no test project loads, and any latent bugs needing a decision.
