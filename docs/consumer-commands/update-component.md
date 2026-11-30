# update-component — consumer Completion gate (canonical)

Canonical text for the `## Completion gate` section of `update-component.md`
in consumer repos generated from this repo (app-generator). Consumer repos
hold a thin reference to this file instead of a standalone copy — see
`docs/knowledge/consumer-commands-canonical-source.md`.

Two-stage e2e, mirroring app-generator's own pattern
(`app-generator/.claude/commands/add-component.md §Completion gate`): the
mandatory local gate runs the API-only Cypress suite; the full suite
(including UI specs) is not a required local step — it runs automatically
at merge time via CI.

Required, in this order:

1. `npm run test:e2e:build` — prj:sync + docker:up:test + generate-code + db:push + db:generate + db:seed-baseline + build
2. `npm run lint` — must run after step 1, not before (see below for why)
3. `npm run test:e2e:cy:api` — API Cypress specs only (mandatory dev-time gate)
3a. `npm --prefix app-generator run test:e2e:cy:spec -- <spec> [<spec> ...]` — **conditional**: only the Cypress specs the task names (see "Named specs" below)
4. `npm --prefix app-generator audit --omit=dev --audit-level=high` — production-dependency vulnerability scan

Not a local step — enforced by CI instead:

5. `npm run test:e2e:cy:start` — full Cypress suite including UI specs.
   Runs automatically on push/PR to this consumer's own default integration
   branch via this repo's own `.github/workflows/ci.yml` (`e2e-tests` job).
   Do not run this locally as a gate; it's covered before merge regardless.

### Named specs (step 3a) — re-running what failed in CI

The full suite stays a CI-only step, but a UI spec that fails in this
consumer's CI can be re-run on its own. Step 3a applies when the task
text names spec files, or quotes or links a CI run whose Cypress log
names failing specs (the `cypress/e2e/...cy.ts` rows of the "Run
Finished" table; the paths are relative to `app-generator/`, exactly as
the command takes them): run all of them in one call, after step
1 (`test:e2e:build`). If the task says an E2E or UI test failed in
CI but no spec can be identified from what you have, ask the user for the
spec or the CI log — do not drop the step. Otherwise it does not apply;
say so in the report. A skipped or pending test in a named spec is a
failure. Details: `app-generator/docs/knowledge/testing-cypress.md`
"Re-running named specs".

### Why pytest and vitest are not required steps here

`npm run test:pytest` and `npm run test:vitest` (both delegate to
`app-generator/`) are **not** required steps for this task type in a
consumer repo. app-generator already runs both against its own code in its
own CI (`pytest`, `unit-tests` jobs in
`app-generator/.github/workflows/ci.yml`) — and this task type's own scope
rule already forbids touching `app-generator/`, so re-running them here
against unmodified app-generator content is redundant.

vitest specifically stays dropped even accounting for prj/-sourced content
(see the lint section below for why lint is a different case): as long as
none of the consumer's own `prj/` files is named `*.test.ts`/`*.spec.ts`,
vitest's default test discovery has nothing new to execute against `prj/`
regardless of gate ordering — it would only re-run app-generator's own
existing suite, which is already covered by app-generator's own CI. **This
repo's own current `prj/` file count and composition is a measured fact
that changes over time — see this repo's own `.claude/commands/update-component.md`
"## <this repo> specifics" section for the current number, not this file.**

### Why lint stays — and why step order matters

Unlike pytest/vitest, `npm run lint` **is** retained as a required step —
run at step 2, **after** step 1 (`test:e2e:build`, which performs
`prj:sync`), not before. ESLint has no path-based include/exclude rule
that would skip prj/-synced files, so running lint after prj:sync means it
genuinely lints all of this consumer's own `prj/` TS/TSX files at their
synced destination paths inside `app-generator/`, not just app-generator's
own templates. This is real coverage app-generator's own CI cannot
provide: app-generator's own `lint`/`unit-tests` CI jobs check out
app-generator alone with no `prj/` sibling directory, so they structurally
never see this content, no matter what changes in a consumer repo. **Do
not reorder step 2 ahead of step 1** — doing so silently drops prj/ lint
coverage back to zero.

### npm audit — why it stays

`npm --prefix app-generator audit --omit=dev --audit-level=high` remains a
required step even though app-generator's own `audit` CI job already
audits this same dependency tree: a new high/critical CVE can be published
in an already-pinned dependency *after* app-generator's own audit last
passed, with no app-generator commit to re-trigger it (a `nanoid`
vulnerability surfaced exactly this way in practice). Currently, none
of the three known consumer repos (app-template, inventory-app,
insurance-app) run an audit job in their own CI, so this local step is the
only check standing between a newly-disclosed vulnerable pin and merge in
any of them.
