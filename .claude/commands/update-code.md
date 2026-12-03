---
description: Update non-generated TypeScript or configuration — build + e2e API gate + eslint.
argument-hint: <change description>
---

This is an **update-code** task. Read CLAUDE.md before starting.

Minimum docs to read before starting:
- CLAUDE.md
- Relevant `docs/knowledge/` files for the area being changed

Task: $ARGUMENTS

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
3. `npm run test:vitest`     — vitest unit/component tests — on a fresh checkout run
   `npm run db:generate` first (the Prisma client must exist; CI's Unit Tests job does the same)
4. `npm run test:e2e:build`  — docker:up:test + generate-code + db:push + db:generate + db:seed-baseline + build
4a. `npm run check:generated` — generated code matches templates/schema
4b. `npm run check:security-matrix` — every cell of the security matrix has a test marker or a reasoned allowlist entry (`docs/knowledge/security-test-matrix.md`); needs the `.security-manifest.json` that step `test:e2e:build` writes
4c. `npm run check:handwritten-routes` — every hand-written API route that writes has a permission check and rate limiting
5. `npm run test:e2e:cy:api` — API Cypress specs only
5a. `npm run test:e2e:cy:spec -- <spec> [<spec> ...]` — **conditional**: only the Cypress specs the task names (see step 5a below)
6. `npm audit --omit=dev --audit-level=high`
7. `npm run check:readme-sync` — fails closed if this branch's diff touches
   README.md without also touching README_ja.md (or vice versa)

### Run order

Run the steps in this order, not in the order of their numbers (Issue #1451). Cheap checks come first, so their
failures show within minutes. `scripts/gate_plan.py` reads the `- Phase` lines; every step above appears in
exactly one of them.

- Phase 0 (cheap; run every one even after a failure): 1, 4c, 3, 6, 7
- Phase 1: 2, 4, 4a, 4b
- Phase 2: 5, 5a

- **Run every step through the ledger**: `python3 scripts/gate_plan.py run update-code <step>` runs the step's command
  and records the work tree it passed on. Before lint it runs `npm run cleanup` when generated output is present.
  For the named-specs step, pass the specs: `python3 scripts/gate_plan.py run update-code <step> <spec> ...`.
- **Re-verification after a fix**: `python3 scripts/gate_plan.py plan update-code` lists the steps that must run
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
  `python3 scripts/gate_plan.py plan update-code` lists, in run order: `run` refuses (exit 75) a step while an earlier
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

Steps 2 and 3 run unconditionally, with no "unless affected" exemption: CI's
`unit-tests` and `pytest` jobs run on every push/PR to `main`/`master` with
no path filter, so a local gate that conditionally skips either can go green
while CI goes red on the same commit (see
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

## Write-once side-effect hooks (`service_after_create.ts` / `_update.ts` /
`_delete.ts` / `_approve.ts` / etc.)

Two automated checks already exist for these hooks and should not be
second-guessed by hand: `validate.py`'s write-once stub asymmetry check
(rejects an implemented `service_after_create.ts` with a still-untouched
`service_after_update.ts`/`_delete.ts` counterpart) and the write-once
side-effect round-trip test pattern (`docs/knowledge/write-once-side-
effect-roundtrip-test.md` — proves a hook's forward and revert edits are
both actually reversible). Both are file-level or behavior-level machine
checks. What they cannot see is judgment — the items below are exactly the
gap between what those checks cover and what a human has to decide.

1. **Did you provide a way back?** The asymmetry check only sees "a hook
   file exists or it doesn't" — it cannot tell whether the update/delete
   hook you wrote actually *undoes* what the create hook did, only that
   something is there. If you implement a hook that has a side effect,
   write the round-trip test from `docs/knowledge/write-once-side-effect-
   roundtrip-test.md` for it — this is not optional once the hook exists.
   If the round-trip test for your hook has to be hand-written rather than
   generated (most cases today — see that doc's "Why there is no generated
   per-entity spec" section), write it anyway and record the reason inline
   next to the test.

2. **Protecting a reference outside an approval flow.** Whether editing or
   deleting some row would break a side effect that already fired on a
   *different* row referencing it is, outside an approval flow, something
   only reading the actual hook code can answer — there is no schema
   signal an automated check could key off. There is no generic tooling
   for this case. If you are implementing or reviewing a hook whose effect
   depends on data reachable through a foreign key, trace every entity
   that references it by hand and decide case by case.

3. **Protecting a reference inside an approval flow.** When an approval-
   time side effect (`service_after_approve.ts`) reads a value from
   *another* entity (entity B approved, B has an FK to A, the hook reads a
   field on A), do not lock A's entire row once an approved B exists that
   references it — reference/master data (item, organization, bin,
   location, supplier, and the like) is read by many other transactions
   independently of B, and a blanket lock on the whole row breaks all of
   them. Instead, add a hand-written check to *A's own*
   `service_validation_custom.ts` that rejects a change only to the
   specific field(s) the approved hook actually reads, only while an
   approved B still references A. This is the same pattern already used
   for FK-crossing rules elsewhere in this generator family (see whichever
   consumer schema already declares one, as a working reference) — it is
   not a new mechanism, just applying the existing one here. Do not
   introduce a new `x-*` declaration key for this; express it as ordinary
   hand-written validation code.

4. **A Proxy View that reopens editing after approval.** If a Proxy View
   exposes a field for editing once its backing row is already approved,
   check first whether that field is one a `service_after_approve.ts` hook
   reads or writes. If it is, do not let the Proxy View write it directly
   — route the change through a change-request entity plus its own
   approval, the same way any other post-approval change to an audited
   record should be handled, rather than a bare edit that silently
   bypasses whatever the approval hook already did.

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
