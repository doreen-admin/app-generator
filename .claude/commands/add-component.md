---
description: Add or update a UI component — build + component tests + e2e API gate + eslint.
argument-hint: <component name or description>
---

This is an **add-component** task. Read CLAUDE.md before starting.

Minimum docs to read before starting (select relevant ones):
- `docs/knowledge/dark-mode-and-hydration.md`
- `docs/knowledge/mobile-responsive-layout.md`
- `docs/knowledge/testing-cypress.md`
- `docs/knowledge/troubleshooting.md`
- Other relevant docs under `docs/knowledge/`

Task: $ARGUMENTS

## Task-specific rules

- When creating or updating a component, also create or update its component test.

## Common rules

1. `npm run lint` must pass.
2. If a gate step fails: investigate root cause → fix → re-run until it passes.
3. Always maintain compatibility between Prisma schema and JSON schema.
4. Follow model and field naming conventions.
   See `docs/knowledge/prisma-schema-conventions.md`.
5. Follow the docs (`docs/knowledge/` is the source of truth).
6. If you discover a new rule or useful skill, update the rule/skill documentation.
7. Read the docs before acting: at minimum CLAUDE.md, and relevant `docs/knowledge/` files.

## Security tests

A change that adds or alters a route, Server Action, import/export path or other mutation path needs security tests
in the same change. Follow the `security-test-matrix` skill (`.claude/skills/security-test-matrix/SKILL.md`): cover
permission denied (403), another organization (404) and invalid input for the new path, claim each cell with a
`security-cell:` marker, and prove a denied write left the database unchanged. The completion gate below blocks the
change when a cell of the matrix has neither a test nor a reasoned allowlist entry.

## Completion gate

Steps (run them in the **Run order** below):

1. `npm run lint`            — **must run before any of the generate-code steps below** (see note)
2. `npm run test:pytest`      — Python unit tests for code generator
3. `npm run test:e2e:build`  — docker:up:test + generate-code + db:push + db:generate + db:seed-baseline + build
3a. `npm run check:generated` — generated code matches templates/schema
3b. `npm run check:security-matrix` — every cell of the security matrix has a test marker or a reasoned allowlist entry (`docs/knowledge/security-test-matrix.md`); needs the `.security-manifest.json` that step `test:e2e:build` writes
3c. `npm run check:handwritten-routes` — every hand-written API route that writes has a permission check and rate limiting
4. `npm run test:vitest`     — vitest component tests
5. `npm run test:e2e:cy:api` — API Cypress specs only
5a. `npm run test:e2e:cy:spec -- <spec> [<spec> ...]` — **conditional**: only the Cypress specs the task names (see step 5a below)
6. `npm audit --omit=dev --audit-level=high`
7. `npm run check:readme-sync` — fails closed if this branch's diff touches
   README.md without also touching README_ja.md (or vice versa)

### Run order

Run the steps in this order, not in the order of their numbers (Issue #1451). Cheap checks come first, so their
failures show within minutes. `scripts/gate_plan.py` reads the `- Phase` lines; every step above appears in
exactly one of them.

- Phase 0 (cheap; run every one even after a failure): 1, 3c, 4, 6, 7
- Phase 1: 2, 3, 3a, 3b
- Phase 2: 5, 5a

- **Run every step through the ledger**: `python3 scripts/gate_plan.py run add-component <step>` runs the step's command
  and records the work tree it passed on. Before lint it runs `npm run cleanup` when generated output is present.
  For the named-specs step, pass the specs: `python3 scripts/gate_plan.py run add-component <step> <spec> ...`.
- **Re-verification after a fix**: `python3 scripts/gate_plan.py plan add-component` lists the steps that must run
  again. A step carries over its earlier pass only when no file it reads changed since that pass. The script
  decides this from the changed paths, not the agent, and an unknown path makes every step run again. This is
  the one exemption from the unconditional-step rule below, and it is machine-checked. See
  `docs/knowledge/gate-reverification.md`.
- **After a failure**: run every Phase 0 step even if one fails. In a later phase, skip a step whose `needs`
  failed or was skipped (report it as blocked), and keep running the others. After a failure of a step that
  the plan marks "stops later phases", run no step of a later phase. Stop at once on an environmental failure.
  `.claude/agents/gate-runner.md` §4 has the rule.
- **A fix ends the run**: one step runs at a time, and a step whose inputs change while it runs counts for
  nothing. Before the first edit of a fix, end a running gate with `python3 scripts/gate_plan.py stop` (the
  `guard-gate-run` hook blocks editing a file the running step reads), then run the steps
  `python3 scripts/gate_plan.py plan add-component` lists, in run order: `run` refuses (exit 75) a step while an earlier
  one has no result on the new tree, except the step that failed, which may be re-checked on its own first.
  See `docs/knowledge/gate-reverification.md` "A gate run and a fix".

**Step 1 (`npm run lint`) must run on a checkout where `generate-code` has
not yet run** — that is what CI's `Lint` job actually checks (`npm ci && npm
run lint`, no `generate-code` step, see `.github/workflows/ci.yml`). On a
worktree where `generate-code` already ran in an earlier session, run `npm
run cleanup` immediately before this step to remove the generated output
first (do **not** use `git clean` — forbidden by CLAUDE.md D004). Linting
after generate-code checks a much larger, differently-calibrated file set
than CI ever sees and has caused false gate failures unrelated to the
current change — see cmd_600 /
`docs/knowledge/lint-gate-must-match-ci-precondition.md`.

Step 2 runs unconditionally, with no "unchanged" exemption: CI's `pytest`
job runs on every push/PR to `main`/`master` with no path filter (see
`docs/knowledge/gate-exemption-must-be-machine-checkable.md` — cmd_498).

**Step 5a (named specs, conditional)** re-runs the Cypress specs the task
names — typically UI specs that failed in CI, which this gate's API-only step
5 never runs. The step applies when the task text names spec files, or
quotes or links a CI run whose Cypress log names failing specs (the
`cypress/e2e/...cy.ts` rows of the "Run Finished" table): run all of them in
one call. If the task says an E2E or UI test failed in CI but no spec can be
identified from what you have, ask the user for the spec or the CI log — do
not drop the step. Otherwise it does not apply; say so in the report. Run it
as often as needed while fixing; the gate run is the one after the final
`test:e2e:build`. A skipped or pending test in a named spec is a failure. See
`docs/knowledge/testing-cypress.md` "Re-running named specs".

Step 7 only proves both README files were touched, not that their content
actually agrees — if this task's diff includes a README.md change, bring
README_ja.md's content up to date with it (and vice versa) before this
step, not after. See `docs/knowledge/readme-en-ja-sync-gate.md`.

## Debug priority

| Failure | Investigate in this order |
|---------|--------------------------|
| Code generation fails | 1. schema (check undocumented implicit rules) → 2. generator bug |
| Build fails | 1. config → 2. schema → 3. code bug (both VCS-managed and generated) |
| Test fails | 1. generated test code bug |
| Other test fails | 1. generation logic missing a case → 2. product code bug |

> **Note**: When running typecheck (`npx tsc --noEmit`) in isolation, prefix
> with `npm run generate-code` first. See `AGENTS.md §Generated-code
> prerequisites for gates` for the full rule. `npm run lint` is the
> exception — never prefix it with `generate-code` (see Completion gate
> step 1 above).
