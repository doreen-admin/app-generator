---
description: Generate or update a Prisma schema and JSON schema — build gate + e2e API gate + eslint.
argument-hint: <model or schema change description>
---

This is a **generate-schema** task. Read CLAUDE.md before starting.

## Key rules (read first)

- The resulting schema does not have to match any ER diagram or
  external design document verbatim. Shaping the schema around
  what the generator actually supports (relationship types,
  `x-*` extension keys, generated code paths) is a legitimate
  design choice, not a deviation that needs excusing.
- Before treating a generator limitation as a reason to reshape
  the schema, check whether an existing `x-*` key (see
  `docs/knowledge/schema-yaml-configuration.md`) already covers
  the case. Built-in keys are the default, proactive choice even
  when the task description doesn't name them — this applies
  with extra force in fast-track mode, where no confirmation
  step catches a missed key.

- Write each entity's columns and relations together in one
  `properties:` map: scalar/enum columns (an entry per column to
  expose, `{}` when there is no override), then relation objects and
  arrays. There is no entity-level `fields:` key; a proxy view over a
  Prisma model is written `x-view-of: <model>`, never `allOf`.
  `code_generator/migrate_fields_into_properties.py` rewrites an old
  schema.

Traps that actually cost time in a real fast-track run (measured from
a full ER-diagram-only session, not guessed):

- FK to an embedded entity (one with `x-generate` disabled) breaks the
  build if required — promote the target to a standalone entity first.
- Reset the test DB (`docker compose down -v` before the next
  `test:e2e:build`) after every schema change — a stale DB produces
  confusing, unrelated-looking failures.
- Run long commands (`test:e2e:build` etc.) in the background with a
  wait-loop — foreground execution hits typical CLI time limits.

Minimum docs to read before starting:
- `docs/knowledge/prisma-schema-conventions.md`
- `docs/knowledge/schema-yaml-configuration.md`
- `docs/knowledge/code-generation-custom-extensions.md`
- `docs/knowledge/troubleshooting.md`

Task: $ARGUMENTS

## Task-specific rules

- Create Prisma schema first, then create JSON schema.
- If the user requests a model similar to a built-in model (comment, attachment, etc.),
  first confirm whether the built-in model can be used instead.

## Examples of `x-*` key usage (from proj_c)

Short, annotated excerpts from a real 51-entity consumer schema
(`app-template`), not full copies. Use these as a shape to imitate,
not a schema to paste in.

Hide an internal/bridge entity from the generated UI and API entirely:

```yaml
approvable:
  x-generate:
    list: false
    view: false
    new: false
    edit: false
    delete: false
    invalidate: false
    api: false
    test: false
```
<!-- why: this entity exists only to be referenced by other entities'
     approval wiring — it has no screens or CRUD of its own. -->

Resolve an FK autocomplete/column label from a related field (or a
composite of fields) instead of the target's raw id:

```yaml
properties:
  approval_flow_id:
    x-relationship:
      labelField: [entity_name, approver_role.name]
```
<!-- why: a bare id is meaningless to a user; labelField lets the
     dropdown/column show a human-readable, possibly composite name. -->

Mark which field(s) uniquely identify a row for CSV import matching:

```yaml
role:
  x-import-key: [name]
```
<!-- why: without x-import-key an entity is export-only — import is
     blocked (see the key's own description block for the phase split). -->

Lock system-managed fields so generated forms can't edit them:

```yaml
inventory:
  x-readonly-fields:
    - quantity
    - reserved_quantity
```
<!-- why: these fields are maintained by transaction/reservation logic,
     not by direct user edits — the form should show, not accept, them. -->

Or lock a single field directly on the property, without an entity-level list:

```yaml
inventory:
  properties:
    reserved_quantity:
      x-readonly: true
```
<!-- why: same rendering effect as x-readonly-fields for one field, but
     scoped differently — see "x-readonly vs x-readonly-fields" below for
     which to reach for. -->

Hide the other parents' FK columns in a child grid when each row belongs to exactly one of several parents:

```yaml
step_placement:
  x-exclusive-parents: [test_case, step]
```
<!-- why: step_placement has a nullable test_case_id and a nullable step_id, one filled
     per row; the grid on the test_case screen drops the step_id column and the grid on
     the step screen drops test_case_id. Both parents must embed the child as a
     one-to-many DataGrid; see docs/knowledge/schema-yaml-configuration.md §7.7. -->

### `x-readonly` vs `x-readonly-fields`: which one to use

Both make a field non-editable in the generated form (shown, not accepted,
on edit). They differ in **scope**, not effect:

| | `x-readonly` | `x-readonly-fields` |
|---|---|---|
| Where declared | on the column's entry in `properties:` | entity-level list, alongside `x-generate` |
| Scope | the Prisma model — every view built on it | the one view entity it's declared on |
| Use when | the field must never be editable through *any* view of this model (e.g. a computed/system column) | only *this* view should lock the field down; other views of the same model may still let it be edited |

Properties always live on the Prisma model, not the view, which is why
`x-readonly` is model-wide and `x-readonly-fields` is view-scoped — see
`docs/knowledge/readonly-field-form-rendering.md` for the mechanism.

### `x-filter-values`: view-scoped row restriction
Restrict a view to only the rows matching a fixed set of field values:

```yaml
active_setting:
  x-view-of: user
  x-generate: { ... }
  x-filter-values:
    status: [active, pending]
    is_archived: [false]
```
<!-- why: shows only rows where status is one of [active, pending] AND
     is_archived is false — a proxy view that should only ever handle a
     subset of the underlying model's rows (e.g. an "active orders" view of
     a shared `order` model). -->

Map of `field: [allowed values, ...]`. Multiple fields combine with **AND**;
multiple values for one field combine with **IN**. There is no NOT/OR form
— add one only once a real use case needs it, not speculatively.

Like `x-readonly-fields`, this is entity-level metadata that stays on the
view entity that declares it — it never leaks onto other views sharing the
same underlying model.

Enforcement is server-side, unconditional, and covers every read and write
path (list, detail, export, search, and PUT/DELETE including the Server
Action delete path) — a filtered-out row 404s exactly like an
`x-self-only` violation, judged against the row's state **before** the
write. No permission setting can widen past it — it composes with every
other row-scope condition via AND, never OR. See
`docs/knowledge/filter-values-row-scope.md` for the full list of
enforcement points and the pre-image semantics.

## Common rules

1. `npm run lint` must pass.
2. If a gate step fails: investigate root cause → fix → re-run until it passes.
3. Always maintain compatibility between Prisma schema and JSON schema.
4. Follow model and field naming conventions (e.g., no models ending with `_detail`).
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
4b. `npm run check:security-matrix` — every cell of the security matrix has a test marker or a reasoned allowlist entry (`docs/knowledge/security-test-matrix.md`); needs the `.security-manifest.json` that step `test:e2e:build` writes
4c. `npm run check:handwritten-routes` — every hand-written API route that writes has a permission check and rate limiting
5. `npm run check:generated` — generated code matches templates/schema
6. `npm run test:e2e:cy:api` — API Cypress specs only
6a. `npm run test:e2e:cy:spec -- <spec> [<spec> ...]` — **conditional**: only the Cypress specs the task names (see step 6a below)
7. `npm audit --omit=dev --audit-level=high`
8. `npm run check:readme-sync` — fails closed if this branch's diff touches
   README.md without also touching README_ja.md (or vice versa)

### Run order

Run the steps in this order, not in the order of their numbers (Issue #1451). Cheap checks come first, so their
failures show within minutes. `scripts/gate_plan.py` reads the `- Phase` lines; every step above appears in
exactly one of them.

- Phase 0 (cheap; run every one even after a failure): 1, 4c, 3, 7, 8
- Phase 1: 2, 4, 5, 4b
- Phase 2: 6, 6a

- **Run every step through the ledger**: `python3 scripts/gate_plan.py run generate-schema <step>` runs the step's command
  and records the work tree it passed on. Before lint it runs `npm run cleanup` when generated output is present.
  For the named-specs step, pass the specs: `python3 scripts/gate_plan.py run generate-schema <step> <spec> ...`.
- **Re-verification after a fix**: `python3 scripts/gate_plan.py plan generate-schema` lists the steps that must run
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
  `python3 scripts/gate_plan.py plan generate-schema` lists, in run order: `run` refuses (exit 75) a step while an earlier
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

Steps 2 and 3 run unconditionally, with no "unchanged" exemption: CI's
`unit-tests` and `pytest` jobs run on every push/PR to `main`/`master` with
no path filter, so a local gate that conditionally skips either can go green
while CI goes red on the same commit (see
`docs/knowledge/gate-exemption-must-be-machine-checkable.md` — cmd_498).

**Step 6a (named specs, conditional)** re-runs the Cypress specs the task
names — typically UI specs that failed in CI, which this gate's API-only step
6 never runs. The step applies when the task text names spec files, or
quotes or links a CI run whose Cypress log names failing specs (the
`cypress/e2e/...cy.ts` rows of the "Run Finished" table): run all of them in
one call. If the task says an E2E or UI test failed in CI but no spec can be
identified from what you have, ask the user for the spec or the CI log — do
not drop the step. Otherwise it does not apply; say so in the report. Run it
as often as needed while fixing; the gate run is the one after the final
`test:e2e:build`. A skipped or pending test in a named spec is a failure. See
`docs/knowledge/testing-cypress.md` "Re-running named specs".

Step 8 only proves both README files were touched, not that their content
actually agrees — a new `x-*` schema key generally needs a README.md
bullet (see `## Features`); if this task's diff includes one, bring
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
