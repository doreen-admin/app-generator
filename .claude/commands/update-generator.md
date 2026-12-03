---
description: Update the Python code generator or templates — pytest + full build + e2e API gate + eslint.
argument-hint: <generator change description>
---

This is an **update-generator** task. Read CLAUDE.md before starting.

Minimum docs to read before starting:
- `docs/knowledge/prisma-schema-conventions.md`
- `docs/knowledge/schema-yaml-configuration.md`
- `docs/knowledge/code-generation-custom-extensions.md`
- `docs/knowledge/testing-cypress.md`
- `docs/knowledge/troubleshooting.md`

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

1. `npm run lint`             — **must run before any of the generate-code steps below** (see note)
2. `npm run test:pytest`       — Python unit tests for code generator; includes `check:tracked-generated-imports` (no tracked source imports a git-ignored generated file), the e2e gate scripts' single-run lock (`docs/knowledge/gate-tooling-guards.md`) and the opt-in feature coverage check (every schema key the generator reads is declared in a schema this gate builds, `docs/knowledge/optin-feature-gate-coverage.md`)
3. `npm run test:vitest`      — vitest unit/component tests — on a fresh checkout run
   `npm run db:generate` first (the Prisma client must exist; CI's Unit Tests job does the same)
4. `npm run test:mention-gate` — fixture-schema generate-code → tsc check (see below)
4a. `npm run test:mention-gate-plain-image` — same mention fixture with `user.image` as a plain `format: uri` column instead of a direct-attachment FK → tsc check (see below)
5. `npm run test:decimal-gate` — fixture-schema generate-code → tsc check (see below)
6. `npm run test:oto-mandatory-gate` — required one-to-one selector fixture generate-code → tsc check (see below)
7. `npm run test:oto-decimal-gate` — one-to-one selector target with a Decimal column fixture generate-code → tsc check (see below)
8. `npm run test:chart-decimal-gate` — x-display.chart with a required Decimal column fixture generate-code → tsc check (see below)
9. `npm run test:chart-scalar-gate` — x-display.chart with a required plain Int column and two required non-start/end DateTime columns (`format: date-time` and `format: date`) fixture generate-code → tsc check (see below)
10. `npm run test:approval-lockdown-gate` — x-approval value-lockdown fixture generate-code → tsc check (see below)
11. `npm run test:payment-gate` — x-payment fixture generate-code → tsc check (see below)
12. `npm run test:direct-attachment-gate` — x-relationship type:direct FK fixture generate-code → tsc check (see below)
13. `npm run test:uri-kind-gate` — x-uri-kind list-page/editable-child-DataGrid fixture generate-code → tsc check (see below)
14. `npm run test:filter-sort-gate` — single entity carrying every ColumnFilterKind (enum/boolean/number/decimal/date/date-time/time/string) fixture generate-code → tsc check (see below)
14a. `npm run test:child-datagrid-e2e-gate` — **path-triggered** (see "Steps 14a-14h" below): builds and RUNS a fixture app (default schema + the dedicated fixture schema) and runs its Cypress specs: embedded child DataGrid written from the parent screens (see below)
14b. `npm run test:list-child-e2e-gate` — **path-triggered** (see "Steps 14a-14h" below): builds and RUNS a fixture app (default schema + the dedicated fixture schema) and runs its Cypress specs: a child embedded with `x-outputType: list` shown on the parent's screens, and association add / remove from the parent screen (see below)
14c. `npm run test:comment-rest-e2e-gate` — **path-triggered** (see "Steps 14a-14h" below): builds and RUNS a fixture app (default schema + a commentable entity scoped by organization) and runs its Cypress specs: the REST routes for adding, editing and deleting a comment, the @-mention user search, and the attachments route for an `attachable` bridge owner (see below)
14d. `npm run test:scheduled-task-e2e-gate` — **path-triggered** (see "Steps 14a-14h" below): builds and RUNS a fixture app (default schema + three scheduled tasks) and runs its Cypress API specs: the scheduled-task admin REST routes `/api/scheduled-task-runs` (see below)
14e. `npm run test:version-of-e2e-gate` — **path-triggered** (see "Steps 14a-14h" below): builds and RUNS a fixture app (default schema + an `x-version-of` identity and version entity) and runs its Cypress API specs: version number at approval, one open draft per identity, `current_version_id`, deletion of settled non-approved drafts, the new version screen, the identity tombstone (see below)
14f. `npm run test:security-matrix-e2e-gate` — **path-triggered** (see "Steps 14a-14h" below): builds and RUNS a fixture app (default schema + organization-scoped entities that refer to each other by foreign key, with an assignee, invalidation, approval, attachments, comments, splitting and an `x-filter-values` view), runs `check:security-matrix` on the merged schema, then the generated API specs of those entities (see below)
14g. `npm run test:leak-canary-gate` — **path-triggered** (see "Steps 14a-14h" below): builds and RUNS a fixture app (default schema + a fixture entity with a write-only field), seeds a unique marker into every secret field and secret environment variable (`code_generator/leak_canary.yaml`), crawls every GET route behind a recording proxy and fails when a marker appears in a response, export, header, download name, redirect, the server output, the client bundle or a source map (see `docs/knowledge/leak-canary-test.md`)
14h. `npm run test:dashboard-e2e-gate` — **path-triggered** (see "Steps 14a-14h" below): builds and RUNS a fixture app (default schema + a dashboard data source with a column of every filter kind and a foreign key labelled through a relation) and runs its Cypress specs: widget filter conditions through the aggregate route, the dashboard save routes and the widget editor's filter panel, and dotted-labelField foreign-key labels (see below)
15. `npm run test:e2e:build`   — docker:up:test + generate-code + db:push + db:generate + db:seed-tenant + build
16. `npm run check:generated`  — generated code matches templates/schema
16a. `npm run check:security-matrix` — every cell of the security matrix (`code_generator/security_matrix.yaml`) has a test marker or an allowlist entry with a reason (see `docs/knowledge/security-test-matrix.md`); runs on the generated tree right after step 16
16b. `npm run check:handwritten-routes` — every hand-written API route that writes has a permission check and rate limiting
16c. `bash scripts/semgrep_scan.sh` — the project Semgrep rules: fixture test (`semgrep test`), then a scan of the sources and of a freshly generated app (any finding fails). Needs `semgrep` (`python3 -m pip install 'semgrep==1.183.0'`); the script exits 3 with a message when it is missing, so the step fails closed and is never skipped (see `docs/knowledge/ci-security-workflows.md`)
17. `npm run test:e2e:cy:api`  — API Cypress specs only
18. `npm run test:e2e:cy:ui`   — non-API Cypress specs (desktop, mobile and `cypress/e2e/auth/**`); the auth MFA spec needs `MOCK_GOOGLE_OAUTH_TEST=true` in `.env.test.local`, as the `e2e-tests` CI job sets it; keep `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` empty in the worktree's `.env.test.local` (a copied real value makes the auth specs fail with a 500 on `/api/auth/callback/google`) while leaving `MOCK_GOOGLE_OAUTH_TEST=true` set
19. `npm audit --omit=dev --audit-level=high`
20. `pip-audit -r requirements.txt`
21. `npm run check:readme-sync` — fails closed if this branch's diff touches
    README.md without also touching README_ja.md (or vice versa)
22. `npm run test:e2e:mobile:pw` — **path-triggered**: builds and RUNS the Expo web app in three modes (fixture, default, scheduled) and runs its Playwright specs; about 20 minutes (see below)

### Run order

Run the steps in this order, not in the order of their numbers (Issue #1451). Cheap checks come first, so their
failures show within minutes. `scripts/gate_plan.py` reads the `- Phase` lines; every step above appears in
exactly one of them.

- Phase 0 (cheap; run every one even after a failure): 1, 16b, 16c, 3, 19, 20, 21, 4, 4a, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14
- Phase 1: 2, 15, 16, 16a
- Phase 2: 17, 14a, 14b, 14c, 14d, 14e, 14f, 14g, 14h, 18, 22

- **Run every step through the ledger**: `python3 scripts/gate_plan.py run update-generator <step>` runs the step's command
  and records the work tree it passed on. Before lint it runs `npm run cleanup` when generated output is present.
  For the named-specs step, pass the specs: `python3 scripts/gate_plan.py run update-generator <step> <spec> ...`.
- **Re-verification after a fix**: `python3 scripts/gate_plan.py plan update-generator` lists the steps that must run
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
  `python3 scripts/gate_plan.py plan update-generator` lists, in run order: `run` refuses (exit 75) a step while an earlier
  one has no result on the new tree, except the step that failed, which may be re-checked on its own first.
  See `docs/knowledge/gate-reverification.md` "A gate run and a fix".

**Specs named by the task (for example UI specs that failed in CI)**: steps 17 and 18 already run every
Cypress spec, so they need no gate step of their own here. While fixing, re-run just those specs after
`test:e2e:build` with `npm run test:e2e:cy:spec -- <spec> [<spec> ...]` (see
`docs/knowledge/testing-cypress.md` "Re-running named specs"), and name them in the report's step 17/18
lines.

**Steps 14a-14h (fixture E2E gates, path-triggered)**: each of these builds and runs a whole fixture app,
several minutes apiece (step 14a about 8-10), so locally a gate runs only when the change touches a path it exercises. In
phase 2, steps 17 and 18 (the repository's own app) are the Cypress runs that always happen. The decision is
mechanical, not a judgment call: `python3 scripts/fixture_e2e_gate_applies.py <npm-script>` (for example
`test:dashboard-e2e-gate`; default base `origin/develop`, pass `--base <ref>` if the branch forked
elsewhere, `-v` for the reason, `--list` for every list) prints `yes` or `no` from the diff between the merge
base and the work tree, untracked files included, and prints `yes` when it cannot resolve the base or does
not know the gate. `python3 scripts/gate_plan.py plan update-generator` calls it and shows a gate whose answer
is `no` as `n/a`; report it with that reason. The lists hold each gate's fixture directory, check script and
shared machinery (`scripts/compose_child_datagrid_e2e_fixture.py`, `scripts/gate_run_lock.sh`,
`scripts/run-e2e.js`, `cypress.config.ts`), plus the generator modules, templates, hand-written components and
Cypress support files of the feature the fixture exists for; the script holds the authoritative lists. They
are deliberately narrow: a change to the shared generator core (`build_context.py`, `generators.py`,
`form_upsert.tsx.jinja2`, `service.ts.jinja2`, ...) triggers no fixture gate locally. Steps 17 and 18 cover
such a change locally, and CI runs every fixture gate on every push that is not docs-only, so a regression
the narrow lists miss is still caught before merge. When you know your change reaches a fixture's feature by
a path its list lacks, run that gate anyway (`python3 scripts/gate_plan.py run update-generator <step>` runs
an `n/a` step too) and add the path to its list. When a fixture E2E gate fails in CI on a change the script
said `no` to, add the path that caused it to that gate's list in the same fix. A new fixture E2E gate needs an
entry in `GATES`; `code_generator/tests/test_gate_plan.py` fails until it has one, and fails when a pattern no
longer matches any tracked file.

**Step 22 (`test:e2e:mobile:pw`, path-triggered)**: unlike steps 2-14, and like steps 14a-14h, this step runs only when the change
touches a path the mobile suite exercises. The decision is mechanical, not a judgment call:
`bash scripts/mobile_pw_gate_applies.sh` (default base `origin/develop`; pass another base ref if the
branch forked elsewhere) prints `yes` or `no`, and prints `yes` when it cannot resolve the base. The paths
are `mobile/**`, `code_generator/templates/mobile/**`, `code_generator/mobile_entities.py`,
`code_generator/mobile_nav.py`, `code_generator/mobile_release.py`, `code_generator/generate.py`,
`code_generator/validate.py`, `code_generator/tests/fixtures/mobile_entity_e2e_gate/**`,
`code_generator/tests/fixtures/scheduled_task_e2e_gate/**`, `scripts/compose_child_datagrid_e2e_fixture.py`,
`scripts/run_mobile_entity_playwright.sh`, `scripts/mobile_pw_gate_applies.sh` and `.github/workflows/ci.yml`; the script holds the
authoritative list. `build_context.py` is not on it (it holds no mobile logic).
Run `npm run test:e2e:mobile:pw` when the answer is `yes`; it runs `scripts/run_mobile_entity_playwright.sh`,
which starts its own disposable stack per mode (own docker project, derived ports), so it runs locally
without CI. A `no` answer is a skip you may state in the report together with the script output. The
bare `npm run test:e2e:mobile:pw:raw` is not a gate command: it refuses to run without a prepared stack. The
same list drives the CI job `mobile-playwright` (`.github/workflows/ci.yml`), which is independent of the
other jobs. The specs are bound to this repository's default and fixture schemas, so app-template does not
run them (see `docs/knowledge/mobile-app.md`). The unconditional-step rule above covers steps 2-14 only (not 14a-14h).

**Step 1 (`npm run lint`) must run on a checkout where `generate-code` has
not yet run** — that is what CI's `Lint` job actually checks (`npm ci && npm
run lint`, no `generate-code` step, see `.github/workflows/ci.yml`). On a
fresh worktree this is naturally true if lint runs first. On a worktree
where `generate-code` already ran in an earlier session, run `npm run
cleanup` immediately before this step to remove the generated output first
(do **not** use `git clean` — forbidden by CLAUDE.md D004).

Running lint *after* generate-code silently lints ~700 additional generated
files (Cypress specs, helpers, etc.) that CI's Lint job never sees, and
against a totally different (much larger) warning count than the
`--max-warnings 20` ceiling was calibrated against — this is not a
theoretical risk: it is exactly what happened in cmd_554 (2026-08-04), whose
gate run reported "15 warnings ≤ N=20, PASS" while `develop`'s actual
post-generate-code warning count was already 93 at that same commit
(verified independently, 2026-08-07, cmd_600) — the "15" cmd_554 measured is
byte-for-byte the pre-generate-code count (7 `no-unused-expressions` + 5
`no-img-element` + 3 `no-unused-vars`), not the post-generate-code state
their own build step had just produced. There was never a 15→93
*regression* between commits — the ratchet was calibrated against the wrong
axis from the day it was introduced, and every subsequent local gate run
that lints post-generate-code inevitably reports a "regression" against a
number CI can never reproduce. Running lint first (matching CI's exact
condition) makes local and CI agree on the same count by construction; see
`docs/knowledge/lint-gate-must-match-ci-precondition.md`.

Steps 2, 3, 4, 4a, 5, 6, 7, 8, 9, 10, 11, 12, 13, and 14 run unconditionally, with no "unchanged" exemption: CI's
`unit-tests` (`npm run test:vitest`), `pytest` (Python Generator Tests),
`mention-gate-fixture`, `mention-gate-plain-image-fixture`, `decimal-gate-fixture`, `oto-mandatory-gate-fixture`,
`oto-decimal-gate-fixture`, `chart-decimal-gate-fixture`,
`chart-scalar-gate-fixture`, `approval-lockdown-gate-fixture`,
`payment-gate-fixture`, `direct-attachment-gate-fixture`,
`uri-kind-gate-fixture`, and `filter-sort-gate-fixture`
jobs run on every push/PR to `main`/`master` with no path filter, so a local
gate that conditionally skips any of them can go green while CI goes red on
the same commit. This exact gap caused PR #218's Unit Tests job to fail after
cmd_493 (see `docs/knowledge/gate-exemption-must-be-machine-checkable.md` —
cmd_498, the third recurrence of "gate ≠ CI").

**Step 4 (`test:mention-gate`, cmd_535)**: runs a small, standalone fixture
entity (commentable + comment + `x-mention: true`) through the real
`build_user_schema.py` → `generate.py` → `tsc --noEmit` pipeline and
type-checks just the two generated files that carry the
`named_constants and has_commentable` branch — the branch cmd_532 found
broken (`c.creator_id` read off a comment type that only ever declares
`c.creator?.id`), and that this repo's own `test:e2e:build` (step 15) can
never catch because no entity in this repo's own `json_schema.yaml` wires a
`commentable` relation. ~4s. See `docs/knowledge/mention-system.md`
"cmd_532: creator include fix and gate-blind-spot confirmation" and
"Fixture gate: how to grow it" for what this covers, what it deliberately
does not (only this one branch — this repo's templates have on the order of
700 `{% if %}` branches total, most still uncovered by any fixture), and how
to extend it to a new dark branch.

**Step 4a (`test:mention-gate-plain-image`)**: sibling of step 4. It runs the
same commentable + comment + `x-mention: true` shape through the same
`build_user_schema.py` → `generate.py` → `tsc --noEmit` pipeline, but with
`user.image` kept as a plain `format: uri` string column. Step 4's fixture
declares `user.image` as a direct-attachment FK, so it only type-checks one of
the two Prisma select shapes the comment/mention creator avatar select can
produce (`image: { select: { path: true } }` vs `image: true`); a consumer that
declares `x-mention: true` without having adopted the FK shape is equally
valid. ~6s, no database. See `scripts/check_mention_gate_plain_image_fixture.sh`.

**Step 5 (`test:decimal-gate`, cmd_705)**: same shape as step 4, for a
different dark branch — a fixture entity with a required and a nullable
`Decimal` column (each with an explicit `@db.Decimal(p, s)` scale),
type-checking `getters.ts` (the `.toString()` serialization a Decimal
column needs to cross the Server-to-Client Component boundary without
throwing), `FormUpsert.tsx` (the `AppFieldText`-based decimal input
rendering), `form_validation.ts`/`service_validation.ts` (the
`DECIMAL_FIELDS` numeric-format check), and the CSV import route (the
`'decimal'` `ts_type` coercion). This repo's own `json_schema.yaml` has zero
Decimal-typed fields, so none of these branches are ever compiled by step 15
otherwise. ~6s. See `scripts/check_decimal_gate_fixture.sh`.

**Step 6 (`test:oto-mandatory-gate`, cmd_704 [2-a])**: runs a
third, unrelated small fixture entity pair (`oto_gate_target`, a
`type: one-to-one` selector target with its own list/view/new/edit pages,
and `oto_gate_item`, whose FK to it is REQUIRED — non-nullable) through the
same `build_user_schema.py` → `generate.py` → `tsc --noEmit` pipeline and
type-checks the generated `page_new.tsx` + `getters.ts` — the branch cmd_704
found broken (`build_context.py`'s `required_relation_fields` rebuilt a
single `initial{Target}s` name in `page_new.tsx.jinja2` for both
`parent_rels_raw` and `selector_oto_rels` entries, but the latter actually
destructures as `initialAvailable{Target}s`), and that this repo's own
`test:e2e:build` (step 15) can never catch because no entity in this repo's
own `json_schema.yaml` — nor any currently known consumer schema — has a
required one-to-one selector FK. ~5s. A separate fixture from
`test:mention-gate` rather than an extension of it: unrelated branch, kept
legible per fixture. See
`code_generator/tests/fixtures/oto_mandatory/json_schema.yaml`'s header for
the extend-vs-new-fixture rationale and
`scripts/check_oto_mandatory_gate_fixture.sh` for the check itself.

**Step 7 (`test:oto-decimal-gate`, cmd_754[2])**: runs a fourth, unrelated
small fixture entity pair (`oto_decimal_gate_target`, a one-to-one selector
target carrying a Decimal column, and `oto_decimal_gate_item`, whose FK to
it is a nullable `type: one-to-one` selector) through the same
`build_user_schema.py` → `generate.py` → `tsc --noEmit` pipeline and
type-checks the generated `page_new.tsx` + `page_edit.tsx` + `getters.ts`
— the branch cmd_754 found broken:
`getAvailable{Target}sFor{Parent}` (getters.ts.jinja2), the one-to-one
selector's "available options" getter, returned the target's raw Prisma
rows unconditionally, unlike `search{Parent}Options`
(`decimal_display_columns` `.toString()` override) and
`relationship_mapping` (`deepStringifyDecimals` wrap for an embedded
relation) — neither of which this getter is. A Decimal column on the
selector's target hit `TS2322` at the `page_new.tsx`/`page_edit.tsx` call
site, where the raw rows are handed straight to a Client Component prop
typed against the generated (Decimal-as-string) interface. Distinct from
step 6 (`test:oto-mandatory-gate`, the required-selector init-var naming
branch — unrelated) and step 5 (`test:decimal-gate`, an entity's own
columns / an *embedded* relation's Decimal columns — not the OTO
selector's separate `getAvailable...` getter). This repo's own
`json_schema.yaml` has no one-to-one selector FK at all, so none of this is
ever compiled by step 15 otherwise. ~7s. See
`code_generator/tests/fixtures/oto_decimal_gate/json_schema.yaml`'s header
for the new-fixture-vs-extend rationale and
`scripts/check_oto_decimal_gate_fixture.sh` for the check itself.

**Step 8 (`test:chart-decimal-gate`, cmd_755[1])**: runs a fifth, unrelated
small fixture entity pair (`chart_decimal_gate_row`, the chart's `row_by`
target, and `chart_decimal_gate_item`, which declares `x-display.chart`
and carries a REQUIRED Decimal column) through the same
`build_user_schema.py` → `generate.py` → `tsc --noEmit` pipeline and
type-checks the generated `chart-getters.ts` + `chart/page.tsx` — the
branch cmd_755 found broken: `get{Parent}sForChart`
(chart_getters.ts.jinja2), generated only when `x-display.chart` is
declared, assigned a required Decimal column straight off the raw Prisma
row (`{{ field }}: item.{{ field }},`) into a field the generated
`{Parent}ForChart` interface types as `string` (`chart_context()` in
`generators.py` resolves a Decimal column's JSON-schema type as `string`
per cmd_705's `_prisma_decimal_type` marker, but the raw row value is a
`Prisma.Decimal` instance) — a `TS2322` at build time. Distinct from step 5
(`test:decimal-gate`, an entity's own columns via `getters.ts`'s
`decimal_display_columns` — not this chart-specific getter) and step 7
(`test:oto-decimal-gate`, a one-to-one selector's separate
`getAvailable...` getter — unrelated code path). This repo's own
`json_schema.yaml` has no entity combining `x-display.chart` with a
required Decimal column, so none of this is ever compiled by step 15
otherwise. ~5s. See
`code_generator/tests/fixtures/chart_decimal_gate/json_schema.yaml`'s
header for the new-fixture-vs-extend rationale and
`scripts/check_chart_decimal_gate_fixture.sh` for the check itself.

**Step 9 (`test:chart-scalar-gate`)**: runs a sixth, unrelated small
fixture entity pair (`chart_scalar_gate_row`, the chart's `row_by` target,
and `chart_scalar_gate_item`, which declares `x-display.chart` and carries
a REQUIRED plain Int column, two REQUIRED DateTime columns other than
`start_time`/`end_time` (one `format: date-time`, one `format: date`), and
a REQUIRED Boolean column) through the same `build_user_schema.py` →
`generate.py` → `tsc --noEmit` pipeline, type-checks the generated
`chart-getters.ts` + `chart/page.tsx`, and greps the generated interface to
prove the excluded columns are actually absent (a green `tsc` run alone
does not prove a column was dropped from the projection). Covers two
branches `chart_context()` (`generators.py`) has gotten wrong across two
rounds: a required plain Int/Float column was dropped from the chart
projection entirely (no interface field, no tooltip candidate, no
documented reason — an asymmetry with a required string column, which was
projected; fixed first), and a required DateTime column was assigned
straight off the raw Prisma row into a field the generated
`{Parent}ForChart` interface types as `string` — the same "raw Prisma
value into a field typed `string`" `TS2322` class step 8 fixed for
Decimal, just for a different type (fixed second, and that fix itself only
checked `format == 'date-time'`, so a required `format: date` column fell
through to the plain-string branch and kept the exact same bug — the
`format: date` column in this fixture exists specifically to close that
gap). Every DateTime column, whatever its format, is now excluded from the
chart projection entirely (client-side formatting is needed for correct
local-time display, out of the generator's scope here; start_field/
end_field already carry the chart's time information). The fixture's
required Boolean column also proves that type is deliberately excluded
from the projection (no interface field), not a silent drop. Distinct from
step 8 (`test:chart-decimal-gate`, the chart's required-Decimal-column
branch — unrelated code path, and not extended by this fixture to keep
this fixture's build/type-check independent of that one's own scope and
history). This repo's own `json_schema.yaml` has no entity combining
`x-display.chart` with a required Int/Float or extra required DateTime
column, so none of this is ever compiled by step 15 otherwise. ~5s. See
`code_generator/tests/fixtures/chart_scalar_gate/json_schema.yaml`'s
header for the new-fixture-vs-extend rationale and
`scripts/check_chart_scalar_gate_fixture.sh` for the check itself.

**Step 10 (`test:approval-lockdown-gate`, cmd_732)**: a seventh, unrelated
small fixture entity (`approval_lockdown_gate_item`, a nativeEnum `status`
field with `x-approval.on_approved`/`on_rejected.set_fields` declared on
it) run through the same `build_user_schema.py` → `generate.py` → `tsc
--noEmit` pipeline and type-checks `FormUpsert.tsx` (the disabled-but-
present option rendering for a value only the approval/rejection workflow
may write), `service_validation.ts` (the `APPROVAL_LOCKED_FIELDS`
create/update check shared by the REST API route and the Server Action
write path), and the CSV import route (`api_import_route.ts.jinja2`'s
duplicate of the same check — CSV import bypasses the service layer
entirely). Also asserts the expected markers actually appear in the
generated output (`APPROVAL_LOCKED_FIELDS`, the locked value, and
`disabled: true`), since `tsc` alone would pass just as well on an entity
whose locked-value branch silently didn't render. This repo's own
`json_schema.yaml` declares no `x-approval` entity, so none of these
branches are ever compiled by step 15 otherwise. ~6s. See
`scripts/check_approval_lockdown_gate_fixture.sh`.

**Step 11 (`test:payment-gate`)**: same shape as steps 4-10, for the
write-once Stripe integration stubs (`lib/stripe.ts`,
`app/api/webhooks/stripe/route.ts`)
emitted when a fixture entity declares `x-payment: true`. Exists because
`code_generator/tests/test_payment_gate_fixture.py` only proves the stubs
are *written* — it never proves the written TypeScript actually
type-checks, and this repo's own `test:e2e:build` (step 15) never compiles
these stubs either, because no entity in this repo's own `json_schema.yaml`
declares `x-payment: true`. That gap is exactly how a stale Stripe SDK
`apiVersion` literal (hardcoded in `stripe_lib_stub.ts.jinja2`) shipped
undetected and broke `next build` in any consumer that actually declared
`x-payment: true` — the literal drifts on every `stripe` SDK bump,
including patch bumps within the same `^` caret range, because the SDK's
own `LatestApiVersion` type is baked fresh into each published version. The
fix removes the literal rather than replacing it with a newer one (a
`props.apiVersion || DEFAULT_API_VERSION` fallback in the SDK's own source
makes omission behaviorally identical to pinning the current version,
without a stale literal to go stale again). ~4-6s. See
`scripts/check_payment_gate_fixture.sh`.

**Step 12 (`test:direct-attachment-gate`, cmd_788)**: an eighth, unrelated
small fixture entity (`direct_attachment_gate_item`, with a nullable and a
REQUIRED `x-relationship: { target: attachment, type: direct }` FK field)
run through the same `build_user_schema.py` → `generate.py` → `tsc
--noEmit` pipeline and type-checks the generated new/edit page
(`FormUpsert.tsx`'s `SingleAttachmentUpload` interactive widget), view page
(`FormView.tsx`'s `SingleAttachmentDisplay` readonly rendering), and
`getters.ts` (`get{Parent}Detail`'s decrypt/strip pass for
`encrypted_original_name`/`name_iv` — the direct-attachment analogue of the
existing `has_attachable` treatment, cmd_356). A brand-new feature this
repo's own `test:e2e:build` (step 15) never compiles, because no entity in
this repo's own `json_schema.yaml` declares `x-relationship.type: direct`,
and neither does any currently known consumer schema. Deliberately narrow:
does NOT cover a direct-attachment field rendered as a DataGrid child cell
(an open design question tracked separately, not yet landed) or
`x-uri-kind: file` (cmd_776(3))'s own dedicated call site (exercised only
transitively, via the same two components' `mode='fk'` import — grow this
fixture, or add a sibling one, if that branch needs its own coverage).
~5-7s. See `scripts/check_direct_attachment_gate_fixture.sh`.

**Step 13 (`test:uri-kind-gate`, cmd_792)**: a ninth, unrelated fixture
parent/child pair (`uri_kind_gate_wrapper` / `uri_kind_gate_item`) run
through the same `build_user_schema.py` → `generate.py` → `tsc --noEmit`
pipeline, type-checking `app/[locale]/uri_kind_gate_wrapper/page.tsx`
(`page_list_context`'s list-page `ResponsiveListClient`/`DataGridClient`
`uriKind: 'link'` wiring for a `format: uri`/`x-uri-kind: link` field
listed in `x-display.table`) and
`components/uri_kind_gate_wrapper/column_def.tsx` (`column_def_context`'s
editable child DataGrid, which has no uri/image branch at all — both
`link` and the default `image` kind fall through to a plain editable text
cell, a deliberate cmd_792 decision: a URL is a legitimate thing to type
into an editable cell, unlike an image, which is why images are never
drawn inside any grid cell in this codebase — that restriction applies to
*drawing* an image, not to disabling editing of a uri-typed column). This
repo's own `json_schema.yaml` has one `format: uri` field (`attachment.path`
— `user.image` moved to a direct-attachment FK), and it is never listed in
an `x-display.table`
column set nor embedded as a one-to-many child's column, so this repo's
own `test:e2e:build` (step 15) never compiles either branch. ~4-5s. See
`scripts/check_uri_kind_gate_fixture.sh`.

**Step 14 (`test:filter-sort-gate`, cmd_1200(c))**: a tenth, unrelated
fixture entity (`filter_sort_gate_item`) carrying every `ColumnFilterKind`
`lib/_pagination.ts` dispatches on at once — a native Prisma enum
(`status`), `boolean` (`is_active`), `number` (`priority`), `Decimal`
(`amount`), `format: date` (`valid_on`), `format: date-time`
(`started_at`), and `format: time` (`daily_time`), alongside the plain
`string` (`name`) every fixture already carries — run through the same
`build_user_schema.py` → `generate.py` → `tsc --noEmit` pipeline,
type-checking `getters.ts` (`FIELD_KINDS`/`ENUM_MEMBERS`/`DECIMAL_SCALES`
const declarations, all populated together), `form_validation.ts`/
`service_validation.ts`, and `FormUpsert.tsx`. This repo's own
`json_schema.yaml` has zero enum/boolean/decimal/date-kind columns among
its own (`api: true`, `test: true`, `list: true`) entities (confirmed
empirically — see the coverage header `cmd_1200(b)` generates into
`cypress/e2e/api/_filter_sort_matrix_gen.cy.ts`), so this repo's own
`test:e2e:build` (step 15) never compiles any of these branches, let alone
all of them coexisting on one entity at once — the one shape a per-kind
regression (e.g. an object-literal generation collision once every kind is
emitted together, not just one at a time) could hide in. ~6-7s (measured:
6.6s, in the same order of magnitude as `test:decimal-gate`'s ~6.4-6.6s and
`test:mention-gate`'s ~7.8s baseline). Since Issue #901 a column the list
does not search (no index of its own) drops out of `FIELD_KINDS` with `tsc`
still green, so the script also asserts each column's kind in `FIELD_KINDS`
and the decimal scale (see `docs/knowledge/list-filter-sort-column-type-dispatch.md`
"Fixtures that cover every kind"). See
`scripts/check_filter_sort_gate_fixture.sh`.

**Step 14a (`test:child-datagrid-e2e-gate`)**: the one gate that builds and
RUNS an app. `scripts/check_child_datagrid_e2e_gate_fixture.sh` copies the
working tree into a disposable `.generated-child-datagrid-e2e-gate/`, merges
the entities of `code_generator/tests/fixtures/child_datagrid_e2e_gate/` (a
dedicated schema: `json_schema.yaml`, `schema_additions.prisma`,
`schema_relations.json`) into the copy's schema, then runs the repository's own
`npm run test:e2e:build` and `scripts/run-e2e.js` inside the copy, executing
only the specs in that fixture's `cypress/e2e/`. The default schema, its
generated output and the other fixtures are never edited. The copy has its own
docker compose project and three ports derived from the checkout's path (a port
already in use fails the run) and its own throwaway `AUTH_SECRET`; cleanup is
`docker compose -p <that project> down -v`. The specs cover what a type check
cannot: an embedded child DataGrid created, edited and deleted from the
parent's new and edit screens (UI, Server Action, service, REST route), FK label
display and selection for the plain / composite / dotted / composite+dotted
label forms against the parent's own model and another model, required vs
nullable columns left empty, a child with its own writable pages staying
read-only on the parent screens, a read-only or independent sibling not
removing the form props an editable child grid needs, and the `x-create-inline`
dialog (create the referenced record in place at desktop and phone width,
including a save for another organisation refused). ~8-10 min. CI runs it as
`child-datagrid-e2e-gate-fixture`, skipped for a docs-only diff exactly like
`e2e-tests`; locally it runs only when
its paths changed (see "Steps 14a-14h" above). See
`scripts/check_child_datagrid_e2e_gate_fixture.sh`.

**Step 14b (`test:list-child-e2e-gate`)**: same machinery as step 14a.
`scripts/check_list_child_e2e_gate_fixture.sh` copies the working tree into a
disposable `.generated-list-child-e2e-gate/`, merges the entities of
`code_generator/tests/fixtures/list_child_e2e_gate/` into the copy's schema
(through `scripts/compose_child_datagrid_e2e_fixture.py`, which merges any
fixture directory), builds the copy and runs only that fixture's Cypress specs,
with its own docker compose project, ports and `AUTH_SECRET` (ports differ from
step 14a's). The specs cover what the generator-level matrix
(`code_generator/tests/test_list_child_combination_matrix.py`) cannot: a child
with no pages of its own, an editable child with a nullable link whose label
reads a second FK to the parent's own model (plus a sibling child with its own
FK to that model), a many-to-many child and a self-referencing child, each shown
on the parent's screens; and, from the parent screen, adding an existing child
to the list and removing one from it without deleting the child record. CI runs
it as `list-child-e2e-gate-fixture`, skipped for a docs-only diff exactly like
`e2e-tests`; locally it runs only when
its paths changed (see "Steps 14a-14h" above). See
`scripts/check_list_child_e2e_gate_fixture.sh`.

**Step 14c (`test:comment-rest-e2e-gate`)**: same machinery as steps 14a and 14b.
`scripts/check_comment_rest_e2e_gate_fixture.sh` copies the working tree into a
disposable `.generated-comment-rest-e2e-gate/`, merges the entity of
`code_generator/tests/fixtures/comment_rest_e2e_gate/` (a commentable entity with
a foreign key to organization) into the copy's schema, builds the copy and runs
only that fixture's Cypress specs, with its own docker compose project, ports and
`AUTH_SECRET`. The repository's own schema has no entity with a comment thread,
so this is the only run that exercises `POST /api/<entity>/{id}/comments`,
`PATCH` / `DELETE .../comments/{commentId}` and `GET /api/mention/users` against
a real database: an API key and a mobile access token, the update-permission and
organization checks, the author-only edit and the delete rule, the mention
notifications, and the candidate search's organization scope. The fixture also
holds `cr_asset`, an organization-scoped owner of the `attachable` bridge, so the
same run exercises `PUT /api/<entity>/{id}/attachments` (replace semantics, the
update-permission and organization checks, and the refusal of another record's
attachment id). CI runs it as `comment-rest-e2e-gate-fixture`, skipped for a docs-only diff exactly like
`e2e-tests`; locally it runs only when
its paths changed (see "Steps 14a-14h" above). See
`scripts/check_comment_rest_e2e_gate_fixture.sh`.

**Step 14d (`test:scheduled-task-e2e-gate`)**: same machinery as steps 14a and
14b. `scripts/check_scheduled_task_e2e_gate_fixture.sh` copies the working tree
into a disposable `.generated-scheduled-task-e2e-gate/`, merges
`code_generator/tests/fixtures/scheduled_task_e2e_gate/` into the copy
(`scripts/compose_child_datagrid_e2e_fixture.py` adds its top-level
`x-scheduled-tasks`, three tasks, and copies its handlers over the write-once
stubs), builds the copy and runs only that fixture's Cypress API specs, with its
own docker compose project, ports and `AUTH_SECRET`. The default schema declares
no scheduled task, so its own `test:e2e:build` (step 15) never generates the
admin page or the REST routes `GET /api/scheduled-task-runs` and
`POST /api/scheduled-task-runs/{task}/{rerun|resolve|skip}`; the specs cover
the overview with each task's last-run status, the three actions by a user with
the `ScheduledTaskRunner` role (API key and mobile access token), the refusal of
a user without the role (and that nothing was written), refused input and the
audit rows. CI runs it as `scheduled-task-e2e-gate-fixture`, skipped for a
docs-only diff exactly like `e2e-tests`; locally it runs only when
its paths changed (see "Steps 14a-14h" above). See
`scripts/check_scheduled_task_e2e_gate_fixture.sh`.

**Step 14e (`test:version-of-e2e-gate`)**: same machinery as steps 14a-14d.
`scripts/check_version_of_e2e_gate_fixture.sh` copies the working tree into a
disposable `.generated-version-of-e2e-gate/`, merges
`code_generator/tests/fixtures/version_of_e2e_gate/` into the copy, builds it and
runs that fixture's Cypress API specs plus the generated UI and API specs of `vo_page` (an identity with a virtual primary column and `x-generate.test: true`), with its own docker compose project,
ports and `AUTH_SECRET`. The default schema declares no `x-version-of` entity, so
step 15 never generates `lib/<version>/version_of.ts`; the specs cover the number
assigned at approval, the (identity, number) uniqueness, at most one open draft
per identity, the identity's `current_version_id`, deletion of a terminally
rejected or withdrawn draft with its child rows, the new version screen (opens
prefilled, writes nothing until saved, then saves an unsubmitted draft; carried
child rows and a one-to-one holder), and the identity tombstone (delete refused
after an approved version, new draft refused for an invalidated identity). The
specs are permanent. CI runs
it as `version-of-e2e-gate-fixture`, skipped for a docs-only diff exactly like
`e2e-tests`; locally it runs only when
its paths changed (see "Steps 14a-14h" above).

**Step 14f (`test:security-matrix-e2e-gate`)**: same machinery as steps 14a-14e.
`scripts/check_security_matrix_e2e_gate_fixture.sh` copies the working tree into a
disposable `.generated-security-matrix-e2e-gate/`, merges
`code_generator/tests/fixtures/security_matrix_e2e_gate/` into the copy and builds
it with its own docker compose project, ports and `AUTH_SECRET`. The default schema
has no entity that mixes organization scope, a foreign key to another
organization-scoped entity, an assignee and the opt-in features, so the generated
security tests never ran against such an entity in the mandatory gate. It is also
the default home of an opt-in schema key no other gate-run schema declares
(`docs/knowledge/optin-feature-gate-coverage.md`). The gate
checks that the security manifest still lists the operations that prove each
feature is generated and that the generated output still carries each opt-in
feature's mark, runs `check:security-matrix` on the merged schema (the
default allowlist plus the fixture's own `allowlist.yaml`), then runs the generated
API specs `cypress/e2e/api/sx_*.cy.ts`. A cell the fixture surfaces without a test
goes in the fixture's `allowlist.yaml` with a reason, or gets a test. See
`docs/knowledge/security-test-matrix.md`. CI runs it as
`security-matrix-e2e-gate-fixture`, skipped for a docs-only diff exactly like
`e2e-tests`; locally it runs only when
its paths changed (see "Steps 14a-14h" above).

**Step 14h (`test:dashboard-e2e-gate`)**: same machinery as steps 14a-14f.
`scripts/check_dashboard_e2e_gate_fixture.sh` copies the working tree into a
disposable `.generated-dashboard-e2e-gate/`, merges
`code_generator/tests/fixtures/dashboard_e2e_gate/` into the copy, builds it and
runs that fixture's Cypress specs, with its own docker compose project, ports and
`AUTH_SECRET`. The default schema opts no entity into the dashboard
(`x-display.dashboard`), so step 15 never generates `app/api/dashboard/aggregate`
or a catalog entry to filter. The fixture's `dg_ticket` has one column of every kind
a widget filter handles and a foreign key whose `labelField` runs through a relation
(`milestone_id` -> `project.name`). The specs cover the stored filter conditions
(Issue #907) through `POST /api/dashboard/aggregate` and the dashboard save routes
(each kind, several conditions, the refusal of a value, operator, field or shape that
does not fit, the read permission and organization scope a filter never reaches past),
the widget editor's filter panel in the browser, and the labels of that foreign key as
group-by and series (Issue #1450). See `docs/knowledge/dashboard-guide.md`. CI runs it
as `dashboard-e2e-gate-fixture`, skipped for a docs-only diff exactly like `e2e-tests`;
locally it runs only when
its paths changed (see "Steps 14a-14h" above).

Step 21 only proves both README files were touched, not that their content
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
