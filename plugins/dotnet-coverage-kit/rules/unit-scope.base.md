# What gets a unit test, and what goes to QA (kit 1.0)

```
Can be unit tested       lines (C0) 100%, branches (C1) 95% or more, each missed branch explained
Cannot be unit tested    on the QA list, with reason and proof
No logic to test         not counted: plain properties, interfaces, generated code, vendored code
```

## Nobody classifies code by hand

`scanner/` reads the source and decides, statement by statement. Everything is in scope until every
route to a statement runs through something in `scanner/blockers.json`: the code opens its own Redis
connection, creates its own `HttpClient`, sends hand-written SQL, starts the application.

Coverage evidence overrules the scanner. If a test ran a line after the blocker, the test got past it,
so the blocker is wrong and the code counts as testable again.

No label, folder name, comment or "this is a controller" moves code out of scope. The only lists in a
repo's manifest are `vendored_paths` (someone else's code) and `not_product` (samples and one-off tools
that never ship).

## These are NOT reasons to skip a test

Each one was a reason in older manifests, and each one is testable:

- **`ExecuteUpdate`, `ExecuteDelete`:** the EF in-memory provider rejects them. Use SQLite in memory.
- **`BatchUpdate`, `BatchDelete`, large `BatchInsert` (EFCore.BulkExtensions):** SQLite in memory plus
  the `EFCore.BulkExtensions.Sqlite` package in the test project, same version as the product's. Only a
  `BatchUpdate` or `BatchDelete` on a query that joins tables is blocked (`bulk-join`): SQLite rejects it.
- **Transactions:** SQLite in memory, or ignore `InMemoryEventId.TransactionIgnoredWarning`.
- **`rowversion` columns and SQL Server defaults:** a test context that relaxes them, see below.
- **Clock, new id, random value:** assert around it (between before and after, not empty, saved value
  equals returned value). Do not leave the method out.
- **Private methods:** reach them through the public method that calls them. Never through reflection
  (`GetMethod` with `BindingFlags.NonPublic`, or a helper that invokes by name): that runs code by a route
  production never takes, and it keeps dead code looking covered. The report lists every such call. A
  private method nothing calls is dead code: leave it uncovered; the report lists it under "Dead code: delete".
- **Controllers, middleware, hosted services, message handlers:** plain classes. Construct them with
  `DefaultHttpContext` and mocks.
- **A long constructor or a 3,000-line class:** build the mocks once in a shared fixture.
- **"The code looks wrong":** pin what it does today and record it under `latent_bugs`.

### SQLite test context

Derive from the product's context, keep one open `DataSource=:memory:;Foreign Keys=False` connection per
test, and after `base.OnModelCreating` clear `DefaultValueSql` and make `rowversion` columns optional. If
`EnsureCreated` fails with "not stored in the read-optimized model", the product replaces
`IModelCacheKeyFactory` with one that ignores `designTime`: replace it again in the test context.

## When the scanner is wrong

- **It says testable, and it really is not:** add the blocking call to `scanner/blockers.json` in the kit,
  with a reason a non-developer understands, plus a fixture test. Every repo gets the fix. Never work
  around it in one repo.
- **It says blocked, and it is testable:** write the test. The next report moves the code by itself.

## The QA list

Integration and system tests belong to the QA team. Unit test work never plans or builds them. The report
gives QA two things: what needs their test (with behaviour, reason, proof), and what is already covered.
Everything on it is worded for someone who does not read C#. Code nothing calls is not QA work: it is
listed separately for the developers to delete.
