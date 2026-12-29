export const meta = {
  name: 'coverage-backfill',
  description: 'Backfill unit tests chunk by chunk in prepared folders: generate, hostile mutation review, fix, re-check',
  phases: [
    { title: 'Generate', detail: 'one agent per chunk, in its own folder' },
    { title: 'Verify', detail: 'hostile review plus mutation check' },
    { title: 'Fix', detail: 'only for chunks the review flagged' },
    { title: 'Recheck', detail: 'the mutations that survived must now fail a test' },
  ],
}

// args = {
//   kit:         absolute path of the dotnet-coverage-kit folder
//   root:        backfill root made by scripts/backfill-setup.py (holds folders.json and results/)
//   chunksFile:  absolute path of chunks.json (from scripts/backfill-plan.py)
//   folders:     { chunkName: absolute folder of its repo copy }  (folders.json "folders")
//   concurrency: how many chunks run at once (ask the user; more is faster and costs more)
//   start:       optional { chunkName: 'gen' | 'verify' | 'fix' | 'recheck' | 'done' } to resume;
//                stages before it are read from root/results/<chunk>.<stage>.json by the agents
// }
// Agents write every stage result to root/results/<chunk>.<stage>.json, so a stopped run resumes with
// `start` instead of Workflow resume (whose cache is positional and breaks when chunks finish out of order).
if (typeof args === 'string') { try { args = JSON.parse(args) } catch (e) {} }
const KIT = args.kit
const ROOT = args.root
const CHUNKS = args.chunksFile
const FOLDERS = args.folders || {}
const NAMES = Object.keys(FOLDERS)
const K = Math.max(1, Math.floor(Number(args.concurrency) || 4))
const START = args.start || {}
const RESULTS = `${ROOT}/results`
const ORDER = ['gen', 'verify', 'fix', 'recheck', 'done']
if (!KIT || !ROOT || !CHUNKS || !NAMES.length) {
  return { error: 'missing args: kit, root, chunksFile and folders are required' }
}

const RESULT = {
  type: 'object',
  required: ['filesAdded', 'coverage', 'stillUncovered', 'latentBugs', 'testsAdded', 'allGreen'],
  properties: {
    filesAdded: { type: 'array', items: { type: 'string' }, description: 'repo-relative paths from git status --short (new, changed, deleted)' },
    coverage: { type: 'array', items: { type: 'object', required: ['file', 'c0', 'c1'], properties: { file: { type: 'string' }, c0: { type: 'string' }, c1: { type: 'string' } } }, description: 'final measure.py numbers per source file, e.g. c0 "290/302"' },
    stillUncovered: { type: 'array', items: { type: 'object', required: ['file', 'lines', 'reason'], properties: { file: { type: 'string' }, lines: { type: 'string' }, reason: { type: 'string', description: 'plain words: the check that always succeeds earlier, or the exact call at file:line that stops a unit test, and what was tried' } } } },
    latentBugs: { type: 'array', items: { type: 'object', required: ['severity', 'target', 'file', 'summary', 'pinnedBy'], properties: { severity: { type: 'string', enum: ['A', 'B', 'C', 'D', 'E'] }, target: { type: 'string' }, file: { type: 'string' }, summary: { type: 'string' }, pinnedBy: { type: 'string', description: 'exact test method name' } } } },
    testsAdded: { type: 'integer' },
    allGreen: { type: 'boolean' },
    notes: { type: 'string' },
  },
}
const VERDICT = {
  type: 'object',
  required: ['solid', 'problems', 'mutantsTried', 'mutantsSurvived', 'productionClean'],
  properties: {
    solid: { type: 'boolean' },
    problems: { type: 'array', items: { type: 'object', required: ['test', 'issue'], properties: { test: { type: 'string' }, issue: { type: 'string' } } } },
    mutantsTried: { type: 'integer' },
    mutantsSurvived: { type: 'array', items: { type: 'object', required: ['file', 'line', 'change'], properties: { file: { type: 'string' }, line: { type: 'integer' }, change: { type: 'string' } } } },
    productionClean: { type: 'boolean', description: 'git status shows no change outside test folders at the end' },
  },
}
const RECHECK = {
  type: 'object',
  required: ['caught', 'stillSurviving', 'productionClean'],
  properties: {
    caught: { type: 'integer' },
    stillSurviving: { type: 'array', items: { type: 'object', required: ['file', 'line', 'change'], properties: { file: { type: 'string' }, line: { type: 'integer' }, change: { type: 'string' } } } },
    productionClean: { type: 'boolean' },
  },
}

const save = (name, stage) => `When done, also write your full result as JSON to ${RESULTS}/${name}.${stage}.json (create the folder if needed).`

const common = dir => [
  `Your folder: ${dir} . Run every command from it. Never touch another folder: other agents work in sibling folders, and the developer's own repo is read-only for you.`,
  'Hard rules:',
  '- Never change production code. When you finish, `git status --short` shows changes only under test folders (and the .sln when your chunk adds test projects).',
  '- Do not edit shared test helpers or existing test classes unless your chunk says so. Put helpers in new files named for your chunk.',
  '- Do not commit, stash, push, log in anywhere, or run aws. NuGet restores from the local cache; add only packages another project in this repo already uses.',
  '- Build and test with `-nr:false -p:UseSharedCompilation=false -m:4` (the shared compiler server hangs under parallel builds). Build only the projects you need, never the whole solution.',
  `- Measure with: python ${KIT}/scripts/measure.py <every test .csproj that references the source project> -- <repo-relative source files> . It prints uncovered testable lines by method and partly covered branches; QA-only and dead code is already left out.`,
  `- Rules: ${KIT}/rules/unit-testing.base.md, ${KIT}/rules/unit-scope.base.md, and .claude/coverage/refs/unit-testing.md.`,
  '- Never call a private or protected method through reflection (GetMethod with BindingFlags.NonPublic, or a helper that invokes by name). Reach it through the public method that calls it. If nothing calls it, it is dead code: leave it uncovered and say so in stillUncovered. The report lists every reflection call.',
  '- Name test classes <Class>BackfillTests. If another source class in this repo has the same name (find src -name "<Class>.cs" outside test folders), prefix the project: <Project><Class>BackfillTests. With a testClassSuffix, add it: <Class><Suffix>BackfillTests.',
  '- xUnit and Moq, no sleeps, no real network, files or clock, independent of order. Assert observable results: return values, saved rows, calls with exact arguments.',
].join('\n')

function genPrompt(name) {
  const dir = FOLDERS[name]
  return [
    `You are backfilling unit tests for chunk "${name}". Goal: every testable line and branch of your files covered.`,
    common(dir),
    '',
    `Your work: the entry named "${name}" in ${CHUNKS}. It has items [{file, methods, lines, testClassSuffix?}] (uncovered lines per method) and, for the unloaded-projects chunk, "unloaded" [{project, files}].`,
    '- For items: cover every listed line and every branch of those methods. With testClassSuffix, another agent covers other methods of the same class in parallel: only touch your methods.',
    '- For unloaded projects: no test project loads them yet. For each, create a test project under the repo\'s test folder, copying package versions from an existing test project, add it with `dotnet sln <solution> add`, then cover its files.',
    '- If the folder already has your test files (a resumed run), keep them: build, fix what fails, measure, continue.',
    '',
    'Method (characterization, existing code): write the whole test class for a file, build once, run once, read the actual values from the run, pin them, re-run until green. A clock, new id or random value narrows an assertion; it never removes a test.',
    'Loop: measure, cover what remains, measure again, until measure.py prints ALL TESTABLE LINES AND BRANCHES COVERED or what remains cannot run. Each remaining gap goes in stillUncovered with a reason a reviewer can check.',
    `Suspected product bugs: pin today's behaviour so the test is green and report it in latentBugs with the exact test name. Severity follows "Latent bugs" in ${KIT}/rules/unit-testing.base.md: anything that lets one studio see or change another studio's data, or weakens a security check, is A. Never fix production code.`,
    save(name, 'gen'),
  ].join('\n')
}

function verifyPrompt(name) {
  return [
    `You are a hostile reviewer of the unit tests just added in chunk "${name}". Assume they are weak until proven otherwise.`,
    common(FOLDERS[name]),
    '',
    `The author's result is in ${RESULTS}/${name}.gen.json (filesAdded lists the test files); git status shows them too.`,
    '1. Read every added test. Flag: assertions that only repeat what a mock was told to return, tests that assert nothing meaningful or cannot fail, order or time dependence, copy-paste tests, reflection into private methods.',
    '2. Mutation check: make at least 8 small changes to the PRODUCTION code these tests cover (flip a condition, change a constant or filter, drop a call, swap a returned value), spread over the most important logic. After each, run only the relevant tests. A change no test catches is a survivor: record file, line, change. Restore the file with `git checkout -- <file>` IMMEDIATELY after each mutation, before anything else.',
    '3. End with `git status --short` showing no production change; set productionClean. Do not fix tests yourself.',
    'solid = true only if there are no real problems and no survivors.',
    save(name, 'verify'),
  ].join('\n')
}

function fixPrompt(name) {
  return [
    `You are fixing the tests of chunk "${name}" after a hostile review.`,
    common(FOLDERS[name]),
    '',
    `Review: ${RESULTS}/${name}.verify.json (problems, mutantsSurvived). Earlier result: ${RESULTS}/${name}.gen.json.`,
    'For each survivor: re-apply the mutation, add or strengthen a test until it fails, restore with `git checkout -- <file>` immediately, confirm the test passes again. Fix each review problem.',
    'Then measure the chunk files again and return the full result for the chunk (filesAdded = everything new or changed now; keep every stillUncovered and latentBugs entry that still applies).',
    save(name, 'fix'),
  ].join('\n')
}

function recheckPrompt(name) {
  return [
    `You are re-checking chunk "${name}" after its fix step.`,
    common(FOLDERS[name]),
    '',
    `Apply each mutation in "mutantsSurvived" of ${RESULTS}/${name}.verify.json, one at a time, run the relevant tests, and restore with \`git checkout -- <file>\` immediately. Count the ones a test now catches; list the ones that still survive. Do not change tests.`,
    'End with `git status --short` showing no production change.',
    save(name, 'recheck'),
  ].join('\n')
}

async function runChunk(name) {
  const from = ORDER.indexOf(START[name] || 'gen')
  const out = { name }
  if (from <= 0) {
    out.gen = await agent(genPrompt(name), { label: `gen:${name}`, phase: 'Generate', schema: RESULT })
    if (!out.gen) return { ...out, error: 'generate failed' }
  }
  if (from <= 1) {
    out.verify = await agent(verifyPrompt(name), { label: `verify:${name}`, phase: 'Verify', schema: VERDICT })
    if (!out.verify) return { ...out, error: 'verify failed' }
    if (out.verify.solid && !out.verify.mutantsSurvived.length && out.verify.productionClean) return out
  }
  if (from <= 2) {
    out.fix = await agent(fixPrompt(name), { label: `fix:${name}`, phase: 'Fix', schema: RESULT })
    if (!out.fix) return { ...out, error: 'fix failed' }
  }
  if (from <= 3 && (!out.verify || out.verify.mutantsSurvived.length)) {
    out.recheck = await agent(recheckPrompt(name), { label: `recheck:${name}`, phase: 'Recheck', schema: RECHECK })
  }
  return out
}

const todo = NAMES.filter(n => START[n] !== 'done')
if (todo.length < NAMES.length) log(`${NAMES.length - todo.length} chunk(s) already done, skipped`)
const results = []
let next = 0
await parallel(Array.from({ length: Math.min(K, todo.length) }, () => async () => {
  while (next < todo.length) {
    const i = next++
    results[i] = await runChunk(todo[i])
    log(`${todo[i]} done (${results.filter(Boolean).length}/${todo.length})`)
  }
}))

return results.map(r => {
  const final = r.fix || r.gen
  return {
    chunk: r.name, error: r.error,
    coverage: final && final.coverage, allGreen: final && final.allGreen, testsAdded: final && final.testsAdded,
    stillUncovered: final ? final.stillUncovered.length : null, latentBugs: final ? final.latentBugs.length : null,
    verify: r.verify && { solid: r.verify.solid, mutantsTried: r.verify.mutantsTried, survived: r.verify.mutantsSurvived.length, problems: r.verify.problems.length, productionClean: r.verify.productionClean },
    recheck: r.recheck && { caught: r.recheck.caught, stillSurviving: r.recheck.stillSurviving.length, productionClean: r.recheck.productionClean },
  }
})
