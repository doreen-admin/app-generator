# Testing with Cypress

## Overview

This project generates Cypress E2E tests automatically from YAML schema definitions.
The generator produces three kinds of files per entity:

| File | Purpose |
|---|---|
| `cypress/support/{entity}/helper.ts` | Prisma populate functions for seeding test data |
| `cypress/e2e/{entity}.cy.ts` | UI test spec (see categories below) |
| `cypress/e2e/api/{entity}.cy.ts` | API test spec via `cy.request()` (when `api: true`) |
| `cypress/support/generated-tasks.ts` | Task registry imported by `cypress.config.ts` |

---

## Task Registration

### Problem
Old approach: manually adding populate tasks to `cypress.config.ts`.
This breaks when the generator overwrites the helper file (function names change).

### Solution
`cypress/support/generated-tasks.ts` exports `getGeneratedTasks()` which returns all
populate tasks as an object. `cypress.config.ts` imports and spreads it:

```ts
import { getGeneratedTasks } from "./cypress/support/generated-tasks";

on('task', {
  async 'db:reset'() { ... },
  async 'db:seed'() { ... },
  ...getGeneratedTasks(),  // all generated populate tasks
});
```

The generator maintains this file automatically. Only `db:reset` and `db:seed` stay manual.

---

## Test categories

### UI tests

Each generated spec covers these categories:

| # | Category | Key assertion |
|---|---|---|
| 1.1 | Empty list | `assertDataGridEmpty()` |
| 1.2 | One item | `cy.contains('Name 1').should('be.visible')` → `getDataGridRowCount().should('eq', 1)` |
| 1.3 | Multiple items | same pattern |
| 2.1 | Create (required only) | URL includes `/{entity}` after save |
| 2.2 | Create (full data) | View page fields match |
| 3.1 | Edit (add optional) | View page reflects added data |
| 3.2 | Edit (remove optional) | Uses `db:populate{Entity}Full` task |
| 3.3 | Edit (mixed) | Changes name, checks result |
| 4.1 | Delete single from list | `getDataGridRowCount().should('eq', 1)` |
| 4.2 | Delete multiple from list | same pattern |
| 4.3 | Delete from edit page | URL returns to list, item gone |
| 5.1 | Fail create (required parent missing) | URL stays on `/new` |
| 5.2 | Fail create (required child missing) | URL stays on `/new` |
| 6.1 | Fail edit (required parent cleared) | URL stays on `/edit` |
| 6.2 | Fail edit (required child cleared) | URL stays on `/edit` |

Run with: `npm run test:e2e:cy:ui` (full suite takes roughly 6 minutes).

Each spec logs in fresh in `beforeEach` (see `beforeEach` Pattern below), so changes
to rate-limiting (thresholds, adapter swaps) can hit auth rate limits across the
suite. Check `RATE_LIMIT_AUTH_CREDENTIALS_LIMIT` (`lib/rate-limit/index.ts`), which
lets `.env.test` raise the login rate limit for test runs, before assuming a UI
test failure is a real bug.

### API tests

Generated when `api: true && test: true` in x-generate config. Located in `cypress/e2e/api/`.
Uses `cy.request()` — no browser UI involved, reliable in headless mode.

Run with: `npm run test:e2e:cy:api`

| # | Category | Method | Expected status |
|---|---|---|---|
| 1.1 | Empty list | GET | 200, `[]` |
| 1.2 | List with items | GET | 200, length 1 |
| 2.1 | Detail by id | GET /:id | 200, correct id |
| 2.2 | 404 for missing | GET /:id | 404 |
| 3.1 | Create + verify GET | POST | 201, then GET 200 |
| 4.1 | Update + verify GET | PUT /:id | 200, then GET 200 |
| 4.2 | Delete + verify 404 | DELETE /:id | 204, then GET 404 |
| 5.1 | Fail: missing name | POST | ≥400 |
| 6.1 | 401 no API key | GET | 401 |
| 6.2 | 401 invalid key | GET | 401 |
| 7.1 | 403 GET (deny role) | GET | 403 |
| 7.2 | 403 POST (deny role) | POST | 403 |

#### Entities without a list or detail route (`list: false` / `view: false`)

Next.js answers 405 for a method a route file does not export, so a generated API spec
never calls a route its entity does not generate. This covers the write-only shape
(`list: false, view: false, api: true`, e.g. a POST/DELETE-only inbox):

- `list: false`: 1.x and 7.1 (`operation=list`, a cell the security matrix only lists
  with `can_list`) are not emitted; 6.1 / 6.2 probe authentication on
  `GET /api/<entity>/options`, the one GET every API entity has.
- `view: false`: 2.x and 7.7 are not emitted; 3.1 and 4.1 check the write response only;
  every other test that re-reads a row (4.2, 4.3, 4.4, 10.1, and the denied writes
  7.3 / 7.4 / 7.9 / 7.10 that must prove the database is unchanged) reads it through the
  `security:snapshot` task (`cypress.config.ts`) on the entity's Prisma model, not through
  `GET /api/<entity>/:id`. 4.5 only calls the GET routes that exist.

Entities with `view: true` render exactly as before (the same tests, the same GET
re-reads). `code_generator/tests/test_api_spec_write_only_entity.py` fails if a write-only
entity's spec calls any GET other than `/options`.

#### Permission testing approach
The `db:createLimitedApiUser(modelName)` task creates a user with a DenyRole that has
all permissions set to `false`. This triggers `authz.ts`'s explicit-match path (no
default grant), returning 403. The main test user has no roles → no matching records
→ default grant → 200.

API tests use `TEST_API_KEY` (defined in `cypress/support/test-credentials.ts`) which
is seeded into the test user by `seedTestDatabase()` in `db-helpers.ts`.

#### API test / UI test boundary — `cy.login()` policy

An API test's job is to prove *the API* is correct. `cy.login()` drives the real
`/login` page (`cypress/support/commands.ts`) — it is a screen operation. A `cy.login()`
call inside `cypress/e2e/api/**` couples an API test's pass/fail to whether the login
*page* renders and submits correctly, which defeats the point of having a separate,
browser-free API suite: a login-page regression now fails API specs too, and the two
failure causes can no longer be told apart from the gate output alone.

**Rule**: `cypress/e2e/api/**` specs authenticate with `X-API-Key` (`TEST_API_KEY`, or
a key from `db:createLimitedApiUser` / `db:createApiUserWithPermission` for
permission-denied scenarios), never `cy.login()` — with exactly one exception.

**The one exception — dual-auth session canary.** Routes that accept *either*
`X-API-Key` or a NextAuth session cookie (export, import, approve, reject — see
`lib/api-auth.ts`'s `resolveActorId()` / `requireDualAuth()`, introduced in an earlier task)
need *some* test proving the session-cookie half still works, or a regression there
would go undetected while every API test stays green on the key-only half. That single
canary test (`test_api_spec.cy.ts.jinja2`'s `N14 also authenticates via a NextAuth
session cookie (dual-auth)`) is deliberately kept, marked with an in-file
`// dual-auth-session-canary: ...` comment. It is not duplicated per-route: the
session-vs-key resolution is shared code, exercised once is enough — the routes'
individual business logic is what the X-API-Key tests above it already cover.

Before this policy was established, this boundary didn't hold: the generated API spec
template had 15 `cy.login()` call sites (11 in an approve/reject block that simply
predated the earlier dual-auth change and had never been updated, 2 in an export/import
permission-denied pair
whose own comment — now stale — claimed the route "never reads X-API-Key", and 2 more
in an export/import happy-path block and a search-coverage block that had no
route-specific reason to use a browser session at all). Fixing the first two exposed a
real, previously-latent bug: `get<Entity>ChunkForExport()` in `getters.ts.jinja2` called
`getModelPermissions('<entity>')` with no `userId` argument, silently falling back to
`getSessionUserId()` — invisible under `cy.login()` (a session cookie was always
present) but returning `EMPTY_FLAGS`, and therefore zero exported rows, for a caller
with genuine read permission who authenticated via `X-API-Key` only. Also fixed (the
`{% if should_filter_by_org %}` branch already passed `userId` through correctly — this
was a single missing branch, not a systemic pattern; the search/list/paged-data
functions that call `getModelPermissions()` with no `userId` are page/Server-Action-only
entry points with no `userId` parameter of their own, and correctly resolve the actor
from the session there).

**Machine enforcement**: `code_generator/check_generated.py`'s `test:unexplained-login`
rule (part of `npm run check:generated`, gate step 6) scans every generated
`cypress/e2e/api/<entity>.cy.ts` for `cy.login(` with no `dual-auth-session-canary`
marker in the 5 lines above it. This is **not** allowlist-exemptable (unlike the
`raw:*` / `write:direct` rules above it) — this rule's own ruling was that the
exemption mechanism itself must be machine-checkable *in the file*, not filed away in
a separate YAML a reviewer has to go find (an earlier finding: an exemption nothing
checks is a hole, not an exemption).

**Scope note**: this rule only walks *generated* specs (mirrors the existing
`raw:*`/`write:direct` rule enumeration — schema entities with `api: true`). It does
not yet cover proj_b's hand-written `cypress/e2e/api/*.cy.ts` files
(`import_batch2.cy.ts`, `round_trip.cy.ts`, `user_import.cy.ts`,
`multi_stage_approval_order_reached.cy.ts` — still `cy.login()`-based as of
this writing, since export/import/approve/reject now accept `X-API-Key` too) or
proj_c's `prj/`-owned hand-written API specs. Both are tracked as a follow-up (per
this rule's own classification report); extending this same rule (or a parallel scan) to hand-written
files once that work lands is the natural next step — don't reinvent the mechanism.

---

## Mandatory gate (`test:e2e:cy:api`) composition

`test:e2e:cy:api` is the mandatory gate referenced by `CLAUDE.md`. Its `--spec`
argument is a single dynamic glob:

- `cypress/e2e/api/**` — automatically includes every generated API spec.

The gate does **not** include any UI specs. For example, `purchase_order.cy.ts`
and `receiving_receipt.cy.ts` are full UI specs (they still exist under
`cypress/e2e/` and run as part of `npm run test:e2e:cy:ui`), but they are excluded
from the mandatory gate's `--spec` value — a prior draft of this doc described them
as an explicit curated addition to `test:e2e:cy:api`, which never matched
`package.json` and has been corrected here.

If a future UI regression needs to become a hard gate, add its spec path to the
`--spec` value in `package.json` directly — no separate config file governs this.

## Re-running named specs (`test:e2e:cy:spec`)

The UI suite is not part of the local gate of `/update-code`, `/add-component` or `/generate-schema`
(only `/update-generator` runs `test:e2e:cy:ui`), and CI runs every spec. So a UI spec can pass locally and
fail in CI, in app-generator or — more often — in a consumer. To re-run exactly the specs that failed:

```bash
npm run test:e2e:cy:spec -- cypress/e2e/import_modal.cy.ts cypress/e2e/mobile/layout.cy.ts
# from a consumer repo (paths are relative to app-generator/, as in the consumer's CI log):
npm --prefix app-generator run test:e2e:cy:spec -- cypress/e2e/<spec>.cy.ts
```

- It runs against the production build of `test:e2e:build`, on `PORT` from `.env.test`, like
  `test:e2e:cy:api` (`scripts/run-e2e-spec.js` → `scripts/run-e2e.js`). Run `test:e2e:build` first; a
  generated spec does not exist before generate-code.
- Arguments are spec files or directories under `cypress/e2e/`, space- or comma-separated. No argument, a
  glob pattern, a path outside `cypress/e2e/` or a missing path exits 1 instead of running nothing or
  everything.
- Like `test:e2e:cy:ui`, its `pre` hook writes the mock-OAuth sentinel; the auth specs also need
  `MOCK_GOOGLE_OAUTH_TEST=true` in `.env.test.local` and empty `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`
  (see `.claude/commands/update-generator.md` step 18).
- Gate use: those command files (and `docs/consumer-commands/{update-code,update-component,generate-schema}.md`)
  have a conditional "named specs" step that applies when the task names failing specs or quotes or
  links a CI run whose log names them. To get a UI spec re-run, name the spec or paste the CI log in the
  task. When the task says CI failed but no spec can be identified, the agent asks instead of skipping the
  step. The step is conditional on purpose: running the whole UI suite on every task was rejected as too
  slow for how rarely it catches something the API gate misses.

---

## Cypress commands and helpers

### `getDataGridRowCount()`

```ts
// cypress/support/datagrid-helpers.ts
export function getDataGridRowCount() {
  return cy.get('div[role="row"][data-rowindex]').its('length');
}
```

Cypress retries the entire chain automatically. Pairing with `.should('eq', N)` is
correct — Cypress will retry until the count matches or the assertion times out.

### `pickRelation`, `checkRelationField`, `pickedRelationLabel`

The generated UI spec fills every foreign-key picker of a form with `cy.pickRelation(label, searchText,
optionText?)` and checks it on the view page with `cy.checkRelationField(label, expected)` (Issue #1494):

- `pickRelation` types `searchText` and clicks `optionText` (default `searchText`, exact match after
  collapsing whitespace) when the picker offers it, like `cy.selectAutocomplete`. When the list has settled
  without it (at least 1.5 s after typing, no `CircularProgress` in the field, the same options on two polls
  250 ms apart; at most the command timeout), it clears the text and clicks the first option shown for an
  empty query, and logs that it did. No option at all fails with a message naming the field, the
  target's `autocomplete_filter.ts`, the context fields and the populate helper.
- The chosen label is kept per test (cleared in a global `beforeEach` in `cypress/support/commands.ts`).
  `checkRelationField` expects it, or `expected` when the test did not pick the field (a value the populate
  helper wrote). `pickedRelationLabel(label, fallback)` yields the same value for a hand-written assertion.
- `cy.selectAutocomplete` is unchanged and still used for enums and for the fields whose label is asserted
  elsewhere at a fixed value (see [x-autocomplete-context.md](x-autocomplete-context.md#the-generated-ui-spec)).

### `fillDateTime`, `fillDate`, `fillTime`

**Corrected 2026-09-12 (`components/_standard/DateTimeWrapper.tsx` and `cypress/support/commands.ts`,
commit `b6614149`, "follow up MUI v9 major bump")**: this section previously described a
`enableAccessibleFieldDOMStructure={false}` single-`<input>`
approach. That prop was **fully removed in `@mui/x-date-pickers` v9** — this repo's `DateTimeWrapper.tsx`
no longer sets it, so the field always renders MUI X's accessible DOM structure: per-section
`contentEditable` `[role="spinbutton"]` spans (month/day/year/hours/minutes/meridiem, as applicable)
inside an outer `[role="group"]` wrapper. The single-masked-input approach and the whole
"DOM detachment on focus" workaround below it no longer apply to the current implementation — both are
kept here struck through for historical context; see the "Current implementation" subsection for what
`cypress/support/commands.ts` actually does now.

The calendar picker UI is **not used** — it is unreliable in headless Chromium.

~~| Command | Type into input |~~
~~|---|---|~~
~~| `fillDateTime` | `month + day + year + hour + minute + ampmChar` (e.g. `011520250900a`) |~~
~~| `fillDate` | `month + day + year` (e.g. `01152025`) |~~
~~| `fillTime` | `hour + minute + ampmChar` (e.g. `0900a`) |~~

~~`ampmChar`: `'a'` for AM, `'p'` for PM.~~

#### DOM detachment on focus — broken chain pattern (historical, pre-v9 single-input structure)

**Problem**: MUI X re-renders the input's internal structure when it receives
focus (section highlight state, aria attributes). The DOM node Cypress obtained
via `.find('input')` is replaced, so a chained `.type()` gets a stale (detached)
element and throws:

> CypressError: `cy.type()` failed because the page updated as a result of this
> command, but you tried to continue the command chain. The subject is no longer
> attached to the DOM.

**Fix (superseded, see "Current implementation" below)**: break the chain between `.click()` and
`.type()` so Cypress re-queries the input after the re-render:

```ts
// BAD — stale reference after MUI re-render on focus:
cy.contains('label', label).parent().find('input').click().type('...');

// GOOD — re-queries the live element after click:
cy.contains('label', label).parent().find('input').click();
cy.contains('label', label).parent().find('input').type('...');
```

The same re-query-after-click principle survives into the current per-section implementation below —
each section is clicked and typed as two separate, re-queried steps, not a single chained call — even
though the target selector itself has changed.

#### Current implementation — per-section `[role="spinbutton"]` typing

Since the v9 migration, `cypress/support/commands.ts` types into each section span individually, in
DOM order, re-querying by index on every step (MUI X re-renders each section span as its value
changes, so a cached jQuery reference can point at a detached node) and using Cypress's default
per-keystroke delay (not `{ delay: 0 }`, since each keystroke's `input` handler synchronously
overwrites the section's `innerHTML`):

```ts
getFormLabel(label).parent().find('[role="group"] [role="spinbutton"]').eq(i).click();
getFormLabel(label).parent().find('[role="group"] [role="spinbutton"]').eq(i).type(value);
```

`fillDateTime`/`fillDate`/`fillTime` parse their `MM/DD/YYYY HH:MM AM/PM` / `MM/DD/YYYY` / `HH:MM AM/PM`
string argument (unchanged from before) into per-section value tokens and drive this per-section helper,
then assert every section actually holds a value afterward (via each section's `aria-valuenow`, which
MUI leaves unset while a section is still empty) — catching a silently-failed fill immediately instead
of surfacing later as a stuck `/new` URL or a null value saved to the DB.

#### Debugging tip: `assert(false)` masks the real error

`assert(false)` throws synchronously and aborts the Cypress command queue,
so any queued `cy.type()` / `cy.click()` failure never runs. You only see
the AssertionError, not the underlying CypressError. To bisect a failing step,
remove cy commands from the **end** of the test one at a time.

### `clearDateTime`

After adding `clearable: true` to `DateTimeWrapper`, the clear button appears.
The button uses a `title` attribute (not `aria-label`):

```ts
Cypress.Commands.add('clearDateTime', (label: string) => {
  cy.contains('label', label).parent().find('button[title="Clear"]').click();
});
```

> **Note:** The selector is `button[title="Clear"]`, **not**
> `button[aria-label="Clear value"]`. The `aria-label` attribute does not appear
> on this button (verified 2026-09-12 against the current `cypress/support/commands.ts`
> implementation and `package.json`'s `@mui/x-date-pickers: ^9.12.0` — MUI X v9, corrected from
> this note's original "v8" citation; the selector itself is unchanged by the v8→v9 migration).

### Sticky Header and `scrollBehavior`

**Problem**: Cypress's default `scrollBehavior` is `'top'`, which scrolls the target element to
the top of the viewport before clicking. The app has a sticky header (~48px, `z-50`).
In headless mode, elements scrolled to the very top are covered by the header, so
clicks land on the header instead of the button — **silently** (no Cypress error).

**Solution**: Set `scrollBehavior: 'center'` in `cypress.config.ts`:

```ts
export default defineConfig({
  e2e: {
    scrollBehavior: 'center',
    // ...
  },
});
```

This scrolls targets to the center of the viewport, safely below the sticky header.
This option applies globally to all specs.

### Suppressing Known Next.js Uncaught Exceptions

`cypress/support/e2e.ts` suppresses two categories of exceptions that are not real
test failures:

```ts
Cypress.on('uncaught:exception', (err) => {
  // Next.js server actions use redirect() which throws — expected behavior
  if (err.message.includes('NEXT_REDIRECT')) return false;

  // Next.js app router's InnerLayoutRouter wraps pages in <Suspense> on the client,
  // but the initial SSR HTML has <main> at that slot. React self-heals automatically.
  if (err.message.includes('Hydration failed') ||
      err.message.includes('There was an error while hydrating')) return false;

  return true;
});
```

The hydration mismatch is structural: server renders `<main>` as a sibling of
`<SessionSidebar>`, but the client-side Next.js router internally wraps page content
in `<Suspense>` (InnerLayoutRouter). React detects the diff, logs the error, and
re-renders client-side — the page works correctly after recovery.

### FK Dependency Chain in Populate Helpers

When an entity has FK relationships (e.g., booking → resource → organization), the
generator:
1. Resolves transitive dependencies via DFS
2. Creates dependencies in topological order
3. Generates a `populate{Entity}Dependencies()` function that returns all created deps
4. The test task `db:populate{Entity}Dependencies` returns the dep objects, allowing
   tests to reference `deps.resource.name` for Autocomplete selectors

### Dep records are find-or-create, not create

`populate{Entity}Dependencies()` runs more than once per test — the parent
populator calls it, and so does every child populator — so each dep row it
creates has to be looked up first. Otherwise the second call re-issues the same
`create()` and Prisma raises **P2002 (unique constraint failed)**.

The generator picks the lookup key per dep entity
(`generators_test._dep_lookup_columns`), in this order:

| # | Key | Example | Emitted `where` |
|---|-----|---------|-----------------|
| 1 | `name`, when the entity has a required one | `supplier` | `{ name: 'Test Supplier' }` |
| 2 | a field-level `@unique` column the create() writes | `purchase_order.po_number` | `{ po_number: 'Test Po Number' }` |
| 3 | a `@@unique([...])` group whose columns the create() can all supply (FK columns resolve to the dep record that feeds them) | `bin @@unique([location_id, code])` | `{ location_id: location.id, code: 'Test Code' }` |
| — | none of the above → plain `create()` | `commentable`, `approvable` | — |

Consequences when writing a schema:

- **An entity does not need a `name` column to be safely populated.** Dropping
  `name` from an entity that has another unique key (e.g. `purchase_order`
  keyed on `po_number`) is fine; the helper keys on that column instead.
- A unique column that `create()` never writes — nullable, or supplied by a
  Prisma `@default(...)`, so it is absent from the entity's `required` set —
  cannot be matched by the lookup. Rule 3 skips any constraint that mentions
  one rather than emitting a half-applied `where`, and such an entity falls
  back to plain `create()`. If it also has a unique column with a DB default,
  repeated helper calls can still collide; give it a required unique column.
- Unique-column values are derived from the *field* name (`'Test Po Number'`),
  not from the dep's role title the way `name` is (`'Test Assignee'` vs
  `'Test Creator'`). Two deps of the same `name`-less target would therefore
  resolve to the *same* row; see "Several FKs to one target" below for how the
  generator separates them.

The Prisma facts behind rules 2 and 3 come from
`schema_deriver.collect_unique_columns()`, which `generate.py` reads off
`prisma/schema.prisma` and hands to `generators_test.set_prisma_uniques()`.
Uniqueness deliberately does not enter the derived JSON schema — it constrains
writes, not the JSON shape, and the Stage 2/4 golden references assert that
shape byte-for-byte.

### Several FKs to one target (main and source)

An entity can have more than one FK to the same target, for example `placement_id` and
`source_placement_id`. Each FK gets its own dep (`deps.placement`, `deps.sourcePlacement`), and the
generator keeps them as different rows:

- **Dependency rows.** When the find-or-create key is a scalar other than `name` (a `step_no` in
  `@@unique([parent_id, step_no])`), the deps would render the same literal. The first FK keeps the
  highest value and each later FK gets one less (an integer key), or a numbered suffix (a plain string
  key). A source FK is therefore strictly below the main one. Keys that already differ per dep
  (`name`) and FK-column keys are not changed (`_vary_sibling_key` in `generators_test.py`).
- **Expected labels.** The spec's `checkField` and edit-step labels for such a FK use the varied value
  (`_split_key_overrides`), so they name the row the helper created.
- **Source rows made per record.** `populate{Entity}Data` / `FullData` give each iteration its own
  parent when the primary FK's label is reached through it (for example `test_case_version.title`). An
  optional FK that shares its target with another FK, and whose row hangs under that same parent, is
  created under the iteration's parent too (`fresh_source_deps`), not under the shared dependency
  row's parent. `populate{Entity}Data` returns the created rows on the record as `sourceDeps`
  (`records[0].sourceDeps.sourcePlacement.name`), the 3.1 edit example selects them, and
  `populate{Entity}FullData` points the FK at them.

Entities without two FKs to one target generate the same files as before.

### `beforeEach` Pattern

Every generated spec resets state completely to avoid test pollution:

```ts
beforeEach(() => {
  cy.task('db:reset');
  cy.task('db:seed');
  Cypress.session.clearAllSavedSessions();
  cy.clearCookies();
  cy.clearLocalStorage();
  cy.visit('/en/');
  cy.window().then((win) => { win.sessionStorage.clear(); });
  cy.login(TEST_CREDENTIALS.email, TEST_CREDENTIALS.password);
});
```

The `cy.login` call uses `cy.session` with `cacheAcrossSpecs: true` so the
login session is shared across spec files (but cleared explicitly in `beforeEach`
via `Cypress.session.clearAllSavedSessions()`).

### Look buttons up inside the page, and assert in a retried command

Two flake patterns recur in gate specs for Suspense pages (every generated `new` and `edit` page):

- **A document-wide `cy.get('button[type="submit"]')` can match two elements.** While React streams a Suspense page, the revealed form is in `<main>` and a hidden copy of the same form sits in a detached buffer (`div#S:0[hidden]`) for a few tens of milliseconds. `click()` then fails with "Your subject contained 2 elements". Look the button up inside the revealed form, e.g. `cy.get('main form button[type="submit"]')`. Do not use `{ multiple: true }` or an unexplained `.first()`.
- **`cy.get(...).then(($els) => expect(...))` reads once.** If an element of the same selector is already on screen (for example the previous diff pair before a "Compare" click re-renders), the assertion sees stale values. Put the assertion in `.should(($els) => { expect(...) })`, which Cypress retries.

---

## MUI DataGrid patterns

### Hydration timing issue

**Problem**: Tests 1.2 and 1.3 fail intermittently because `getDataGridRowCount()` is called
immediately after `cy.visit()`. MUI DataGrid SSR rendering differs from client
rendering (virtual scrolling recalculates on mount), causing a brief React
hydration re-render that temporarily shows 0 rows.

**Root cause**: `DataGridClient` (`components/_standard/DataGridClient.tsx` — corrected 2026-09-12,
moved under `_standard/` since this note was written) is `'use client'` but still
SSR'd by Next.js App Router. The `Paper sx={{ height: 500 }}` container means MUI DataGrid
cannot compute virtual scroll dimensions server-side, so it re-renders on mount.
React logs "Hydration failed" and does a full client re-render.

**Fix**: Always assert a named item is visible **before** checking row count:

```ts
cy.contains('Parent Only 1').should('be.visible');  // waits for stable render
getDataGridRowCount().should('eq', 1);
```

This ensures the DataGrid has fully rendered before the count assertion.

### Permanent fix options (not yet applied)

- Use `dynamic(() => import('./DataGridClient'), { ssr: false })` in each page
  to skip server-rendering the DataGrid (eliminates hydration entirely).
- Serialize `Date` fields to ISO strings before passing as props to client
  components (reduces hydration surface area).

### Scroll selectors must be scoped to their own grid

**Problem**: a parent form with 2+ DataGrid children on the same page (e.g. proj_c's `parent1`,
which has both `parent1_child1s` and `parent1_child2s`) intermittently failed the generated
"scroll into view" helper with `can only scroll 1 element, you tried to scroll 2 elements` —
because Cypress's `.MuiDataGrid-virtualScroller` / `data-rowindex` selectors, as generated,
matched **every** DataGrid on the page, not just the target child's.

**Fix**: scope every such selector to the specific grid under test (e.g. via the grid's own
container/`data-field` ancestor) rather than querying the document globally. Applies to any
generated DataGrid-child scroll helper — the bug is generic, not specific to `parent1`; it just
needed 2+ DataGrid children on one form to surface.

### DataGrid-child date/date-time/time edit cells need ISO input, not the top-level format

**Current behaviour (issue #764)**: a generated DataGrid-child date/date-time column edits through an
MUI `DatePicker` / `DateTimePicker` (`dateColumnProps` in `components/_standard/DataGridDatePickers.tsx`).
`editDataGridCell()` in `cypress/support/datagrid-helpers.ts` still takes the ISO value
(`YYYY-MM-DD` / `YYYY-MM-DDThh:mm`) and types it into the picker's sections (English order
MM/DD/YYYY hh:mm AM|PM); generated specs are unchanged. The rest of this section describes the native
input path, which `editDataGridCell()` still takes when the cell holds a native input.

**This is a separate input mechanism from the `MUI DateTimePicker patterns` section below** — before
#764 a DataGrid-child date/date-time/time column had no `renderEditCell` override, so editing it went
through the browser's **native `datetime-local` input**, not the `DateTimeWrapper`/MUI
`DateTimePicker` widget the top-level form uses.

**Problem**: `cy.type()` against a native `datetime-local` input validates the **entire** typed
string against a strict `YYYY-MM-DDThh:mm` regex. Two things break it:
1. The human-readable `MM/DD/YYYY` value format that works for the top-level form's
   `DateTimeWrapper` (keyboard-segment input) fails outright against a `datetime-local` input.
2. Even after converting to ISO format, the generated DataGrid-cell-edit helper's
   `{selectall}` + value convention (needed for text/number cells, which do accept keystroke
   sequences) still fails — `{selectall}` is typed as literal characters into a `datetime-local`
   input, and Cypress's strict-regex validation rejects the combined string
   (`You passed: {selectAll}2025-01-16T00:00`).

**Fix**: for a DataGrid-child date/date-time/time cell, (a) format the value as ISO
`YYYY-MM-DDThh:mm` before typing, and (b) use `.clear().type(value)` instead of the
`{selectall}`-prefix pattern (text/number cells keep the `{selectall}` pattern unchanged — this
is a `datetime-local`-input-specific carve-out, not a general replacement).

### Other known-fixed generated e2e/scaffold defects (running log)

Narrower, one-off generated-test defects surfaced by real-schema runs, kept here rather than as
standalone documents since each is a short, self-contained fix with nothing more to design:

- **Approval-flow test helpers never granted synthetic test users membership in a
  membership-scoped FK dependency**, which made the create-form FK autocomplete always return
  zero candidates and left several generated approval tests unable to submit/view the record.
- **A 68-entity real-world schema run surfaced multiple generated UI e2e test gaps in one pass**:
  imprecise row/card lookups, a DataGrid child FK single-select ignoring `labelField`, a
  non-nullable `format: uri` field skipped in populate-helper data, and an unsearchable
  composite-label autocomplete token — 14 previously-failing UI e2e specs passed after the fix,
  with no new failures elsewhere.
- **Generated UI e2e tests asserted a placeholder string instead of the actual value** for any
  entity whose list/card primary field is a plain string or a Prisma nativeEnum column.
- **Generated approval-flow Cypress tests used unscoped, page-wide selectors that could match
  more than one row**: a "re-submit a rejected request" test's `[aria-label="Re-submit"]` lookup
  matched every rejected `approval_request` row once an entity had more than one applicable
  `approval_flow`. Fixing it surfaced a second, previously-invisible bug: `helper_context()`'s
  per-dependency loop reused the loop variable name `title`, permanently overwriting the entity's
  own title for the rest of the function once more than one FK pointed at the same target —
  corrupting the seeded approver-role name text the newly-scoped selector then checked. Both are
  fixed; the sibling `Approve`/`Reject` selectors in the same tests carry the identical
  unscoped-selector hazard and remain an open follow-up.
- **List-value lookups must be scoped to the list, not the page** (PR #1501). Once the root layout
  hands the server-resolved session to `SessionProvider` (`app/[locale]/providers.tsx`), the header
  (the signed-in user's name, e.g. "Test User") and `SessionSidebar` (entity nav labels such as
  "User") are in the server-rendered HTML of every page, before the list in DOM order. A page-wide
  `cy.contains()` yields the first match, so at mobile width it picked those hidden elements and
  `be.visible` / `click()` timed out (`mobile/permission.cy.ts`, `mobile/approval_flow_crud.cy.ts`).
  `test_spec_mobile.cy.ts.jinja2` now looks list values up inside
  `cy.get('[data-testid="mobile-card-list"]')`, and `test_spec.cy.ts.jinja2` inside
  `cy.get('.MuiDataGrid-root')` (`.contains()` on that subject still yields the deepest match, so a
  `.click()` still lands on the cell's link). Write hand-written specs the same way.

---

## MUI DateTimePicker patterns

### Version context

**Corrected 2026-09-12**: verified against `package.json` — this repo is on MUI X v9, not v8:

- `@mui/x-date-pickers: ^9.12.0` (MUI X v9)
- `@mui/x-data-grid: ^9.12.0`

### DateTimePicker Configuration (`DateTimeWrapper.tsx`)

**Corrected 2026-09-12**: `enableAccessibleFieldDOMStructure={false}` was **removed** from
`DateTimeWrapper.tsx` as part of the MUI v9 major-version migration (commit `b6614149`) — the prop
itself was fully removed from `@mui/x-date-pickers` v9, so it can no longer be set either way. The
field now always renders MUI X's accessible DOM structure (per-section `contentEditable` spans inside
a `[role="group"]` container; the native `<input>` is visually hidden and not clickable). The
sub-section below (1) is kept struck through for historical context (why the prop used to be set under
v8); see "`fillDateTime`, `fillDate`, `fillTime`" above for how Cypress interacts with the field now.

Current shape (`components/_standard/DateTimeWrapper.tsx`):

```tsx
<DateTimePicker
  views={['year', 'month', 'day', 'hours', 'minutes']}
  label={label}
  value={date_time ? dayjs(date_time) : null}
  {...(readOnly ? { readOnly: true } : {})}
  slotProps={{ field: { clearable: true }, textField: { margin: 'normal', required, ...(showError ? { error: true } : {}) } }}
  {...other}
/>
```

**Required, empty field (Issue #1487).** A required, editable wrapper renders a transparent stand-in
`<input required data-testid="datetime-required-proxy">` before the picker. Its value is `''` while the date
is empty, so the browser's constraint validation blocks the form's submit (the form has no `noValidate`, by
design: field-level checks the browser can make are left to the browser). The browser anchors its "Please
fill out this field" bubble to the first invalid control in tree order, which is this stand-in, ahead of the
picker's own visually hidden input. So the stand-in covers the picker's input box (`top: 16px; bottom: 8px`,
the `margin="normal"` margins), with `opacity: 0` and `pointer-events: none`: with a zero-height box, as before,
no bubble appeared and Save seemed to do nothing. Its `onInvalid` also sets the picker's `error` state until the
next change. A spec checks it through the stand-in: `validationMessage` not empty, the form's first
`:invalid` control is the stand-in, no save request sent (fixture spec
`code_generator/tests/fixtures/child_datagrid_e2e_gate/cypress/e2e/required_date_validation.cy.ts`, gate 14a).
On an edit page, wait for the field to be hydrated (the stand-in and the Clear button carry a `__reactProps$`
key) before `cy.clearDateTime()`: a click before hydration is lost, the date stays and the stand-in keeps `'set'`.

~~**(1) `enableAccessibleFieldDOMStructure={false}`**~~

~~MUI X v8 changed the default to `true`, which renders each date section as a~~
~~`<span>` element with a zero-size hidden `<input>`. Cypress cannot interact with~~
~~that hidden input via `.clear()` or `.type()`.~~

~~Setting to `false` restores the v6-style single visible `<input>` element that~~
~~Cypress interacts with normally via `.find('input').first()`.~~

**(2) `field: { clearable: true }`**

Adds a clear (×) button inside the field so users can clear optional datetime
values. MUI automatically hides the clear button when `readOnly={true}` is passed
(as it is from `FormView`), so view pages are unaffected.

#### `{...other}` spread order

`{...other}` comes **after** `slotProps` in the JSX, so any `slotProps` passed via
`other` would override ours. In practice, callers only pass `onChange`, `readOnly`,
or `disabled` — not `slotProps` — so this is safe.

### DateTimePicker in `FormView` (read-only)

`FormView` passes `readOnly` to `DateTimeWrapper`:

```tsx
<DateTimeWrapper label="Login Time" date_time={src.login_time} readOnly />
```

MUI DateTimePicker respects `readOnly={true}`:
- The field is non-editable
- The clear button (`clearable: true`) is automatically hidden
- No UI changes needed in `FormView`

---

## CI/CD

### AUTH_SECRET and `.env.test`

**Corrected 2026-09-12**: `.env.test` no longer carries a committed `AUTH_SECRET` at all — verified
against the current `.env.test` (no `AUTH_SECRET` line) and `.github/workflows/ci.yml`. The mechanism
described below (a hardcoded value in `.env.test`, with a rule about when to override it from a repo
secret) has been superseded by a different fix for the same underlying risk.

**Current mechanism**: the CI workflow generates a disposable, test-only `AUTH_SECRET` in-workflow —
`echo "AUTH_SECRET=$(openssl rand -base64 32)" >> .env.test.local` — instead of reading it from a
repository secret. This is deliberate: GitHub does not pass repository secrets to Dependabot-authored
`pull_request` runs or to fork PRs (Dependabot/forks have their own separate secrets store), so a
`secrets.AUTH_SECRET` reference resolved empty for those PR types, got written to `.env.test.local`
anyway, and only surfaced much later as a NextAuth `MissingSecret`-shaped failure deep into the UI test
suite (the same downstream symptom this section originally described: HKDF's `"ikm" must be at least
one byte in length`, no session cookie, "Sign Out" never appears). Generating the value in-workflow
removes CI's dependency on repository secrets entirely and keeps behavior identical for every PR type
(first-party, fork, and Dependabot).

**Fail-closed guard**: immediately after generating it, the workflow asserts the value is non-empty in
`.env.test.local` and fails the job (`exit 1`) if it resolved empty — catching a future accidental
regression at env-generation time instead of letting it resurface as a confusing downstream test
failure.

**Rule (updated)**: do not reintroduce a `secrets.AUTH_SECRET` reference into the CI workflow for this
job — it reproduces the exact failure mode above for Dependabot/fork PRs. If a local/worktree run needs
`AUTH_SECRET`, provide it via the local env setup, not by committing a value to `.env.test`.

### Database

The test database is provided by `npm run docker:up:test` (docker-compose), which
starts Postgres on port 5432 (the `${POSTGRES_PORT:-5432}` default in
`docker-compose.test.yml`) matching `DATABASE_URL` in `.env.test`. Do **not** add
a redundant `services.postgres` block in the workflow — it runs on a different port
and is never connected to.

`docker-compose.test.yml`'s `postgres-test` and `redis-test` are single shared
instances. Do **not** run multiple E2E suites (e.g. `test:e2e:cy:api` and
`test:e2e:cy:ui`) concurrently against them — each suite's `db:reset` races the
other's in-flight test data, causing FK violations and other spurious failures.
Run E2E suites sequentially, not in parallel.

---

## Cypress version held back

**Update, 2026-11-27: cypress moved to `^16.4.0` for Chrome 158.** The GitHub-hosted runner image
started shipping Chromium 158, and cypress 16.0.0 then aborted every multi-spec `cypress run` as the
**second** spec opened. The first spec passed in full, then:

```
Running:  approval_flow_desktop_crud.cy.ts    (2 of 77)
* is not a valid URL
Error: * is not a valid URL
    at b._handleMessage (<embedded>:...)
```

The error comes from the cypress process itself, not from a spec. Between specs, cypress clears
browser storage through CDP with the origin `*`, and Chrome 158 rejects that origin. The CI symptom
depends on the browser on each job's runner. Within one CI run, jobs that got Chromium 157 passed
(List Child, Version Of and Child DataGrid gates), and jobs that got Chromium 158 failed (E2E Tests,
Security Matrix E2E Gate). A job that runs a single spec never fails this way, so a passing gate job
does not prove the cypress version is compatible. Cypress fixed this in **16.3.0** (and 15.21.2):
"in Chrome 158 and later, `cypress run` stopped with the error `* is not a valid URL` when it opened
a second spec" (cypress-io/cypress#35195; the related Chrome 158 `unload` fix is #35198). 16.1.x and
16.2.x do not have the fix.

The `ignore:` rule in `.github/dependabot.yml` (below) is why no automatic PR delivered the fix:
dependabot suppresses cypress minor/patch updates, so a browser-compatibility fix in a cypress minor
release has to be applied by hand. When CI fails inside the cypress process (no failing `it`, an
`<embedded>` stack trace) right after the runner's Chrome major version changes, check the cypress
changelog for a fix before you debug the specs.

Bumping cypress by hand also means bumping its `allowScripts` key in `package.json`.
`"cypress@<version>": true` names an exact version. If the key is stale, npm blocks cypress's
postinstall, which is the script that downloads the binary.

Re-verified on 16.4.0 (2026-11-27, local Chromium 157): `dashboard.cy.ts` passed 13/13 with no
retries, so the `group_by_field` timeout described below does not reproduce on this version. The full
`test:e2e:cy:api` gate passed as well (38 specs, 467 tests). The dependabot `ignore:` rule is still in
place. Whether to lift it now is a separate decision.

**Important update, verified 2026-09-12**: `package.json` now pins `"cypress": "^16.0.0"` — a
**major**-version bump past the 15.16.0 baseline this whole section is about (landed via a plain
dependabot PR, "build(deps-dev): bump cypress from 15.16.0 to 16.0.0", merged as PR #495). This is not
a contradiction of the `dependabot.yml` rule below: that `ignore:` block only silences
`version-update:semver-minor`/`semver-patch` for cypress, so a semver-**major** dependabot PR was never
blocked by it and went through normally. Whether the underlying `group_by_field`/`dashboard.cy.ts`
timeout this section documents still reproduces on cypress 16.0.0 is **unknown** — no follow-up
investigation, fix commit, or CHANGELOG entry documenting a re-verification was found in this repo, and
verifying it would require actually running `test:e2e:cy:ui`'s `dashboard.cy.ts` spec, which was out of
scope for this documentation crosscheck. Whoever next touches `dashboard.cy.ts` or this dependabot rule
should re-run the same single-variable control experiment described below against cypress 16.0.0 before
assuming either "still broken" or "fixed."

`.github/dependabot.yml` excludes `cypress` from `npm-minor-and-patch` grouping
and additionally `ignore`s its routine minor/patch updates (both the `main`
and `develop` copies — see the comment block above `version: 2` in either
file for the mechanics). This section is the "why", so a future "can we
upgrade cypress now?" decision doesn't have to re-run the investigation.

**What broke**: a dependency-update PR bumping 26 npm packages together,
including cypress 15.16.0 → 15.19.0, failed CI with 3 `dashboard.cy.ts`
failures, all the same assertion:

```
AssertionError: Timed out retrying after 10000ms: Expected to find element:
`div[data-field="group_by_field"]`, but never found it.
  at getDataGridCell (cypress/support/datagrid-helpers.ts:19)
```

**Root cause**: cypress itself, not the product code or any MUI
package. Confirmed with a single-variable control experiment in an isolated
worktree (not the shared working tree):

1. develop tip, no changes → `dashboard.cy.ts` 15/15 pass.
2. All 24 non-cypress packages from the PR applied (cypress still 15.19.0)
   → 3/15 fail, same `group_by_field` timeout as CI.
3. Identical build/server as (2), but `cypress@15.16.0` swapped in via
   `npm install --no-save cypress@15.16.0` (no rebuild) → 15/15 pass again.

Only the cypress binary changed between (2) and (3), so cypress is the sole
variable that flips the result. An initial hypothesis that a shared MUI
dependency (`@mui/x-internals`, pulled forward by `@mui/x-charts`) was the
cause was tested and **refuted** — pinning `@mui/x-charts` back while
keeping cypress at 15.19.0 did not fix the failures.

**Why this is plausible**: `getDataGridCell` (`cypress/support/datagrid-helpers.ts`)
does `cy.get('div[role="row"]...').find('div[data-field=...]').scrollIntoView()`.
`group_by_field` is a rearward DataGrid column that can be unrendered while
off-screen due to column virtualization. The Cypress 15.16.0→15.19.0
CHANGELOG doesn't call out a `scrollIntoView`/visibility change by name, but
includes timing/layout-adjacent items (e.g. 15.18.1 keyup deferred to a
microtask, 15.19.0 ResizeObserver-loop crash fix) — plausible contributors,
not confirmed by name. The control experiment above is the actual evidence;
the CHANGELOG scan is supporting color, not proof.

**Scope**: only `dashboard.cy.ts` was affected — the product code and every
other spec were green in that same PR's CI run. This is a test-infra
regression, not a product regression.

**Un-holding cypress later**: `datagrid-helpers.ts` likely needs a
robustness fix (e.g. an explicit horizontal scroll before
`scrollIntoView()`) before cypress can move again. That fix is out of
scope for this investigation and not yet scheduled — **but see the "Important update" note above**:
cypress moved to 16.0.0 anyway (a major-version dependabot PR the minor/patch-only `ignore` rule never
covered), independent of whether this robustness fix ever landed.

---

## Gotchas and known issues

### Test data values

| Field type | Required value | Edit value |
|---|---|---|
| text (name) | `Test {Title}` | `Updated {Title}` |
| text (other) | `Test {Label}` | `Updated {Label}` |
| number | `100` (clamped to min/max) | `200` |
| datetime (start/login) | `01/15/2025 09:00 AM` | `06/15/2025 02:00 PM` |
| datetime (end/logout) | `01/15/2025 05:00 PM` | `06/15/2025 06:00 PM` |
| boolean | `true` | `false` |
| autocomplete | `deps.{target}.name` | same |

End/logout datetimes use 5 PM to distinguish from start/login at 9 AM.

### `fillDateTime` calendar picker fails in headless mode

The original approach clicked the calendar icon button to open the MUI DateTimePicker
popup. This **fails in headless Chromium**: Cypress's synthetic `.click()` does not
give the document real focus, so MUI either never opens the picker or closes it
immediately due to blur detection. The `.MuiPickerPopper-root` element never appears
in the DOM.

```
AssertionError: Timed out retrying after 4000ms:
Expected to find element: `.MuiPickerPopper-root`, but never found it.
```

It does **not** occur in headed `cy:open` because the browser window has real focus.
**Fix**: use digit-only keyboard input (see `fillDateTime` above).

### `process.env.NODE_ENV` branches are statically fixed at Next.js build time

Next.js inlines and dead-code-eliminates `process.env.NODE_ENV` checks at build
time — a production build always resolves `NODE_ENV === 'test'` to `false`, even
when the app is actually running against the test env. Do **not** gate test-only
behavior on `NODE_ENV`; use a dedicated env var (e.g. an explicit test-mode flag
read from `.env.test`) instead, so the branch survives the production build.

### `singleSelect` display with no options

MUI DataGrid shows the raw value (the cuid) when no matching `valueOptions` entry is
found. Always ensure the parent list is passed from the page; use `valueGetter` as a
separate fallback for view mode.
