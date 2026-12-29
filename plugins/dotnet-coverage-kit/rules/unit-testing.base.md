# Unit Testing — Base Rules (architecture-independent)

These rules are universal and identical across every repo. Repo-specific decisions
(which projects are domain/application, what counts as a unit, mocking strategy for
this stack) live in the per-repo overlay `.claude/coverage/refs/unit-testing.md` and in
`.claude/coverage/refs/coverage-manifest.yml`. This file never names a specific project,
namespace, or layer.

## What is in scope

`unit-scope.base.md` decides that, not the person or agent writing the test. A method on the worklist
can be tested. "It is hard" is never a reason to drop it.

## Two modes

Every test is written in exactly one of two modes. The mode is decided by what is
being tested, not by preference.

**Characterization** — for code that existed at the baseline (untested legacy).
The goal is to freeze current observable behavior as the baseline, including any
latent bugs. The "expected" value is whatever the code actually produces now, never
what it "should" produce.

**Spec** — for new code and for any line changed after the baseline. The goal is to
assert intended behavior against acceptance criteria. The "expected" value comes from
the requirement, not from running the code.

A file may contain both: baseline methods characterized, newly added methods spec'd.

## Run-capture-fill is mandatory for characterization

A characterization test's expected value MUST be obtained by running the code and
reading the actual output. Never compute or predict an expected value by reading the
source.

The required loop for each characterization test:

1. Write the test with explicit, pinned inputs and a placeholder expected value.
2. Run the single test.
3. Read the actual value from the failure (or passing) output.
4. Write that actual value into the assertion.
5. Re-run until green.

If a worklist method cannot be run even after trying the techniques in `unit-scope.base.md`, leave it
uncovered and report exactly what stopped it, with file and line. It stays visible as a gap. Never write a
predicted value and never exclude the method.

**A test that does not compile is not evidence of untestable code.** A compile failure is
almost always a test-authoring problem — a wrong mock setup, a missing reference the test
project legitimately should carry, a constructor argument not yet stubbed. Fix the authoring
problem and run the test.

Spec tests do not use this loop — their expected values come from the spec.

## No source changes during characterization backfill

The characterization backfill adds tests only. It does not refactor source to make
code testable. Introducing seams is a separate, deliberate change made under spec rules.

This is the opposite of the spec-mode rule below, and that is intentional — the rules
differ by mode.

## Spec mode: untestable code is a dependency problem

For new or changed code, if a unit cannot be tested through its interfaces, that is a
design problem to fix in the same change — extract an interface, move a service, inject
a seam. Do not skip the test and do not widen the test project's references to reach
into infrastructure.

## Assertion style: state and output, not interaction

Default to asserting observable results: return values, resulting state, thrown
exceptions, persisted output. Do NOT assert internal call sequences or mock invocation
order as the primary check.

Interaction verification (`mock.Verify(...)`) is allowed ONLY where the side effect is
itself the observable behavior — publishing a message, sending an email, writing to an
external sink that has no return value to assert. Everywhere else, freezing call order
freezes internal mechanics and breaks on behavior-preserving refactors, which defeats
the safety net.

Use plain xUnit + FluentAssertions assertions throughout, in both modes. Snapshot
assertion libraries are out of scope by default; if a characterization target returns
an object too large to assert field-by-field, log it for review rather than reaching
for a second assertion style.

## Pinned inputs

Characterization tests use explicit, literal inputs for the value under
characterization. AutoFixture may construct surrounding objects that do not affect the
output, but never the inputs that determine the frozen result — random inputs make a
frozen snapshot meaningless.

## Determinism seams

In characterization mode, assert around a clock, id or random value: it lies between two readings, is not
empty, or the saved value equals the returned one. The rest of the result is asserted exactly. In spec mode,
new code takes an injected seam so the value itself can be pinned.

## Structure and naming

- Test files mirror source structure under the test project.
- Substitute dependencies rather than wiring up real ones: mock interfaces/abstracts, and back a
  constructor-injected `DbContext` with the EF in-memory or SQLite-in-memory provider. An
  in-memory-backed context is a test substitute, not a live collaborator, so the test stays at
  unit level (a sibling service already unit-tested this way is the proof it belongs in scope).
  Never reach a live database, network, filesystem, or a statically-constructed / inline-`new`ed
  context. The in-memory provider does not translate raw SQL or enforce relational constraints;
  use SQLite-in-memory when query fidelity matters, and leave raw-SQL methods in integration scope.
- Name tests `MethodName_Scenario_ExpectedResult`.
- A test must not depend on the order it runs in or on another test having run.

## Tests are part of the change

When a signature changes, the tests that exercise it are part of that change — update
them in the same edit. A stale assertion on a removed parameter is relaxed or deleted,
not left asserting dead behavior. A change that leaves the test project red is
incomplete.

## Latent bugs

A characterization test pins what the code does, so a suspected bug stays green. Record each one under
`latent_bugs` in the manifest with `severity`, `target`, `file`, `summary` (what is wrong and what it
causes) and `pinned_by` (the exact test name). Grade by the worst realistic outcome:

| Severity | Means | Examples |
|---|---|---|
| A | Security, or one studio reaches another studio's data | a query or validation without a studio filter; a hard-coded key; a blocklist that never matches; a token or permission check that can be skipped |
| B | Data loss or corruption | an update that hits the wrong rows; an import that crashes half way and leaves partial data; a delete with no filter |
| C | Unhandled exception, the user sees a 500 | a null result used without a check; `First()` where no row may exist |
| D | Wrong result or missing logs, nothing breaks | wrong sort or paging; a swallowed error with no log; a check that can never fail |
| E | Not a defect | dead code, a note for the developers |

A, B and C count as "needs resolving" in the report. When in doubt between two grades, take the higher one.
