# Authorization: Default-Deny Permission Model

## Principle

The authorization system uses **default-deny**: a user with no explicit permission records is
denied all CRUD operations on every model. Access is only granted through explicit role-based
permission records.

## Role-Permission Model

Permissions are defined per-model, per-role. The schema:

```
role (name, users[])
  └── permission (name=entity, role_id, create, read, update, delete)
```

A user's effective permissions are computed by:
1. Collecting all `permission` rows for their roles (excluding special roles on list pages).
2. OR-merging flags across all matching rows.
3. If **no rows match** → all flags default to `false` (deny all).

Special roles `Creator` and `Assignee` are resolved at item level: they only grant
`read`/`update`/`delete` on items the user owns or is assigned to, never `create`.

## seed-baseline.ts Role

`scripts/seed-baseline.ts` seeds an `Administrator` role with full CRUD on 7 entities:

```
user, role, organization, permission, setting,
approval_flow, dashboard
```

An embedded entity without screens or routes of its own (`approval_request`, `comment`, `attachment`,
`dashboard_widget`) gets no row: nothing checks a permission named after it (approval actions follow the
approval flow's rules, comments and attachments the owner's permission), and the Permissions screen cannot
name it ([entity-select-options.md](entity-select-options.md)).

Plus an 8th, read-only permission row on `audit_log` (create/update/delete: false). This row is what lets an
administrator read the audit log: holding the `Administrator` role alone is not enough (Issue #1124,
[api-key-scope.md](api-key-scope.md)). The test helper `grantAllEntityPermissions` adds the same row.

This is a **fixed enumeration, not schema-derived**: consumer-added entities
(see "Adding Tests for a New Entity" below) are never in this list, so the
seeded `Administrator` role starts with zero permissions on them until an
admin explicitly grants them via the Permissions UI — a deliberate
least-privilege-by-default boundary, not a bug. See
`docs/knowledge/seed-baseline-credential-hardening.md` §"Fixed permission
enumeration" for the full rationale, plus that doc's credential-hardening
change (production provisioning now requires `SEED_ADMIN_EMAIL`/
`SEED_ADMIN_PASSWORD` and mints a random `api_key`, instead of the fixed
`admin@example.com`/`password123`/literal-`api_key` defaults below staying
usable in production).

Only the admin account (`admin@example.com`) receives this role by default. New users start
with zero permissions until an Administrator explicitly assigns roles.

## Test 3-Category Classification

All tests fall into one of three categories:

| Category | Description | Permission setup |
|----------|-------------|------------------|
| **1. Normal-flow** | CRUD operations, page rendering | Call `grantAllEntityPermissions()` / `cy.task('db:grantAllPermissions')` after seed |
| **2. No-permission** | Verifies deny behavior (403/access denied) | No grant needed; test user has no roles by default |
| **3. Permission-independent** | Login/registration, pure UI | No permission setup needed |

### Category assignments (current tests)

**Cypress E2E:**
- `cypress/e2e/auth.cy.ts` → **Category 3** (login/register, no CRUD)
- `cypress/e2e/mobile/layout.cy.ts` → **Category 1** (navigates to `/role` page)

**Vitest unit/component tests:**
- All tests in `lib/`, `components/`, `app/`, `auth.test.ts`, `test/flows/` → **Category 3**
  (use mocked Prisma, never touch the real authz layer)
- `lib/authz.test.ts` → **Category 2** (explicit no-permission and deny assertions)

## Adding Tests for a New Entity

When adding a new **default** entity to `code_generator/json_schema.yaml` (app-generator, the
generator's own baseline schema):

1. Nothing to add to `ALL_ENTITIES` in `cypress/support/db-helpers.ts`: it is generated (see N below), and any
   entity with `x-generate.test: true` or `x-generate.api: true` is on it.
2. Add it to `scripts/seed-baseline.ts` entities array, but only if it has screens or routes of its own (it is
   offered by the Permissions screen). An embedded entity gets no row.
3. For new Cypress normal-flow tests: use `cy.task('db:grantAllPermissions')` in `beforeEach`.

Consumer/project-specific entities (defined in a consuming project's own `prj/code_generator/
json_schema.yaml`, e.g. `leave_request`) must **not** be added to `scripts/seed-baseline.ts` —
that file is generator-owned and shared by every consumer. Project-specific fixture data
belongs in the consuming project's own test helpers/tasks (see `prj/cypress/support/
project-tasks.ts`), not the shared seed script.
4. For API-level no-permission tests: add cases to `lib/authz.test.ts`.

## Existing Test Refactoring Guide

If a test was written before the default-deny change and now fails with access denied:

1. Determine if it is a normal-flow test (Category 1).
2. Add `cy.task('db:grantAllPermissions')` after `cy.task('db:seed')` in `beforeEach`.
3. For Vitest integration tests hitting a real DB: call `grantAllEntityPermissions()` from
   `cypress/support/db-helpers.ts` (or create an equivalent helper in `test/helpers/`).

## seed/grant vs Generated Test Expected Value Design

### Problem

`db:seed` and `db:grantAllPermissions` pre-populate rows in the `role`, `permission`, and
`user` tables before any user data is inserted. This means that the generated "1.1 returns
empty page" and "1.2 returns page with items" tests cannot expect 0 / 1 rows for these
specific entities.

### What each hook inserts

| Entity     | Inserted by        | Count                                 |
|------------|-------------------|---------------------------------------|
| `role`      | `grantAllPermissions` | 1 ("Administrator")                |
| `permission`| `grantAllPermissions` | N (1 per base entity in schema)    |
| `user`      | `seedTestDatabase`    | 1 (test user)                      |
| all others  | neither               | 0                                  |

N is **not** simply "every base entity in the schema" — it's the size of `ALL_ENTITIES`
(`cypress/support/db-helpers.ts`), which `code_generator/generate.py`'s `db_helpers_context()`
derives as the union of (a) entities with `x-generate.test: true` (the ones that get a generated
Cypress spec at all), (b) entities with `x-generate.api: true` (Issue #1491: an entity whose specs
are hand-written still needs its row, or `openapi_permission_filter.cy.ts`'s full-document test
sees its schemas filtered out) and (c) any entity referenced as a labelField target elsewhere in the
schema that has an API route or screens of its own (a form's picker calls the target's
`search{Target}Options()`, which checks read on it even when the target has `api: false`; internal
entities are left out) — sorted and deduplicated. An `x-self-only: {admin_bypass: true}` entity is left out of (b):
the Administrator reaches it without a row. On the current default schema that union has **7**
members (`app_setting, approval_flow, dashboard, organization, permission, role, user`) — the other
default entities (`setting`, `approval_request`, `comment`, `reaction`, `attachment`,
`dashboard_widget`) are self-only or embedded, so they're outside `ALL_ENTITIES` and never get a
`permission` row from `grantAllEntityPermissions()`. Treat the exact count and membership as
something to re-check (`cypress/support/db-helpers.ts`'s `ALL_ENTITIES` is the live source of
truth) rather than assume from this description — it changes whenever an entity's `test` flag or
labelField references change.

### Solution: parameterized `seed_count` in the generator

`code_generator/generators_test.py` → `api_spec_context()` computes a `seed_count` per
entity:
- `role` → `seed_count = 1`
- `permission` → `seed_count = N` (counted from schema at generation time)
- `user` → `seed_count = 1`
- all others → `seed_count = 0`

`code_generator/templates/test_api_spec.cy.ts.jinja2` uses `seed_count` to adjust tests:
- **Test 1.1**: when `seed_count == 0` → expects empty rows; otherwise expects `seed_count` rows
- **Test 1.2**: always expects `seed_count + 1` rows after `db:populateX, 1`

### user entity: hidden Prisma-required fields

`user_detail.x-generate.fields = [name, image_id, roles]` omits `email`, but Prisma requires it
(NOT NULL + UNIQUE). The generator's `helper_context()` now computes `extra_prisma_fields` —
required schema fields not in the UI fields list — and includes them in `prisma.create()` data
for populate helpers. For `user`, this adds:

```typescript
email: `test-${i}-${Date.now()}@example.com`,
```

### Maintenance notes

- If a new base entity is added to `json_schema.yaml`, the permission `seed_count` automatically
  increases (re-run `npm run generate-code`).
- If `grantAllPermissions` is changed to create additional roles, update `seed_count = 1` for
  the `role` case in `api_spec_context()`.
- If `seedTestDatabase` is changed to create multiple users, update `seed_count = 1` for the
  `user` case accordingly.

## Non-API e2e Test Seed/Grant Adjustments

### Problem: desktop DataGrid virtual-scroll limitation

`getDataGridRowCount()` (`cypress/support/datagrid-helpers.ts:207`) counts rendered DOM rows
(`div[role="row"][data-rowindex]`). With a fixed-height 500px DataGrid container and MUI's
default row height (~52px), only ~11 rows are rendered in the DOM at once — so this helper
undercounts whenever an entity's actual row total exceeds that window (e.g. it would have
undercounted `permission`'s test 1.3 back when `ALL_ENTITIES` — and so `permission`'s
`seed_count` — was large enough to push `seed_count + 3` over ~11; see "N is not simply..."
above for why that count now varies with schema/test-flag changes).

**Solution, and current status**: `getDataGridTotalRowCount()` (`datagrid-helpers.ts:216`) reads
MUI DataGrid's `aria-rowcount` attribute instead, which is `1 (header) + total_data_rows`
regardless of virtual-scroll state. The generator template (`test_spec.cy.ts.jinja2`) now uses
`getDataGridTotalRowCount()` unconditionally for every generated entity's tests 1.1/1.2/1.3 (lines
~51/60/69, plus the split-related count assertions further down) — not only for entities that
happen to exceed the ~11-row window today. The virtual-scroll undercount this fixed is real, but
the fix is no longer entity-conditional; it's the standard row-count assertion generator-wide.

### Problem: mobile test 4.2 FK constraint violation for user entity

In the mobile CardList spec, test 4.2 selects 2 checkboxes by index and deletes them.
With `seed_count=1` for `user`, the seed test user appears in the card list. Because the
seed user is the `creator_id` of all populated users and has a RESTRICT FK constraint,
deleting it fails and crashes the page (all checkboxes disappear).

**Solution**: When `seed_count > 0`, test 4.2 uses the `cy.task` return value to identify
the two populated records by name (e.g., `records[0].name = 'User 1'`) and selects them
explicitly via `aria-label="Select User 1"`. This avoids selecting the seed user entirely.

### Gate expansion: API + non-API e2e tests run together

`update-generator` and `update-code` tasks now require both:
- `npm run test:e2e:cy:api` — API-layer Cypress specs
- `npm run test:e2e:cy:ui` — desktop + mobile Cypress specs (non-API)
- `npm run test:vitest` — Vitest component/unit tests (excludes `test/flows/`)

These are reflected in `AGENTS.md` gate matrix and `package.json` scripts.

See also [security-asvs-coverage.md](security-asvs-coverage.md), which maps each OWASP ASVS 5.0 requirement to the code, test or Issue that covers it.
