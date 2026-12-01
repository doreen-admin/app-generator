# Gate run order

Issue #1451. One update-generator gate took about 1 h 50 min, and a session typically ran it 2-3 times. A cheap
step (Semgrep, under a minute) sat 50 minutes into the gate, and after a one-line fix every step ran again,
including steps the fix could not affect. The first rule cuts that, without dropping a step from the run.

| Rule | Where |
|---|---|
| Cheap checks run first, and all of them run even after one fails | `### Run order` block of each `.claude/commands/<type>.md` Completion gate |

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
| 2 | Cypress, the fixture E2E gates, mobile Playwright | about 1 h 40 min |

Semgrep can run in phase 0 because `scripts/semgrep_scan.sh` generates the app it scans in a scratch copy.
`check:generated` and `check:security-matrix` read the output of `test:e2e:build` and stay in phase 1.

## Not done yet

Re-running only what a fix touches (a ledger of passed steps), keeping going after a failure that does not block
later steps, and running independent steps in parallel are stages 2-4 of the design.
