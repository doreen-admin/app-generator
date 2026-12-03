# Gate run order, the gate ledger and re-verification after a fix

Issue #1451. One update-generator gate took about 1 h 50 min, and a session typically ran it 2-3 times. A cheap
step (Semgrep, under a minute) sat 50 minutes into the gate, and after a one-line fix every step ran again,
including steps the fix could not affect. Three rules cut that, without dropping a step from the first run.

| Rule | Where |
|---|---|
| Cheap checks run first, and all of them run even after one fails | `### Run order` block of each `.claude/commands/<type>.md` Completion gate |
| After a fix, only the steps that read a changed file run again; the rest carry over their pass | `scripts/gate_plan.py` (the ledger), Stop hook `gate-verify` |
| A failure stops only the steps that depend on it | `.claude/agents/gate-runner.md` §4, the plan's `needs` / `stops later phases` columns |
| One gate run at a time, in run order; a fix ends the run and starts the next from the top | `scripts/gate_plan.py run` / `stop`, PreToolUse hook `guard-gate-run` ("A gate run and a fix") |

The design record, with the measurements and the options not taken, is `planning/gate-runtime-reduction-design.md`
in app-generator-project-docs.

## Run order

Each Completion gate keeps its numbered step list; the step numbers do not change, so references such as
"step 16c" in other documents stay valid. The `### Run order` block below the list gives the order in three
phases:

| Phase | What | update-generator |
|---|---|---|
| 0 | Lint first (it needs a tree `generate-code` has not touched, `lint-gate-must-match-ci-precondition.md`), then checks of a minute or less: `check:handwritten-routes`, Semgrep, vitest, the audits, readme-sync, the tsc fixture gates. All of them run even after one fails. | about 4 min |
| 1 | pytest, `test:e2e:build`, the checks that read the build output | about 10 min |
| 2 | Cypress (`test:e2e:cy:api`, `test:e2e:cy:ui`: always), the fixture E2E gates and mobile Playwright (path-triggered) | about 1 h 40 min when every path-triggered step applies; the fixture E2E gates were most of it |

Semgrep can run in phase 0 because `scripts/semgrep_scan.sh` generates the app it scans in a scratch copy.
`check:generated` and `check:security-matrix` read the output of `test:e2e:build` and stay in phase 1.

## The ledger

`python3 scripts/gate_plan.py run <type> <step>` runs a step's command as the command file writes it. When the
command passes, it records the work tree the step ran on in `<git dir>/claude-hooks/gate-ledger.json`
(per worktree, never tracked). When it fails, it records the failure on that tree until the step next passes;
the run order check below reads it.

- **The work tree id** is `git write-tree` of every tracked and untracked file that is not ignored, built in a
  temporary copy of the index; the real index is not touched. The copy keeps tracked files that match
  `.gitignore`. Its mtime is set to 1 s past the epoch, so git compares every file's content instead of trusting
  cached stat data. A same-size edit made within a second of the last stat would otherwise keep the old blob, and
  with mtime 0 git skips that check altogether. Generated output is ignored, so it is not part of
  the id. That is sound because it is derived from files that are (the generator layer below).
- **Keys are commands.** A pass is shared by every task type whose gate has that command: the lint pass of an
  update-generator gate counts in an update-code gate on the same tree.
- **Aliases.** `generate-code` and `cleanup` rewrite tracked files (`lib/site-config.ts`,
  `app/[locale]/@sidebar/page.tsx`, `cypress/support/generated-tasks.ts`, ...), so the tree id before and after
  them differs. When `npm run cleanup` (which `run` does before lint) or `npm run test:e2e:build` succeeds
  through `run`, the ledger records that the two trees are equivalent. Changes are then measured from the
  closest equivalent tree. Running `generate-code` or `cleanup` by hand records no alias; the next plan then
  re-runs more than it needs to, never less.
- **Before lint**, `run` runs `npm run cleanup` when `.generated-manifest.json` exists.
- **A suite step whose only change is in its own specs** (`cypress/e2e/api/x.cy.ts` for
  `test:e2e:cy:api`) runs just those specs (`npm run test:e2e:cy:spec -- <specs>`), and the pass counts for
  the whole suite.

`python3 scripts/gate_plan.py plan <type> [--specs <spec> ...]` prints the plan: one row per step, in run order,
with `run`, `specs`, `carry` or `n/a` and the reason.

## Path-triggered steps

Three kinds of step are `n/a` when their condition does not hold, before the ledger is consulted:

| Step | Applies when | Decided by |
|---|---|---|
| named specs | the task names Cypress specs | the `--specs` passed to `plan` |
| mobile Playwright (update-generator 22) | the change touches a path the mobile suite exercises | `scripts/mobile_pw_gate_applies.sh` (also the CI job's filter) |
| fixture E2E gates (update-generator 14a-14h) | the change touches that gate's fixture, check script, shared machinery or feature files | `scripts/fixture_e2e_gate_applies.py` (local only; CI runs every fixture gate on a non-docs push) |

The change is the diff from the merge base of `origin/develop` and HEAD to the work tree (the fixture script also
counts untracked files). Both scripts fail closed: a base they cannot resolve makes the step apply. The fixture
lists are narrow on purpose: they leave a change to the shared generator core to steps 17 and 18 locally and to
CI, so a typical local phase 2 is the two Cypress suites plus at most the gates of the feature touched. `gate_plan.py run`
runs an `n/a` step when asked to, and records its pass as usual. The reasoning for the fixture lists, and what
to do when CI catches what they missed, is in `.claude/commands/update-generator.md` ("Steps 14a-14h").

## Which steps a change re-runs

A step carries over its pass when no file in a layer it reads changed since that pass. Changes are cumulative
from the pass to now, so an earlier generator change still counts after a later code-only fix. A step with no
recorded pass always runs, so steps a stopped gate never reached run too.

| Layer | Paths (first match wins) |
|---|---|
| docs | update-docs scope: `docs/**` except `docs/consumer-commands/**`, `README.md`, `README_ja.md`, `CHANGELOG.md`, `CLAUDE.md`, `LICENSE` |
| cypress-spec | `cypress/e2e/**` |
| cypress-support | the rest of `cypress/**`, `cypress.config.ts` |
| code | `lib/`, `components/`, `app/`, `messages/`, `i18n/`, `public/`, `content/`, `test/`, `prisma/sql/`, `auth*.ts`, `proxy.ts`, `instrumentation.ts`, `mdx-components.tsx`, `.claude/`, `.codex/`, `AGENTS.md`, `docs/consumer-commands/` |
| generator-tests | `code_generator/tests/**`: the pytest modules and the fixtures (nothing outside pytest imports a module from here; the gate scripts read a fixture directory by name) |
| generator | everything else: `code_generator/`, `prisma/schema.prisma`, `scripts/`, `package*.json`, `requirements*.txt`, `.github/`, `mobile/`, configuration, **and any path not listed** |

| Step | Layers it reads |
|---|---|
| lint, Semgrep | generator, code, cypress-support, cypress-spec, generator-tests |
| `check:security-matrix`, `test:e2e:cy:api`, named specs | generator, code, cypress-support, cypress-spec |
| pytest, readme-sync, `check:docs-only` | all |
| vitest | generator, code, generator-tests |
| `test:e2e:build`, `check:generated`, `check:handwritten-routes`, npm audit | generator, code |
| `test:e2e:cy:ui` | generator, cypress-support, cypress-spec |
| fixture E2E gates (`test:*-e2e-gate`, `test:leak-canary-gate`) | generator, cypress-support (each copies the work tree and runs Cypress with its support files), its own fixture directories |
| tsc fixture gates, mobile Playwright | generator, its own fixture directories |
| pip-audit | generator |

"Its own fixture directories" are the `code_generator/tests/fixtures/<name>/` paths the step's script names
(`fixture_dirs()`: the `scripts/*.sh|py|js` that the npm script runs, read for that path). A script that names
none, such as one that builds the path from a variable, counts as reading every file of the layer.

The table lives in `scripts/gate_plan.py` (`LAYERS`, `STEP_KINDS`). A command the table does not know makes
`plan` fail, and `code_generator/tests/test_gate_plan.py` parses every command file, so a new gate step needs an
entry there.

Consequences:

- **A fix in hand-written code only** re-runs the update-code gate plus Semgrep, in any task type. That is the
  standard an update-code task is held to. The UI suite and the fixture E2E gates carry over, and CI runs them on
  push.
- **A fix in one Cypress spec** re-runs lint, Semgrep, pytest (it reads the spec tree), `check:security-matrix`,
  readme-sync and that spec. Lint's `cleanup` removes generated output, so `test:e2e:build` runs again before the
  spec ("prerequisite" in the plan).
- **A change in `cypress/support/`** re-runs every step that runs Cypress, including the fixture E2E gates.
- **A change to one fixture** (say `dashboard_e2e_gate/schema_additions.prisma`) re-runs lint, Semgrep, vitest,
  pytest, readme-sync and the gates that name that fixture; the build, `check:generated`, both Cypress suites,
  mobile Playwright and the other fixture gates carry over. A change to a pytest module re-runs only the
  whole-tree steps. Before this layer existed, either change re-ran the whole gate.
- **A generator change, or a path the table does not know**, re-runs everything.

### Why this does not break the unconditional-step rule

`gate-exemption-must-be-machine-checkable.md` forbids a step skipped on the agent's own judgment that "my change
did not touch that". Here the script decides from the recorded tree and the changed paths. A path missing from the
table counts as a generator change, and the first gate run still runs every step. What the agent does by hand
(a pre-check run outside `gate_plan.py run`) is not recorded and saves nothing.

Limits:

- Ignored files are not part of the tree id. A change of `.env.test.local`, `node_modules` or Docker state needs
  a full run by hand.
- A step carried over against the build assumes the build on disk is the one the ledger recorded. Building
  another tree by hand in between (outside `gate_plan.py run`) breaks that assumption.

## After a failure

gate-runner (§4) applies these rules with the plan's columns:

- **Phase 0** runs to the end. Its steps are cheap, and reporting all of their failures at once lets a single
  fix address them.
- **`needs: build`**: a step that reads the build output is reported as blocked when `test:e2e:build` failed.
- **`stops later phases`** (pytest, `test:e2e:build`, `check:generated`, the tsc fixture gates): their fix most
  likely changes the generator, which every later step reads. So the current phase finishes, and no later phase
  runs.
- **Anything else** (a Cypress spec, Semgrep, a fixture E2E gate): the remaining steps keep running. Whatever
  the fix touches is re-run from the ledger, and the rest carries over.

This is only an efficiency rule. Whether a step's result can be reused is decided by the ledger, never by these
rules, so a wrong guess here costs time and never correctness. `run` enforces the part that concerns order:
after a failure the steps above may run on the same tree, after a fix the run starts again from the top
("A gate run and a fix").

## A gate run and a fix

A step reads the work tree while it runs, for many minutes in phase 2. A fix made meanwhile leaves it testing
old code, or a mix of old and new, and after the fix the steps the old run had queued would run on the new tree
before the cheap checks have seen it. Two runs at once share ports and docker projects and fail each other
(it happened: two `test:e2e:cy:ui` runs collided on port 22155, two mobile runs on their copied tree, and both
failures were first mistaken for environmental ones). `scripts/gate_plan.py` therefore enforces:

| Rule | How |
|---|---|
| One step at a time | `run` holds `<git dir>/claude-hooks/gate-run.lock` (an `flock` the kernel drops with the process) and writes what runs to `gate-run.json`. A second `run` is refused with exit 75. |
| A fix stops the run first | PreToolUse hook `guard-gate-run` blocks an Edit/Write of a file the running step reads (`step_reads()`, the layer tables above) and names `gate_plan.py stop`. A file the step does not read (docs, a fixture it does not name) stays editable, and the step's result stays valid. |
| `stop` | `python3 scripts/gate_plan.py stop` ends the running step with its whole process group (`run` starts each command in a session of its own, so servers, Cypress and the fixture gates' docker cleanup traps go with it), records nothing for it, and refuses every further `run` (exit 75) until the work tree changes. A loop that goes on to the next step therefore stops there too. `stop --clear` lifts it without a change. |
| A new tree starts at the top | `run` refuses (exit 75) a step while an earlier step of the run order has no result on the current tree: no pass that carries over, no failure recorded on this tree, not `n/a`, not blocked by a build that failed on this tree. A failure on this tree counts as a result, so after a failure the rest of the phase keeps running (the rules below); after a fix the tree is new, so the next run starts from the first step that must run. A step whose last result is a failure may always run on its own: that is how its fix is checked (for example the one fixture gate that failed) before the run from the top. A step in a later phase is refused after a `stops later phases` step failed on this tree. |
| A changed input records nothing | When files the step reads changed between its start and end (an edit through the shell, which the hook does not see), `run` records neither pass nor failure and exits 75. For `test:e2e:build`, what generate-code writes (the manifest's files, `lib/site-config.ts`, `app/[locale]/@sidebar/page.tsx`, `cypress/support/generated-tasks.ts`, `messages/`) does not count. |

Exit 75 means "nothing ran, or nothing was recorded" for one of these reasons, never a test failure. The way
out is always the same: make the fix (if any), then run the steps `python3 scripts/gate_plan.py plan <type>`
lists, in run order.

While investigating a failure, nothing needs stopping: the remaining steps keep running, which saves a run
later. Stop when the first edit to a file a running step reads is about to happen; the hook enforces it for
the Edit and Write tools.

## The Stop hook

- `gate-task` (`UserPromptSubmit`) remembers the type of a generate-schema / update-generator / add-component /
  update-code / update-docs task in `<git dir>/claude-hooks/gate-task-<session>.json`. Any other prompt removes it,
  because the Stop prompt judges only the latest request.
- `gate-verify` (`Stop`) runs the plan for that type. While a step is `run` or `specs`, it blocks the stop once
  with the list of steps. The next stop goes through (`stop_hook_active`), so stopping to ask the user or to report
  an environmental failure stays possible after saying so.
- The prompt Stop hook accepts a step reported as "carried over" (`carry` in the plan).

## Not done yet

Running independent steps in parallel, and moving the step definitions into a YAML file with an orchestrator, are
stage 4 of the design and not implemented. Consumers (app-template) keep their gates until they copy
`scripts/gate_plan.py`, the hook sub-commands and a `### Run order` block into their own command files.
