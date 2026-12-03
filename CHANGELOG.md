# Changelog
All notable changes to this project will be documented in this file.
The format is based on Keep a Changelog (https://keepachangelog.com/),
and this project adheres to Semantic Versioning (https://semver.org/).

## [Unreleased]
### Breaking
- **An `x-bridge` child is part of its parents** (Issue #1453). The child has no screens, routes or
  organization of its own: each parent in `x-bridge.parents` shows its children as an embedded DataGrid and writes
  them through its own create/update (Server Action, REST, bulk); the parent's permission and organization checks
  cover them. The declaration becomes `x-bridge: {name: <bridge>, parents: [<entity>, ...]}`; `child`,
  `parentCardinality`, `{role, target, labelField}` parent entries and the array form are refused. `generate-code`
  no longer writes the bridge model or its columns, and no longer emits `<Child>BridgeGrid.tsx`, the child's pages or
  `prisma/bridge_additions.prisma`. A split part now gets a fresh, empty bridge row for every one-to-one bridge FK
  (x-bridge, `commentable_id`, `attachable_id`): the parent's children, comments and attachments stay with the parent.
  **Action:** declare the bridge definition with an array property of the child (the `commentable.comments` shape),
  write the bridge model and the `<bridge>_id` columns in `prisma/schema.prisma`, remove the child's `x-generate`,
  `organization_id` and `x-display`, and migrate the declaration. See `docs/knowledge/schema-yaml-configuration.md`
  §7.6 and `docs/knowledge/bridge-interface-design.md`.
- **Dashboard widgets filter with a list of conditions** (Issue #907). `dashboard_widget.filter_field` and
  `filter_value` are replaced by `filter_conditions` (`Json @default("[]")`), and `POST /api/dashboard/aggregate` takes
  `filter_conditions` instead of `filter` and `conditions`, which now return 400. **Action:** write the migration from
  `prisma/sql/dashboard_widget_filter_conditions_migration.sql` (`prisma migrate dev --create-only`, then replace the
  body): each widget's former filter becomes one `equals` condition and matches as before. A REST caller sends
  `filter_conditions: [{ "field", "operator"?, "value" }]`. See `docs/knowledge/dashboard-guide.md` ("Filters",
  "Upgrading widgets with the former single filter").
- **API keys move to their own table** (Issue #1124). `user.api_key_hash`, `api_key_issued_at` and
  `api_key_expires_at` are replaced by `api_key` rows, and `audit_log` gains `api_key_id`. **Action:** write the
  migration from `prisma/sql/api_key_multi_migration.sql` (`prisma migrate dev --create-only`, then replace the body):
  each existing key becomes an unrestricted key named `Default` with the same hash and expiry, so every key keeps
  working with the same permissions. Code of your own that reads the old columns uses `api_key`. See
  `docs/knowledge/api-key-scope.md` ("Consumer migration").
- **A list sorts and filters only by indexed columns** (Issue #901). `GET /api/{entity}`, the list Server Action and
  every panel built from them (Web, mobile, dashboard widget filters, OpenAPI) accept a column only when
  `schema.prisma` gives it an index of its own (`@id`, `@unique`, or the leftmost column of an `@@unique` or B-tree
  `@@index`), or when it is enum- or boolean-typed. A request that filters or sorts by an unindexed enum / boolean
  column runs under a 5-second statement timeout and answers 400 when it is cancelled. **Action:** `generate-code`
  prints the columns each entity no longer searches (`List search: ...`; in this repository `created_at` and
  `updated_at` on most built-in entities); add `@@index([column])` for any that must stay searchable. See
  `docs/knowledge/list-filter-sort-column-type-dispatch.md`.
- **The label column a relation is shown and filtered by needs an index** (Issue #900). When a list shows a
  many-to-one or one-to-one relation column, or a form draws a many-to-many picker, the target's single-column
  labelField must be indexed; `generate-code` fails otherwise. **Action:** run `python3 scripts/add_required_indexes.py`
  and write the migration for the indexes it adds at the next deploy. See `docs/knowledge/prisma-schema-conventions.md`
  ("Relation label indexing").
- **`payable` gains `expires_at`** (Issue #789). `generate-code` replaces the generated `payable` model in
  `prisma/schema.prisma`. **Action:** in an app with an `x-payment` entity, write the migration (a nullable
  `expires_at timestamptz(0)`, and `@@index([status, expires_at])` replacing `@@index([status])`). See
  `docs/knowledge/stripe-payment-integration.md` ("The `payable` model").
- **Reading the audit log needs an `audit_log` permission row** (Issue #1124). Holding the `Administrator` role was
  enough before. `npm run db:seed-baseline` adds the Administrator's read row when it is missing; a deployment whose
  administrators use another role grants `audit_log` read to that role on the Permission screen.

### Added
- **Every opt-in schema key is exercised by the mandatory gate, or listed with a reason** (Issue #1120). The security
  fixture (`test:security-matrix-e2e-gate`, update-generator step 14f) gains `sx_order` and changes `sx_task`:
  - `sx_order` has a state machine (`x-state-machines`), its own enum label namespace (`x-enum-namespace`), a field
    readonly on every view (`x-readonly`), a field readonly on this view (`x-readonly-fields`) and a field the server
    fills with the actor (`x-server-value`).
  - `sx_task` now narrows its assignee picker by the chosen account (`x-autocomplete-context`).

  The gate checks the generated output for each feature. The new
  `code_generator/tests/test_optin_feature_fixture_coverage.py` (in `npm run test:pytest`) fails when a schema key the
  generator reads is declared in no schema a gate step builds, unless it is listed with a reason in
  `code_generator/optin_feature_coverage_allowlist.yaml`. See `docs/knowledge/optin-feature-gate-coverage.md`.
- **`payment_reconciliation` scheduled task** (Issue #789). Declared under `x-scheduled-tasks`, its generated handler
  settles `x-payment` records whose Stripe webhook never arrived: a paid session is confirmed, an expired one (or a
  record that never got a session) is removed through the entity's own delete, from what Stripe reports for each
  pending row past its session's expiry. It runs once per business date, like every scheduled task. See
  `docs/knowledge/stripe-payment-integration.md` ("Reconciliation").
- **Release settings for the Expo app** (Issue #987). `x-generator.mobile` takes optional `slug`, `version`,
  `android_package`, `ios_bundle_identifier`, `icon`, `splash`, `eas` (`project_id`, `owner`), `updates.enabled`,
  `development_client` and `api_base_url` per build profile. The generator writes them to `mobile/app.json`, writes a
  new `mobile/eas.json` (`preview` APK and `production` profiles, plus `development` when the development client is
  on; EAS numbers the builds with `appVersionSource: remote` and `autoIncrement`), and adds `expo-dev-client`,
  `expo-updates` or `expo-splash-screen` only when a setting needs it. A new `mobile/app.config.js` takes the display
  name from `NEXT_PUBLIC_APP_TITLE`. With `enabled: true` alone the app is generated as before. See
  `docs/knowledge/mobile-executable.md` ("Release settings").
- **A dashboard widget filters like the entity list** (Issue #907). The widget editor shows the list's own filter panel
  for the data source: any column the list filters (free text included), a reference by its label, and a From / To day
  range for a date. Conditions are checked and converted by the list's `buildFilter`, so a value that does not fit is
  reported (`invalidFilterValue`, `invalidFilterOperator`, `malformedFilter`) instead of failing in the database. The
  generator writes each data source's filter inputs into `lib/dashboard/catalog.ts` (`dashboard_filter_spec`). A new
  fixture gate, `npm run test:dashboard-e2e-gate` (update-generator step 14h, CI job `dashboard-e2e-gate-fixture`), runs
  every condition kind through the aggregate route, the save routes and the editor. Tests:
  `lib/dashboard/aggregate.test.ts`, `lib/dashboard/widget-problem.test.ts`, `components/dashboard/filter-panel.test.ts`,
  `code_generator/tests/test_dashboard_catalog.py`, `code_generator/tests/fixtures/dashboard_e2e_gate/`.
- **Prisma `Json` columns can be declared in `json_schema.yaml`** (Issue #907). The schema deriver maps them to a nominal
  `type: object` with the parsed `@default`; the generator passes the value through (TS `any`, read-only JSON text in an
  embedded grid, the default as a new child row's value, no `type` in OpenAPI). Editing one needs an
  `x-custom-component`. Tests: `code_generator/tests/test_json_column.py`, `code_generator/tests/test_schema_deriver.py`.
  See `docs/knowledge/schema-yaml-configuration.md` §4.1.
- **Completion gates run cheap checks first and re-run only what a fix touches** (Issue #1451). Each gate has a
  `### Run order` (lint, Semgrep, vitest, audits and the tsc fixture gates before pytest, the build and Cypress).
  Steps run through `python3 scripts/gate_plan.py run`, which records the work tree each passed on; after a fix,
  `gate_plan.py plan` re-runs only the steps that read a changed file (a fix in hand-written code re-runs the
  update-code gate and Semgrep), and an unknown path re-runs everything. `gate-runner` keeps going past failures that
  do not block later steps, and the Stop hook `gate-verify` checks the ledger. See
  `docs/knowledge/gate-reverification.md`.
- **Several API keys per user, each limited to roles or not** (Issue #1124). The account settings page lists the
  user's keys by name and hint and issues, limits, re-dates and revokes them (`siteConfig.auth.apiKeyMaxPerUser`,
  default 10). A key either uses every permission of its user, following later role changes, or only the roles chosen
  for it (Creator / Assignee included). Taking a role from the user or deleting the role removes it from the key, and a
  limited key left with no role is refused every operation rather than falling back to every permission. Role checks
  outside permission rows (the Administrator bypass of `x-self-only` entities, the `ScheduledTaskRunner` role,
  approval roles) follow the key through `actorHoldsRole()` / `getUserRoleIds()`; hand-written code that checks or
  changes role membership uses them and `pruneStaleApiKeyRoles()`. A key of an invalidated or erased user is refused,
  and erasure deletes every key of the user. Each audit row records the API key the request used (`api_key_id`,
  included in the digest only when set). Tests: `lib/authz_api_key_scope.test.ts`, `lib/api-key-scope.test.ts`,
  `lib/setting/api-key-actions.test.ts`, `components/setting/ApiKeyPanel.test.tsx`,
  `cypress/e2e/api/api_key_scope.cy.ts`, `cypress/e2e/auth/settings_api_key_issue.cy.ts`. See
  `docs/knowledge/api-key-scope.md`.

### Fixed
- **An `x-bridge` child validates in a Stage-4 schema** (Issue #1120). `validate.py` compared `x-bridge.child` with the
  raw definition key (`__note`), so every bridge child was refused with "must match the declaring entity name". It now
  compares with the entity name. `schema-yaml-configuration.md` §7.6 now says to write the `<child>able` model and the
  bridge columns in `schema.prisma`, because `build_user_schema.py` refuses a definition with no Prisma model. The
  generated bridge child still has defects, tracked in Issue #1453.
- **A dashboard reference labelled through a relation can be grouped or split by** (Issue #1450). A foreign key whose
  `labelField` is dotted (`test_plan.name`) failed with `PrismaClientValidationError: Unknown field 'test_plan.name' for
  select statement` as Group by or Series. The label is now selected as a nested select and read along the path; a
  relation on the way that is not set shows `(unnamed)`. As in lists and forms, only the target entity's read permission
  and scope apply. Tests: `lib/dashboard/aggregate.test.ts`, `code_generator/tests/fixtures/dashboard_e2e_gate/`.
- **The `audit-mobile` CI job no longer breaks when the schema already enables mobile.** The job switched
  `x-generator.mobile.enabled` on by inserting a second `mobile:` key, so a schema that committed `mobile: enabled: true`
  failed `generate-code` with ruamel's `DuplicateKeyError` before `npm audit` ran. `scripts/enable_mobile_generation.py`
  now inserts the key, flips `enabled: false`, or leaves the schema unchanged, and the job audits `mobile/package.json`
  whatever the committed schema says. Tests: `code_generator/tests/test_mobile_audit_workflow.py`. See
  `docs/knowledge/mobile-app.md`.
- **`scripts/vercel-setup.sh` keeps one private Blob store per target and never injects `[SENSITIVE]`** (Issue #1434).
  Step C used to read `BLOB_READ_WRITE_TOKEN` back with `vercel env pull`, which returns `[SENSITIVE]` for a Secret
  variable, and could inject that placeholder into Production. It also created one public store shared by Production
  and Preview, and could stop silently. Now `.env.production.local` is the source of truth for each target:
  `ATTACHMENT_BLOB_READ_WRITE_TOKEN`, `BLOB_STORE_ID` and `BLOB_READ_WRITE_TOKEN` for Production, and the same names
  with `_STAGING` for Preview (`ATTACHMENT_BLOB_READ_WRITE_TOKEN_STAGING` and `BLOB_STORE_ID_STAGING` are new). Each
  one that is set is injected under its own name. A target with none gets a private store
  `<project>-uploads-<target>`, created in the committed region and connected to that target only, and its id is saved
  as `BLOB_STORE_ID[_STAGING]`. The script stops, naming the variable to set, when a store of that name already exists,
  when an unrecorded Blob variable is already on the target, or when Production and Preview resolve to the same store.
  `VERCEL_BLOB_STORE_ID` is no longer read. **Action:** on a project set up by the old Step C, the next run stops,
  because the connected store's `BLOB_READ_WRITE_TOKEN` is on both targets but not in `.env.production.local`. Record
  Production's token or store id as `BLOB_READ_WRITE_TOKEN` / `BLOB_STORE_ID`, and give Preview its own store (set its
  `_STAGING` variable, or disconnect the old store from Preview so the script creates one). The Vercel scripts also use the non-deprecated CLI forms
  (`project create`, `env add/rm --environment`, `env rm --confirm-name`). Tests: `scripts/vercel-blob-setup.test.ts`.
  See `docs/knowledge/attachment-storage.md`.

### Internal
- New `update-docs` task type (`/update-docs`, consumers: `docs/consumer-commands/update-docs.md`): a docs-only
  change runs a scope check against CI's docs-only list (`npm run check:docs-only`), pytest and the README sync
  check instead of the full build and Cypress gate. See `docs/knowledge/update-docs-gate.md`.
- `npm run test:e2e:cy:spec -- <spec>` re-runs only the named Cypress specs, and the update-code, add-component and
  generate-schema gates (and the consumer gates) run it when the task names specs that failed in CI. See
  `docs/knowledge/testing-cypress.md` "Re-running named specs".

## [7.0.2] - 2026-11-25
### Security
- **Code scanning alerts fixed** Python packages, Dependabot, and other security / CI related configurations are updated. As a result, majority of code scanning issues will be solved. 

### Changed
- **Multiple list items selectable in one go** (Issue #1411). In list item selection in UI, including many-to-many relations and attachments, now it is possible to select multiple items in one go. 

### Fixed
- **Write-only entities (`x-generate` `list: false, view: false, api: true`) work again.** The generated API spec no
  longer calls routes such an entity does not have (7.0 sent 6.1 / 6.2 / 7.1 to `GET /api/<entity>` and re-read rows
  for 4.2 / 7.4 / 7.10 through `GET /api/<entity>/:id`, which answer 405): authentication is probed on `/options`, 7.1
  is emitted only with `list`, and rows are re-read from the database. `GET /api/openapi.json` shows a write-only
  entity to a caller who holds a permission one of its write operations needs, instead of hiding it from every caller
  (grant-all-permissions never grants `read` on it). Specs of entities with `view: true` are unchanged. See
  `docs/knowledge/testing-cypress.md` and `docs/knowledge/generated-documentation-and-openapi-spec.md`.

## [7.0.1] - 2026-11-19
### Breaking
Web session model (in Prisma) and corresponding migration file(s) will be needed

### Security
- **The registration domain allow-list also applies to a changed email address** (Issue #1402). With
  `registrationAllowedDomains` / `REGISTRATION_ALLOWED_DOMAINS` set, the settings screen and `PUT /api/setting/:id` /
  `PUT /api/setting/bulk` refuse a new address outside the list (`400`; a `VALIDATION` failure on `email` on the
  screen), before the password check and any mail. With email verification on, a pending change link to an address
  that left the list since it was sent answers `403 EMAIL_NOT_ALLOWED`. An unchanged address is not re-checked. See
  `docs/knowledge/authentication.md` ("Changing the email address").
- **Stronger password policy** (Issue #1280). Every path that sets a password also refuses one over 72 bytes (bcrypt's
  limit; refused instead of truncated), a common password (`lib/auth/common-passwords.ts`, plus `PASSWORD_DENYLIST_FILE`)
  and one containing the app name or the user's name or email address (plus `PASSWORD_CONTEXT_WORDS`).
  `PASSWORD_BREACH_CHECK=hibp` adds an opt-in Have I Been Pwned check (k-anonymity range query). Existing passwords are
  not re-checked. See `docs/knowledge/authentication.md` ("Password strength").
- **Expired idempotency rows can be purged** (Issue #1299). `npm run db:purge-expired` deletes idempotency rows past their
  one-day retention (with the stored response bodies) and expired `web_session` rows; schedule it with your platform's
  cron. See `docs/knowledge/api-idempotency-and-rate-limiting.md`.
- **Web sessions are revocable server-side** (Issue #1127). New table `web_session`: write the migration for it
  (`prisma migrate dev --create-only`) as described in `docs/knowledge/migration-guide.md`. Each sign-in writes a row and
  binds the session to it; sign-out and a password reset delete rows, and `lib/auth/web-session.ts` ends one session or
  all of a user's sessions on demand. The check rides on the user lookup each session read already made, so it adds no
  query. Sessions issued before the upgrade have no row, so every user signs in again once. See
  `docs/knowledge/authentication.md` ("Server-side session revocation").
- **Auth.js cookies use the `__Host-` prefix over https** (Issue #1274) when `AUTH_URL` / `NEXTAUTH_URL` is https. The
  session cookie is renamed, so every user signs in again once. `AUTH_COOKIE_HOST_PREFIX=false` keeps the `__Secure-`
  names for a deployment that shares the cookies across hosts. See `docs/knowledge/authentication.md` ("Cookie names").
- **A new email address is verified before it is stored** when `x-generator.email-verification` is on (Issue #1400).
  Saving a changed address mails a single-use link to the new address and a notice to the current one; the address
  changes when the link is used (`/confirm-email`, `POST /api/auth/email-change/complete`). With email verification off
  nothing changes. Regenerate so the settings update paths store the confirmed address. See
  `docs/knowledge/authentication.md` ("Changing the email address").
- **The notice of a requested email change carries a cancel link.** The current address can cancel the pending change
  (`/cancel-email-change`, `POST /api/auth/email-change/cancel`), which deletes its link so the new address can no
  longer be confirmed. See `docs/knowledge/authentication.md` ("Changing the email address").
- **A changed password, email address or MFA state ends the user's other sessions.** Every web and mobile session but
  the one that made the change ends (`lib/auth/end-sessions.ts`, audited as `auth:sessions.endOthers`); a verified
  email change ends them when its link is used. See `docs/knowledge/authentication.md` ("Ending the other sessions on a
  credential change").
- **With MFA on, changing the password or the email address needs a TOTP or recovery code** (`mfa_code`) on the settings
  screen, `PUT /api/setting/:id` and `PUT /api/setting/bulk`; a request without it answers 400, a wrong code 403.
  Regenerate so the settings form shows the code field and its Server Action passes it. API clients that change a
  password or address of an MFA account must now send `mfa_code`.
- **The domain allow-lists can be set by environment variable**: `AUTH_ALLOWED_DOMAINS` (OAuth) and
  `REGISTRATION_ALLOWED_DOMAINS` (self-registration), comma-separated. A set variable replaces the list in
  `lib/site-config.ts`; unset keeps it. See `.env.example` and `docs/knowledge/authentication.md`.

## [7.0.0] - 2026-11-17
### Breaking changes
Regenerate after upgrading. The generator ships no Prisma migrations; write the migration for the schema changes below
yourself (`prisma migrate dev --create-only`, edit `migration.sql`, deploy with `prisma migrate deploy`), as described in
`docs/knowledge/migration-guide.md`. Test it on a copy of the database first.

**Schema changes and migration**
- **`user.api_key` is replaced by `user.api_key_hash` and `user.api_key_issued_at`** (Issue #1157). The plaintext key is
  no longer stored. In `json_schema.yaml`, remove the `api_key` property from `user` and remove `api_key` from the
  `x-generate.fields` of `setting`. If your schema declares its own `x-custom-components` on `setting`, add `ApiKeyPanel`.
  Do not accept the migration Prisma proposes, because it drops the keys. Replace its body with
  `prisma/sql/api_key_hash_migration.sql`, which hashes each stored key in place so existing keys keep working. Code of
  your own that reads `user.api_key` must use `api_key_hash` and `hashApiKey()`. See `docs/knowledge/api-key-hashing.md`
  ("Consumer migration").
- **New column `user.mfa_last_totp_step`** (Issue #1283): `ALTER TABLE "user" ADD COLUMN "mfa_last_totp_step" INTEGER;`.
  See `docs/knowledge/authentication.md`.
- **New column `audit_log.request_id`** (Issue #1306): `ALTER TABLE audit_log ADD COLUMN request_id TEXT;`. Run it as the
  table owner so that it reaches every partition. Digests of periods that are already closed keep verifying. See
  `docs/knowledge/audit-log-append-only.md` ("Request id").
- New optional schema key `x-generator.email-verification` (default off). No migration is needed. See
  `docs/knowledge/schema-yaml-configuration.md` (1.2).

**Behavior that changes after regenerating**
- **The server enforces the JSON schema on every write.** The JSON type, `enum`, ranges, `minLength`, `pattern`, `format`
  and `maxLength` (65535 when none is declared) are checked on REST, bulk, Server Action and CSV import writes. Before,
  only the browser form checked them. Declare a larger `maxLength` for a field that needs more. See
  `docs/knowledge/input-validation-rules-and-limits.md`.
- **Writes must not reference rows the caller cannot reach.** This covers single foreign keys, to-many set members and
  inline child rows. Such a write, and re-pointing, clearing or deleting a record that already holds such a reference,
  now fails with 404 or 403. See `docs/knowledge/multi-tenancy-and-permissions.md`.
- **Authorization API renamed.** `resolvePermissions`, `requirePermission`, `canAccess` and `ItemContext` are removed.
  Use the `*Entity*` functions (no record) or the `*Record*` functions (record required). `lib/authz.ts` is no longer a
  `'use server'` module, so a client component must not import its helpers. See
  `docs/knowledge/multi-tenancy-and-permissions.md`.
- **Error handling for hand-written code.** `handleApiError` answers `500 Internal server error` for a plain `Error`; a
  message meant for the user must be thrown as an `AppError`. Add the new `RATE_LIMITED` error code to any hand-written
  `ErrorCode` switch. A hand-written Server Action that turns errors into results should call
  `logSecurityEventForError(e)`. A hand-written route that reads the session cookie must call
  `assertSameSiteCookieWrite()`. See `docs/knowledge/error-message-framework.md`,
  `docs/knowledge/api-idempotency-and-rate-limiting.md` and `docs/knowledge/authentication.md`.
- **Sign-in.** Google sign-in no longer links to an existing user by email address; such a user connects Google from
  `/setting/accounts`. New passwords must be at least 8 characters. Mobile access tokens issued before this version are
  rejected once, and the app refreshes them. See `docs/knowledge/authentication.md`.
- **Deployment.** On hosted production, startup fails without TLS on `DATABASE_URL` and `REDIS_URL` (`rediss://`).
  `docker-compose.prod.yml` requires `POSTGRES_PASSWORD`. An app served under extra custom domains must list them in
  `AUTH_ALLOWED_HOSTS`. See `docs/knowledge/security-asvs-coverage.md` and `docs/knowledge/authentication.md`.
- **`prj:sync` refuses `prj/package.json` and `prj/package-lock.json`.** Move those dependencies to
  `prj/package.extra.json`. See `docs/knowledge/prj-sync-package-extra.md`.
- **The served OpenAPI document lists only the entities the caller may read.** To generate clients from it, use an API key
  that can read every entity. See `docs/knowledge/generated-documentation-and-openapi-spec.md`.
- **No downgrade.** A secret encrypted by this version (`v2:` format) cannot be read by an older version. See
  `docs/knowledge/cryptographic-inventory-and-key-management.md`.

### Security
- **Server-side input validation** (Issues #1271, #1273, #1393). Writes are checked against the JSON schema rules and a
  maximum string length. A value too long for its `@db.VarChar(n)` column is reported as a validation error that names the
  field. See `docs/knowledge/input-validation-rules-and-limits.md`.
- **Reference reachability** (Issues #1120, #1324, Refs #1220, #1221). Every reference a write carries, including to-many
  sets and inline child rows, must point at a row the caller can read. The security matrix declares each reference shape.
  See `docs/knowledge/multi-tenancy-and-permissions.md` and `docs/knowledge/security-test-matrix.md`.
- **Required record arguments in authorization checks** (Issues #1121, #1214). A permission check that needs a record must
  be given one, and the authorization helpers can no longer be called as Server Actions. See
  `docs/knowledge/multi-tenancy-and-permissions.md`.
- **Permission cache cleared on role changes** (Issue #731). Role, permission and membership changes clear the permission
  cache at once, and erasing a user drops their cached API key. See `docs/knowledge/multi-tenancy-and-permissions.md`.
- **API keys** (Issues #1157, #1143). Keys are stored only as a SHA-256 hash and shown once when issued. The owner chooses
  when a key expires (default 90 days). See `docs/knowledge/api-key-hashing.md` and `docs/knowledge/api-key-expiry.md`.
- **Passwords and secrets** (Issues #1291, #1239). `BCRYPT_COST` is configurable. Encrypted values carry a key id, and
  `AUTH_SECRET` can be rotated with `AUTH_SECRET_PREVIOUS` and `npm run secrets:reencrypt`. Bearer secrets are compared in
  constant time. See `docs/knowledge/authentication.md` and
  `docs/knowledge/cryptographic-inventory-and-key-management.md`.
- **Sign-in protections** (Issues #1125, #1283, #1183, #1289). Accounts lock after repeated failed sign-ins, passwords need
  at least 8 characters, a TOTP code cannot be replayed, Google sign-in no longer links by email, and mobile tokens carry
  and require `iss` and `aud`. See `docs/knowledge/authentication.md`.
- **Sessions** (Refs #1284, #1285). The session lifetime is configurable, an optional absolute lifetime can be set, and an
  email change on the settings screen requires the current password. See `docs/knowledge/authentication.md`.
- **Requests from outside the app** (Issues #1275, #1276, #1300). Cookie-authenticated writes from another site are
  refused, `proxy.ts` trusts forwarded host headers only for configured hosts, API responses are `no-store`, and sign-out
  sends `Clear-Site-Data`. See `docs/knowledge/authentication.md`.
- **Security headers and Content Security Policy** (Issue #1123). The app sends default security headers and a
  report-only Content Security Policy with a per-request nonce. See `docs/knowledge/content-security-policy.md`.
- **Rate limiting** (Issue #1245). Server Actions and the remaining REST routes are rate-limited, and a test fails when a
  route has no limiter. See `docs/knowledge/api-idempotency-and-rate-limiting.md`.
- **Security event logging** (Issue #1307). Failed authentication, permission denials (REST, Server Actions and
  hand-thrown) and rate-limit hits write a `[security-event]` line. See `docs/knowledge/logging-inventory.md`.
- **Error output and logging** (Issues #1238, #1237, #1303, #1304). Unexpected error messages are no longer returned to
  the client, all code logs through a redacting logger, the app has a root error boundary and an `onRequestError` hook,
  and ESLint enforces `eqeqeq`. See `docs/knowledge/error-message-framework.md` and `docs/knowledge/logging.md`.
- **Uploads** (Issues #1278, #1321). An upload is checked for size before it is buffered and for content against its
  extension, and `contentDisposition()` has unit tests. See `docs/knowledge/upload-limits-and-malicious-file-handling.md`.
- **Deployment hardening** (Issues #1293, #1296, #1297). Production refuses database and Redis connections without TLS,
  `docker-compose.prod.yml` no longer defaults the database password, and the Dockerfile `HEALTHCHECK` probes a route
  that exists. See `docs/knowledge/security-asvs-coverage.md`.
- **Security tests** (Issues #1228, #1229, #1235, #1236, #1272, #1242, #1277). The security matrix gate fails when a test
  is missing. Generated specs cover the remaining denial and cross-organization cases. New tests cover leaked values,
  reservation atomicity, Stripe webhook signature checks and list limits. See `docs/knowledge/security-test-matrix.md` and
  `docs/knowledge/leak-canary-test.md`.
- **CI security scanning** (Issues #1246-#1255, #1074, #1320). CI runs gitleaks, dependency review, Semgrep (also in the
  local gate), actionlint, zizmor, OSV-Scanner, OpenSSF Scorecard, a mobile `npm audit`, a CycloneDX SBOM and weekly
  ZAP, Schemathesis and Nuclei scans. See `docs/knowledge/ci-security-workflows.md`.
- **Documentation** (Issues #1233, #1234, #1241, #1270, #1279, #1286, #1288, #1290, #1292, #1294, #1295, #1298, #1301,
  #1302, #1305). New pages cover validation limits, upload limits, field-level authorization and its out-of-scope
  controls, cryptography, backend credentials, external-service contracts, outbound communications, data classification,
  dependency controls and the logging inventory, and the OWASP ASVS 5.0 coverage table (`security-asvs-coverage.md`).
  Each page is under `docs/knowledge/`.

### Added
- **Opt-in email verification for self-registration** (Issue #1092). It is turned on with
  `x-generator.email-verification` and sends mail over SMTP (`nodemailer`). See `docs/knowledge/authentication.md`
  ("Self-registration").
- **Self-service password reset by email** (Issue #1282). It is available only when email verification is on. See
  `docs/knowledge/authentication.md`.
- **Registration domain allow-list** (Issue #1093). `siteConfig.auth.registrationAllowedDomains` limits self-registration
  to the listed email domains. See `docs/knowledge/authentication.md`.
- **`MFA_REQUIRED_ROLES`** (Issue #1281). Requires MFA enrolment for every user or for the named roles. See
  `docs/knowledge/authentication.md` ("Required MFA").
- **Request id in the audit log** (Issue #1306). Every audit row records `audit_log.request_id`. See
  `docs/knowledge/audit-log-append-only.md`.
- **Optional malware scan hook for uploads** (Issue #1279). Override `lib/upload-scan.ts` through `prj/`. See
  `docs/knowledge/upload-limits-and-malicious-file-handling.md`.
- **Security test helpers for hand-written code** (Refs #1258, #1260). New `expectDeniedFor`, `seedActorWithoutRole` and
  `seedActorFromOtherOrganization`, plus a security section in `CLAUDE.md` and `AGENTS.md`. See
  `docs/knowledge/security-test-helpers.md`.
- **`prj/package.extra.json`**. Adds consumer npm dependencies during `prj:sync`. See
  `docs/knowledge/prj-sync-package-extra.md`.

### Changed
- **Per-caller OpenAPI document** (Refs #1161). `GET /api/openapi.json` and the Swagger UI list only the entities the
  caller may read. See `docs/knowledge/generated-documentation-and-openapi-spec.md`.

### Fixed
- **Neon adapter** (follow-up to Issue #1213). `ensureSearchIndexes()` works with the Neon driver adapter again. See
  `docs/knowledge/raw-sql-policy.md`.
- **Settings password change** (Refs #1355, #1285). The form asks for the current password once and no longer drops a
  typed password silently.
- **List paging** (Refs #1381). The "Go to next page" and "Go to previous page" buttons on list pages work again.
- **CSP violation on list pages** (Refs #1382). List pages no longer report a `style-src-elem` CSP violation. See
  `docs/knowledge/content-security-policy.md`.
- **Flaky tests** (Refs #1346, Issue #1056). The mention-scope and dashboard widget editor specs no longer fail
  intermittently.

## [6.1.1] - 2026-11-03
### Security
- **The settings screen and the settings REST routes verify the current password when the password or the email address changes.** The generated settings Server Action now runs `confirmCredentialChange()` after the permission check and before the write, as the REST routes do: it applies the rate limit, checks the current password, and stores only the hash it returns. The edit form has a "Current password" field posted as `current_password`. A refusal comes back as a `VALIDATION` failure on that field. The REST routes (`PUT /api/setting/:id`, `PUT /api/setting/bulk`) ask for `current_password` when `email` differs from the stored address, ignoring case and padding. A save that changes neither needs no current password.

## [6.1.0] - 2026-10-30
### Security
- **Internal helper modules are no longer registered as callable server endpoints.** Several helper modules, in the generator templates and in hand-maintained `lib/` code, no longer start with the `'use server'` directive, and the read helpers of the generated getters, the audit-log getters, the associated-organization getters and the approval-request actions moved into `*_internal.ts` modules. The permission and organization checks stay in the `actions.ts` wrappers and the REST routes, which import the helpers as ordinary server code. A generator test lists every module that carries the directive and fails when one exports a function that is not an intended endpoint. An app picks this up on its next `generate-code`.
- **The generated invalidate handler stub is no longer a Server Action** (Issue #1223). `lib/<entity>/invalidate_handler.ts` no longer starts with `'use server'`. The stub is write-once: an app generated earlier must delete the `'use server'` line from its own copy. A generator test fails if a stub carries the directive. See `docs/knowledge/invalidate-no-handler-write-once-stub.md`.
- **The generated submit-for-approval action checks the caller's permission on the target record.** Before it starts the approval, the action reads the record (scoped to the caller's organizations, answering as for a missing record when it is out of scope) and requires the entity's `update` permission on it; when the schema disables edit it requires `create`, else `read`, the same choice the permission grant makes. A role that holds none of these can no longer submit.
- **Vulnerability reporting policy and hardened CI workflows.** Added `SECURITY.md` (private reporting through GitHub, scope, supported versions, response targets of 5 business days to acknowledge and 10 to give a first assessment). CodeQL moved from GitHub's default setup to `.github/workflows/codeql.yml` (advanced setup, `security-extended` suite, `develop` and `main`, plus a weekly run). `check:generated` and `check:handwritten-routes` now run in CI. Every action in `.github/workflows/` is pinned to a commit SHA and every workflow defaults to `permissions: contents: read`, enforced by `code_generator/tests/test_own_workflows_hardened.py`. See `docs/knowledge/ci-security-workflows.md`.
- **Preview database branch no longer copies production data** (Issue #1171). `scripts/vercel-setup.sh` creates the `staging` Neon branch with `init_source: schema-only` from the `production` branch, and stops with an error if the branch cannot be created. A `staging` branch created by an earlier version keeps its copied data until it is recreated by hand. A schema-only branch has the production tables but an empty `_prisma_migrations`, so create it before production is first migrated (as a first-time setup does), or baseline it with `prisma migrate resolve`. See `docs/knowledge/manual-ops.md`.
- **Stripe Checkout no longer defaults its return URL to localhost in production** (Issue #1179). `resolveCheckoutOrigin()` in the generated `lib/payment/checkout.ts` reads `NEXTAUTH_URL` (or `AUTH_URL`) and throws when neither is set and `NODE_ENV` is `production`; the localhost fallback remains outside production. Deployments using `x-payment` must set `NEXTAUTH_URL`. See `docs/knowledge/stripe-payment-integration.md`.
- **The domain allow-list checks Google's `hd` claim** (Issue #1183). With `siteConfig.auth.allowedDomains` set, a Google sign-in must carry an `hd` claim on the list instead of an email address on a listed domain, so a personal Google account with a corporate-looking address no longer passes. See `docs/knowledge/authentication.md`.
- **The mobile refresh-token lock is decided once, when the token is saved** (Issue #1184). The decision is stored beside the token and reused on every read, so enrolling or removing a device lock afterwards no longer logs the user out, and a failure of the device authentication API is logged instead of silently downgrading storage. See `docs/knowledge/mobile-app.md`.
- **Audit-log S3 retention has an upper bound** (Issue #1170). `AUDIT_LOG_S3_RETENTION_DAYS` above 3650 (10 years) is rejected with a clear message, because Object Lock COMPLIANCE retention cannot be shortened by anyone and a typo would be an irreversible storage-cost commitment. See `docs/knowledge/audit-log-append-only.md`.
- **Attachment storage addresses the Vercel Blob store explicitly** (Issue #1148). The store is resolved once and passed to every `put`, `get` and `del` call instead of being left to the SDK's resolution order, in which an OIDC connection outranks `BLOB_READ_WRITE_TOKEN`. The optional environment variable `ATTACHMENT_BLOB_READ_WRITE_TOKEN` wins when set, and also selects Vercel Blob. Projects that set only `BLOB_READ_WRITE_TOKEN` are unchanged. See `docs/knowledge/attachment-storage.md`.
- **The Stripe Checkout cancel page checks that the caller started the checkout** (Issue #1177). The `cancel_url` now carries a `token` (an HMAC of the payable id keyed by `AUTH_SECRET`), and `expirePendingCheckout(payableId, token)` expires the session and lets the page remove the record only when it matches; a bare `payable_id` does nothing. Starting a checkout fails when `AUTH_SECRET` is unset. The cancel page is a write-once file: an app generated earlier must pass `token` from `searchParams` to `expirePendingCheckout()`, otherwise cancelling falls back to the `checkout.session.expired` webhook. See `docs/knowledge/stripe-payment-integration.md`.
- **Stripe Checkout session creation carries an idempotency key** (Issue #1175). A client retry that races the original request gets the original session back instead of a second one for the same record. See `docs/knowledge/stripe-payment-integration.md`.
- **The attachment route answers 404 for every refused read** (Issue #1192). `GET /api/attachments/<id>` no longer answers 403 when the id is linked to a record the caller may not read, so the status does not reveal whether an id is linked. A caller who relied on the 403 now receives 404.
- **File uploads are rate limited per user** (Issue #1158). `POST /api/upload` spends a new `upload:file` bucket (30 uploads per user per 10 minutes, `RATE_LIMIT_UPLOAD_LIMIT` to override) and answers HTTP 429 with `Retry-After` when it is spent. See `docs/knowledge/api-idempotency-and-rate-limiting.md`.
- **An unreachable Redis reaches the limiter's failure path in seconds** (Issue #1176). The Redis client uses short connect/command timeouts and a single retry per command, each check is bounded by `RATE_LIMIT_REDIS_TIMEOUT_MS` (default 2000), and Redis is bypassed for `RATE_LIMIT_REDIS_COOLDOWN_MS` (default 5000) after a failure. It used to take about 80 seconds.
- **Rate limiting keeps working while Redis is failing** (Issue #1178). A failed check is answered by a per-process in-memory limiter with the same buckets instead of allowing the request unconditionally, so exhausting the Redis provider's command quota no longer disables limiting. Failures are still logged as `[rate-limit:fail_open]`. See `docs/knowledge/authentication.md`.
- **Rate-limit keys no longer trust client-supplied `X-Forwarded-For` entries** (Issue #1163). The per-IP buckets now key on the entry `TRUSTED_PROXY_HOPS` positions from the right of the header (default `1`) instead of the left-most one. Deployments with an extra trusted proxy in front of the platform edge set `TRUSTED_PROXY_HOPS=2`. See `docs/knowledge/authentication.md`.
- **Password sign-in no longer answers faster for an unknown or SSO-only account** (Issue #1165). Credentials sign-in and `POST /api/mobile/auth/token` run a bcrypt comparison against a throwaway hash when the account has no password hash.
- **One credential order for API callers** (Issue #1173). When a request carries several credentials, `X-API-Key` is resolved first, then `Authorization: Bearer`, then the session cookie, in `authenticate`, `resolveActorId` and `requireCaller` alike. `GET /api/notifications` now honours `X-API-Key`. A request sending both an `X-API-Key` and a mobile access token is now resolved as the API key (`authenticate` and `requireCaller` used to pick the token).
- **Mention and approval notifications follow the record's organization** (Issues #1189, #1190). A comment `@mention` notification, the mention picker's candidate list and the approval-request and approval-order notifications are scoped by the organization of the record they are about, not the organization of the person acting. A record without an organization (no `organization_id` column, or an empty value) scopes nothing, so a customer that does not use organizations is unaffected; a record with one reaches only that organization's members. `GET /api/mention/users` and the generated `searchMentionUserOptions()` take the record (`entity` and `id`) and read it again on the server; a record the caller cannot read yields no candidates. The generated test task `db:createMentionCandidateInSameOrg` is replaced by `db:createMentionCandidate`, which takes the record's `organizationId`. The generated `lib/mention/search.ts`, `recipients.ts` and `record_org.ts` are no longer tracked, and `record_org.ts` omits its unused imports when no entity has a mention record.
- **Sessions and tokens issued before an erasure stop working** (Issue #1061). `anonymizeUser()` now revokes the user's mobile sessions. The web session (`jwt()` callback), the mobile access token verification and `POST /api/mobile/auth/refresh` reject a user whose `anonymized_at` is set. Mobile access-token verification now makes one primary-key lookup of the user per request.
- **CSV import route checks the request Content-Type and rejects null bytes** (Issue #1107). `POST /api/<entity>/import` answers HTTP 415 (`UNSUPPORTED_MEDIA_TYPE`) unless the request is `application/json` or `text/plain`, and HTTP 400 (`INVALID_CSV`) when the CSV text contains a null byte. CSV files picked in the import modal are unaffected, whatever their file type. See `docs/knowledge/csv-import-request-checks.md`.
- **The settings REST route asks for the current password and an MFA code** (Issue #1188). `PUT /api/setting/:id` and `PUT /api/setting/bulk` now require `current_password` to change the password (the new password is sent in plain text and stored hashed) and `mfa_code`, a TOTP or recovery code, to set `mfa_enabled` to `false`, as the account settings page does. MFA can no longer be turned on through the route. A client that sent a pre-hashed `password` must send the plain password with `current_password`. Wrong current passwords spend a new `auth:password:confirm` bucket (10 per user per 5 minutes). See `docs/knowledge/authentication.md`.
- **Slow-query warning log no longer prints bound parameter values** (Issue #1172). It reports only the number of parameters.
- **Vercel env injection no longer gives Preview the Production secrets** (Issue #1182). `scripts/vercel-env.sh` injects `AUTH_SECRET`, `CRON_SECRET`, `REDIS_URL`, `BLOB_READ_WRITE_TOKEN` and `GOOGLE_CLIENT_SECRET` per target. Preview reads `<NAME>_STAGING`; `AUTH_SECRET_STAGING` and `CRON_SECRET_STAGING` are generated and saved like the Production ones, and the others are skipped for Preview (with a warning) when no `_STAGING` value is set or it equals the Production value. The Redis rate limiter also prefixes its keys with `RATE_LIMIT_KEY_PREFIX` (`production:` / `preview:` from the injection). **Existing deployments:** the next injection changes Preview's `AUTH_SECRET` and `CRON_SECRET` (Preview sessions end) and drops Preview's `REDIS_URL`, `BLOB_READ_WRITE_TOKEN` and `GOOGLE_CLIENT_SECRET` until the `_STAGING` values are set. See `.env.vercel.production.local.example`.
- **Vercel env injection keeps a restricted `audit_log` database role** (Issue #1174). Set `DATABASE_URL_APP_PROD` / `DATABASE_URL_APP_STAGING` in `.env.production.local` and the injection uses that URL as `DATABASE_URL`; without it, every run warns that it is setting the owner's URL. See `docs/knowledge/audit-log-append-only.md`.
- **Narrower bucket role and Public Access Prevention for the GCP attachment bucket** (Issues #1162, #1164). `scripts/gcp-setup.sh` grants `roles/storage.objectUser` instead of `roles/storage.objectAdmin`, creates the bucket with Public Access Prevention, and warns when an existing bucket lacks uniform bucket-level access or Public Access Prevention. A bucket set up earlier keeps its existing role until revoked by hand.
- **Audit-log OIDC docs recommend a subject-scoped Workload Identity binding** (Issue #1167). See `docs/knowledge/audit-log-append-only.md`.
- **Routes no longer forward raw exception text** (Issues #1154, #1166). `POST /api/auth/register` answers `{ error, code: "REGISTRATION_FAILED" }` on an unexpected failure and logs only the error class and code. The bulk routes, the CSV-import commit path, the Stripe webhook route and `anonymizeUser()` answer with a generic message for any error that is not the app's own typed error; the detail stays in the server log.

- **GCS attachments are streamed through the route** (Issue #1156). The Google Cloud Storage backend no longer redirects to a V4 signed URL that carried the decrypted original file name in its query string; the route streams the object and sets the name only in the `Content-Disposition` header, as the Vercel Blob and local backends do. Downloads of large files now pass through the application.
- **Deleting an owner record deletes its attachments** (Issue #1191). The delete service of a record that owns attachments through the `attachable` bridge now deletes the linked attachment rows in the delete transaction and removes their stored files after commit, instead of leaving unlinked attachments the uploader could still read. See `docs/knowledge/attachment-storage.md`.

### Added
- **Static check that tracked source does not import generated files** (Issue #1207). `npm run check:tracked-generated-imports` (`code_generator/check_tracked_generated_imports.py`) fails when a tracked `.ts`/`.tsx` file statically imports a git-ignored generated file, which resolves in a generated worktree but not in CI's clean-checkout Unit Tests job. It runs as part of `npm run test:pytest`. See `docs/knowledge/gate-tooling-guards.md`.
- **`AUDIT_LOG_S3_EXPECTED_BUCKET_OWNER` for S3 audit-log storage** (Issue #1169). When set to a 12-digit AWS account id, every S3 put and get sends it as `ExpectedBucketOwner`, so a request cannot land in a same-named bucket owned by another account. Optional; unset keeps the previous behaviour. See `docs/knowledge/audit-log-append-only.md`.
- **`VersionHistory` can drop its New version button.** `props: {showNewVersionLink: false}` on the identity's `VersionHistory` entry in `x-custom-components` hides the button, for an identity whose own component starts new versions. On by default. See `docs/knowledge/schema-yaml-configuration.md`.
- **Static check for hand-written API routes** (Issue #1122). `npm run check:handwritten-routes` (`code_generator/check_handwritten_routes.py`) scans `app/api/**/route.ts` files the generator did not write and flags one that writes without a permission-check call or without a rate-limiter call. Exemptions live in `code_generator/check_handwritten_routes_allowlist.yaml` with a required reason. See `docs/knowledge/multi-tenancy-and-permissions.md`.

### Changed
- **Authentication docs no longer say `/api/auth/*` rate limiting is missing** (Issue #1180). The out-of-scope list dropped the stale line; the rate limiting is described in `docs/knowledge/authentication.md`.
- **The OpenAPI document marks write-only fields `writeOnly: true`** (Issue #1159). `password`, `api_key` and the other upsert-only credential fields carry `writeOnly: true` in the record schema and the request schemas, so a generated client does not expect them in a response.
- **REST update leaves omitted write-only fields unchanged** (Issue #1155). `PUT /api/<entity>/:id` (and the bulk update route) used to clear a write-only field such as `password` or `api_key` when the request body left it out. An omitted or empty value now keeps the stored value, as the Server Action path already did. See `docs/knowledge/code-generation-custom-extensions.md`.
- **Vitest transform cache is kept per generated/stub state** (Issue #1185). The dashboard aggregate tests could fail with a `TypeError` after `generate-code` when an earlier run had cached the stub-resolved `./catalog`. `vitest.config.ts` now stores the cache in a directory named after whether the generated dashboard files exist, so a cache never outlives that state.
- **"Compare with current version" looks like a button.** On a draft version's approval section the link is now a filled neutral button (theme grey), quieter than Submit, instead of plain text.
- **Entity-level `required:` is validated for to-one relations** (Issue #1083). Naming a many-to-one or one-to-one relation whose foreign key is nullable (or has no foreign key on the model) is now a build error, since Prisma does not require it. Naming one whose foreign key is NOT NULL prints a warning that the entry is redundant. Array relations are unchanged.
- **Shared list components no longer default `primaryField` to `'name'`** (Issue #837). `DataGridClient`, `CardListClient` and `ResponsiveListClient` take the primary column only from the caller; when omitted, the table has no link column and the card title is the record id. Generated list pages already pass the declared primary column, and the parent-embedded bridge grid now passes the child's own primary column (none when the child declares none). A hand-written caller that relied on the default must pass `primaryField`.

### Fixed
- **A second e2e gate run in the same checkout no longer destroys a running one** (Issue #1199). `test:child-datagrid-e2e-gate`, `test:list-child-e2e-gate`, `test:comment-rest-e2e-gate`, `test:scheduled-task-e2e-gate` and `test:version-of-e2e-gate` take a per-checkout `flock` (`scripts/gate_run_lock.sh`) before their startup teardown and refuse to start while another run holds it. See `docs/knowledge/gate-tooling-guards.md`.
- **`ensureSearchIndexes()` no longer fails on every cold start when the app connects as a restricted (non-owner) role** (Issue #1213). The generated `lib/db-init.ts` reads the existing index names from `pg_indexes` first and issues `CREATE INDEX CONCURRENTLY` only for the missing ones, so with every index present it runs no DDL and logs nothing, whichever role it runs as (PostgreSQL checks table ownership before it evaluates `IF NOT EXISTS`). A missing index the role may not create is reported in one warning that names it and points at `scripts/create-gin-indexes.sql` (run as the table owner); the remaining missing indexes are still attempted. With a restricted role, run that script as the owner after the switch and after any deploy that adds a searchable field. See `docs/knowledge/audit-log-append-only.md`.
- **Generated specs expect the seeded label of a second FK to the same target when its key is a string** (follow-up to Issue #851). The populate helper gives the second same-target FK's dependency row a suffixed string key (for example `Test Agent Code A 2`), but the generated view-page check still expected the unsuffixed label, so the Create examples of such an entity failed. The expected label now follows the key the helper seeded.
- **GCP deploy reads the attachment bucket under the name the storage code uses** (Issue #1160). `scripts/gcp-deploy.sh` now maps the `app-gcs-bucket-name` secret to `GCS_BUCKET_NAME` (it set `GCS_BUCKET`, which nothing read, so uploads silently went to local disk). Re-run the deploy script to update an existing service. Attachment storage also throws on Cloud Run or Vercel when no backend is configured, instead of falling back to local disk; set `ATTACHMENT_LOCAL_DIR` to opt in to a persistent local path. See `docs/knowledge/attachment-storage.md`.
- **Vercel Blob is selected by `BLOB_STORE_ID` as well as the read-write token** (Issue #1168), so a project using OIDC only no longer falls through to local disk.

## [6.0.1] - 2026-10-26
### Security
- **Audit log actor relation.** Audit log entries no longer carry unrelated user fields in their actor relation.
- **Foreign-key writes.** A foreign-key write now requires the referenced row to be in the caller's organization and readable by the caller.

## [6.0.0] - 2026-10-25
### Breaking changes
- **Existing applications migrate stored files once.** An application that already holds attachments runs a one-time migration of its stored files and adds the two attachment columns `uploader_id` and `uploader_organization_id`. The steps are in `docs/knowledge/attachment-storage.md`.
- **URL columns take a pasted URL only.** Columns declared with `x-uri-kind: file`, and the default image kind, accept a URL typed or pasted by the user; they no longer upload a file.
- **Routes removed.** `/api/uploads`, `/uploads` and `/api/gcs` no longer exist, and the attach API takes attachment ids only.
- **Earlier attachment URLs.** URLs issued before this version stay valid until the old stored objects are deleted during the migration.

### Security
- **Attachments are stored under random keys and delivered only through an authorized route.** Files are saved in private storage (a private Vercel Blob store, a private GCS bucket, or `.uploads/` outside `public/`) under a random UUID key with no extension, original file name or timestamp. `GET /api/attachments/<id>` is the only way to read one: it applies the owning record's read permission and organization scope (a record of another organization answers `404`), and an upload that is not attached yet can be read only by the user who uploaded it. The stored file name is delivered as the decrypted `Content-Disposition` name. `/api/uploads/...`, `/uploads/...` and `/api/gcs/...` are removed, as are the Next.js `/uploads` rewrite and the Blob `remotePatterns` entry. See `docs/knowledge/attachment-storage.md`.
- **Attaching a file takes an attachment id, not a path.** `POST /api/upload` creates the attachment record and answers `{ id, name }`; `setAttachmentsForBridge`, the direct-attachment fields and `PUT /api/<entity>/<id>/attachments` accept ids only, and only the user who uploaded an unattached upload can attach it (the write check of a direct-attachment field enforces the same). `POST /api/attachment/direct` takes `{ id, type }`.
- **Attachment encryption wording.** The README states that attachment file names are encrypted in the database and that file contents are not encrypted by the application.
- **Upload type check no longer trusts the client-declared Content-Type** (Issue #1097). `POST /api/upload` (GCS and Vercel Blob routes) now requires the declared MIME type AND the file name's extension to be on allow-lists, and stores the Content-Type derived from the extension. The lists default to the previous 13 types plus their 13 extensions and can be narrowed with `UPLOAD_ALLOWED_MIME_TYPES` / `UPLOAD_ALLOWED_EXTENSIONS`. A file with no extension, or an extension outside the list, is now rejected.
- **Consumer `ci.yml` actions pinned to commit SHAs** (Issue #1099). `docs/consumer-commands/ci.yml` references each GitHub Action by full commit SHA with a version comment instead of a mutable tag. Each consumer's next submodule pointer bump must also copy the updated file into its `.github/workflows/ci.yml`, or its `Verify ci.yml` job fails.
- **Rate limits.** `POST /api/auth/register` is limited to 5 requests per IP per 10 minutes (`auth:register`). The MFA attempt budget (`auth:mfa:challenge`, 10 per user per 5 minutes) is now enforced inside `verifyMfaCode`, so the mobile token route (`POST /api/mobile/auth/token`) shares it with web sign-in; the web limit itself is unchanged. `authenticateApiKey` counts failed lookups in a new `auth:apikey` bucket (10 per presented key per minute, keyed by a hash of the key); valid keys are never throttled. A spent budget answers `429` with `Retry-After`.
- **Env file permissions.** The deploy scripts set `.env.production.local` to mode `0600`.

### Added
- **Orphan upload cleanup.** The reserved `x-scheduled-tasks` id `attachment_orphan_cleanup` deletes uploads that were never attached (record and stored object) after 24 hours; the generated handler is `deleteOrphanAttachments` in `lib/attachment/orphan_cleanup.ts`.
- **`attachment.uploader_id` and `attachment.uploader_organization_id`.** The `attachment` model records who uploaded a file; `generate-code` fails with the lines to add when they are missing. A consumer writes the migration when it deploys.
- **Generator test that every `/api/` route authenticates** (Issue #1132). `code_generator/tests/test_api_route_authentication_enumeration.py` enumerates every route template and hand-written `app/api/**/route.ts` and fails if one has no authentication call and is not listed with the alternate credential it checks. See `docs/knowledge/authentication.md`.

### Changed
- **URL fields take a URL.** `ImageUpload` (a `format: uri` field without `x-uri-kind`, or `x-uri-kind: image`) and the URL mode of `SingleAttachmentUpload` (`x-uri-kind: file`) no longer upload a file; their value is a URL typed or pasted by the user. A column that declares `x-uri-kind: file` is a paste-a-URL field too (a URL text input, and a download link on the view page). A file that needs uploading is stored through a direct-attachment field (`x-relationship: { target: attachment, type: direct }`), which references an attachment row. This is a default-behavior change for schemas that used a `format: uri` column to hold an uploaded file.
- **Upload, attach and read API shapes.** `POST /api/upload` answers `{ id, name }` (no `url`). The REST detail of a record embeds each attachment with `path: "/api/attachments/<id>"`. The mobile screens fetch images with the access token and open a file by fetching it with the token (Web build). Applications that already hold attachments migrate their stored files once; the steps are in `docs/knowledge/attachment-storage.md`. URLs of files stored before this version keep working until their old objects are deleted in that migration; deleting the old objects is what ends them.
- **Mobile: URL columns with `x-uri-kind: image` or `file` keep the native screens** (Issue #860). The generated mobile app draws such a column as a plain URL text input, in forms and in editable child rows, and no longer leaves the entity on the placeholder screen. Web behavior is unchanged.
- **`VersionHistory` messages generated for every `x-version-of` identity** (Issue #1088). The `VersionHistory` section of `messages/*.json` was skipped when the identity declared its own `x-custom-components`, so the version screens failed with `MISSING_MESSAGE: VersionHistory`.

### Fixed
- **Generated test data for two FKs to one target no longer collapses onto one row, or onto the wrong parent** (Issue #851). A main and a source FK to the same target (for example `step_placement_id` and `source_step_placement_id`) resolved to a single dependency row, so the generated create example filled both with the same record, and the rows the edit example selected sat under a different parent than the record being edited. Dependency rows of such a pair now get distinct find-or-create keys (the first FK the highest), the spec expects the labels of the rows the helper created, and an optional source-side FK is created under the iteration's own parent and returned on the record as `sourceDeps`. Entities without such a pair generate the same files as before.
- **Self-referencing DataGrid child honors `x-parent-fk`** (Issue #1068). When a DataGrid child is the same model as its parent, only the FK named by the recorded `x-parent-fk` is the structural parent link; a second many-to-one FK to the same model stays an ordinary editable relation. Without a recorded `x-parent-fk` (and for `list`/`comments` children) every self FK is still treated as a parent link.
- **`prj:sync` no longer lets the generator's `grant-all-permissions.test.ts` run against a consumer's replacement script** (Issue #1070). When `prj/` replaces `scripts/grant-all-permissions.ts` without shipping its own test, the sync lists the generator test in `.prj-sync-excluded-tests.json` and `vitest.config.ts` skips it; the list is rewritten on every sync. See `docs/knowledge/prj-sync-overridden-script-tests.md`.
- **CodeQL alerts #27, #28 and #29 resolved** (Issues #1135, #1136, #1137). `EditableListWrapper`, `OrderedEditableListWrapper` and `ListWrapper` render a stored file URL as a link or image only when `lib/_safe_url.ts` accepts it (absolute `http(s)` or a root-relative path; protocol-relative `//host` values are no longer accepted). Recovery codes are drawn with `crypto.randomInt` instead of a modulo on random bytes, so each character is equally likely; the code format (8 characters from the same alphabet, shown as `abcd-efgh`) is unchanged.
- **Four documents describe current behavior** (Issue #1130). The default for a model with no permission rows is deny, not grant (`multi-tenancy-and-permissions.md`); the README audit log section says only entities with `x-audit: true` are recorded (`README.md`, `README_ja.md`); `permission-e2e-test-design.md` notes the export and import routes accept an API key as well as a session; `review-tenancy` and `review-security` are written around the `organization_id` boundary that generated code enforces.
- **`package.json` version matches the release** (Issue #1131). `version` in `package.json` and `package-lock.json` matches the release, and `AGENTS.md` lists the version bump as part of cutting a release.
- **`anonymizeUser()` scrub fits each column, and a failed erasure is reported** (Issue #1060). A `user` property with `x-pii: none` is left untouched instead of being scrubbed. The scrub value follows the column type and nullability from the Prisma `user` model, and generation fails with a message naming the column when no value fits. The generated invalidate server action throws, and the invalidate REST route answers HTTP 500, when the handler returns `success: false`; a handler that returns nothing is unaffected.
- **`check:generated` accepts the scheduled-task advisory lock.** Every consumer entity that declares `x-scheduled-task` failed `npm run check:generated` on the `pg_advisory_xact_lock` statement in `lib/<entity>/service_scheduled.ts`. `check_generated_allowlist.yaml` entries can now use `path_glob` (`*` matches one path segment) in place of `path`; one entry covers that statement only. A new pytest renders the real scheduled-task templates and runs the checker with the real allowlist, so the default schema's lack of a scheduled task no longer hides this class of failure.
- `npm run check:generated` now scans the scheduled-task service files and `lib/audit-log-ops/jobs.ts`, which it previously skipped.
- **Concurrent double-refresh Cypress example no longer depends on request timing.** The example in `cypress/e2e/api/mobile_auth.cy.ts` now retries with a fresh login until the two requests truly overlap, and fails if none does within a bounded number of rounds; a vitest example covers the revoking and non-revoking branches of the refresh route, whose docstring now matches its behaviour. No change to the route's behaviour.

## [5.0.3] - 2026-10-24
### Security
- **Dependency advisories cleared.** An `overrides` entry moves the `zod` nested under `@vercel/cli-config` (reached through `@vercel/blob`) to `^4.6.6`, which fixes GHSA-mrhx-c7xc-m3w5 (high, memory exhaustion on oversized constrained collections); the lockfile also picks up the patched `undici` and `fast-uri`. `npm audit --omit=dev --audit-level=high` reports no vulnerabilities.

### Changed
- Dependabot ignores TypeScript major version updates (both npm entries in `.github/dependabot.yml`) until typescript-eslint supports TypeScript 7.

## [5.0.2] - 2026-10-23
### Changed
- Simplify descriptions in changelog and readme

## [5.0.1] - 2026-10-23
### Security
Five authorization and input-validation gaps in generated code are fixed. Three of them (bulk routes, uploads, approval) have been present since 1.0 and two (split, invalidate) since 3.0.0, all through 5.0.0.
- **Bulk update and delete routes** now enforce organization scoping and the entity's record-level permission, as the single-record routes do.
- **Split action routes** now enforce organization scoping and the entity's record-level permission, as the single-record routes do.
- **The invalidate action** (`POST /api/{entity}/{id}/actions/invalidate` and the `invalidate<Entity>` Server Action) now resolves the `delete` permission against the record and restricts organization-scoped entities to the caller's organizations, matching `DELETE /api/{entity}/{id}`. A caller must hold the right grant; a record outside the caller's organizations returns 404.
- **The upload route** (`POST /api/upload`) no longer uses the client-supplied filename as a path; the stored name is the last path segment and the final path must resolve inside `public/uploads/`. The GCS variant sanitises the name the same way.
- **Approve and reject** now require the approver to belong to the organization of the target record, in the REST routes and the Server Actions. Role-based permission is unchanged.

## [5.0.0] - 2026-10-22
### Added
- **Generated Expo mobile app (opt-in)** (Issues #140, #915). With `x-generator.mobile.enabled: true` (default `false`, validated)
  `generate-code` renders an Expo SDK 58 Router project into `mobile/`: footer navigation from `x-nav`, native list, detail, form
  and delete screens with relation pickers, child collections, attachments, comments and reactions, approval and split actions,
  `x-create-inline`, payment checkout, a scheduled-task screen, read-only audit-log screens, and insertion points for hand-written
  components (`x-custom-components`, `x-custom-component`). Entities it cannot draw keep a placeholder and are listed in
  `mobile/MOBILE_ENTITIES.md`; run `npm run cleanup` after switching the key off. See `docs/knowledge/mobile-app.md`.
- **Mobile sign-in and token access** (Issues #883, #926, #1010). `POST /api/mobile/auth/token`, `/refresh` (rotating, with reuse
  detection), `DELETE` and `/api/mobile/auth/sessions` use the new `mobile_session` table. Generated routes call `authenticate()`
  and accept a mobile access token or an API key; so do CSV export and import, `GET /api/openapi.json`, `POST /api/upload`,
  `GET /api/mobile/nav` and `GET /api/mobile/permissions`. See `docs/knowledge/mobile-app.md` and
  `docs/knowledge/multi-tenancy-and-permissions.md`.
- **REST routes for clients that cannot call Server Actions** (Issues #852, #885, #887, #931, #949). `GET /api/{entity}/options`
  (relation pickers), comment writes and `GET /api/mention/users`, `GET /api/scheduled-task-runs` with the rerun, resolve and skip
  actions, `PUT /api/<entity>/<id>/attachments` and `POST /api/attachment/direct`. They run the web actions as the authenticated
  caller, so permission and organization checks are unchanged; reservation routes answer `{ error, code: 'CAPACITY' }` or
  `RESERVATION_LOCKED` (HTTP 409). See `docs/knowledge/relation-picker-rest-route.md`,
  `docs/knowledge/comment-and-mention-rest-routes.md` and `docs/knowledge/scheduled-task-operations.md`.
- **Mobile build and test tooling** (Issues #985, #987, #994). `npm run test:e2e:mobile:pw` runs the Playwright modes through
  `scripts/run_mobile_entity_playwright.sh` (gate step and `mobile-playwright` CI job; the bare invocation needs
  `MOBILE_PW_PRECONDITIONS_READY=1`), and `scripts/run_mobile_native_e2e.sh` runs the generated Maestro flows, exiting with
  status 3 when a prerequisite is missing. See `docs/knowledge/mobile-app.md` and `docs/knowledge/mobile-executable.md`.
- **`x-version-of`: identity and version entities with approval-backed history** (Issues #946, #953, #968, #1042, #1049).
  Declared on an `x-approval` version entity, it assigns the version number at approval, allows one open draft per
  identity, keeps `current_version_id`, and keeps a terminally rejected version as a closed record. The identity gets a
  Version history section with a two-version diff and a **New version** button, a prefilled `/<version>/new` screen, and a
  tombstone (an identity with an approved version cannot be deleted; `x-generate.invalidate` needs `invalidated_at DateTime?`).
  Generated test dependencies skip the optional FK that closes a required cycle. Covered by `test:version-of-e2e-gate` and its CI job. See `docs/knowledge/schema-yaml-configuration.md` section 7.8.
- **`x-exclusive-parents`: a child owned by exactly one of several parents** (Issues #811, #814). Declared on the child, it hides
  the other parents' FK columns in the embedded DataGrid and rejects, on every write path, a save with no owner or more than one
  (`Errors.exclusiveParentsMissing`, `exclusiveParentsInvalid`). Generated tests write exactly one owner. See
  `docs/knowledge/schema-yaml-configuration.md` section 7.7.
- **`x-create-inline`: create the referenced record from a foreign-key field** (Issue #846). A many-to-one field that declares
  it offers *Create new* in its autocomplete, which opens the target's own form in a dialog and selects the saved record.
  Validation rejects unsupported targets (`x-approval`, `x-payment`, `x-self-only`, `x-internal`) and nesting. See
  `docs/knowledge/create-fk-record-in-place.md`.
- **"Save and continue editing" button on generated forms** (Issue #832). It saves and stays on the record (a create moves from
  `/new` to `/edit/[id]`); it is not generated for `x-generate.edit: false`, `x-payment` or approval-lockable entities. See
  `docs/knowledge/save-and-continue-editing.md`.
- **List search box, multi-column sort and multi-field filter** (Issues #898, #899, #967, #1051). One panel
  (`components/_standard/ListQueryPanel.tsx`, `lib/_list_query.ts`) serves the Web grid, the Web cards and the Expo list; internal
  bridge foreign keys are not offered. The new column-level `x-trigram-filter` adds or removes a column from the search box of an
  entity that is a cross-entity search target. See `docs/knowledge/list-search-panel.md` and
  `docs/knowledge/list-panel-trigram-filter.md`.
- **Generated OpenAPI 3.1 document and Swagger UI** (Issues #707, #762, #768, #769). `docs/generated/openapi.json` describes
  every `api: true` entity (parameters, request bodies, real error responses, `readOnly` base fields, export and import).
  `GET /api/openapi.json` serves it to API-key or session callers in every environment; `/swagger` exists only when
  `SWAGGER_UI_ENABLED=true` and must never be set on Production. Generated entity docs gain a Constraints section. See
  `docs/knowledge/generated-documentation-and-openapi-spec.md`.
- **Row-level `GET /api/{entity}/[id]/capabilities`** (Issue #707). It answers which operations, writes and transitions are legal
  for one row and caller, and lists `approval.current_round_request_ids` and `approval.actionable_request_ids`. See
  `docs/knowledge/generated-documentation-and-openapi-spec.md`.
- **`Idempotency-Key`, rate limits and API key expiry** (Issues #707, #717). A create `POST` with an `Idempotency-Key` replays
  the original result (new `idempotency_key` table, one-day retention; a different body is a 409). API-key routes enforce
  per-caller limits of 300/min read and 60/min write (`RATE_LIMIT_API_READ_LIMIT`, `RATE_LIMIT_API_WRITE_LIMIT`). The nullable
  `user.api_key_expires_at` makes an expired key answer `401 API key expired.`. See `docs/knowledge/api-idempotency-and-rate-limiting.md`
  and `docs/knowledge/api-key-expiry.md`.
- **Scheduled tasks on GCP** (Issues #712, #1008, #1029, #1036). `scripts/gcp-task-runner.sh` provisions a Cloud Run Job and a
  Cloud Scheduler job that run `task:run-all` nightly (`DRY_RUN=true` previews; `TASK_RUNNER_BUCKET_ROLES` grants bucket roles),
  and `scripts/gcp-task-runner-teardown.sh` deletes what it created (`DELETE_IMAGES`, `DELETE_AUDIT_LOG_BUCKET=true`). The
  `Dockerfile` has a `task-runner` stage that skips the Next.js build (`TASK_RUNNER_DOCKER_TARGET=builder` restores the old
  image), and `generate-code` writes it with `.dockerignore` for any schema that declares a scheduled task, whatever
  `x-cloud.provider` is. See `docs/knowledge/gcp-task-runner-operations.md` and `docs/knowledge/scheduled-task-operations.md`.
- **Hand-written hooks for generated tests and validation** (Issues #817, #819). Every `test: true` entity gets a write-once
  `cypress/support/<entity>/helper_custom.ts` with `dependencyValues(key, defaults)` (kept at
  `prj/cypress/support/<entity>/helper_custom.ts`), an `AppError` takes `messageKey` and `messageArgs` so a hand-written rule
  shows a translated message from the consumer's `ValidationMessages` namespace, and `x-custom-component` (target `upsert`) also works on a
  child array property. See `docs/knowledge/code-generation-custom-extensions.md`.
- **`scripts/check-migrations-match-schema.sh`** (migration check). It runs `prisma migrate deploy` and `prisma migrate diff` against
  `prisma/schema.prisma` on an empty local scratch database and prints the missing SQL; run it when preparing a `develop` merge or
  a deployment. See `docs/knowledge/migration-schema-check.md`.
- **`x-state-machines` diagram check** (Issue #715). `generate-code` fails and names the missing value and the diagram file when a
  governed enum field has a value the diagram never mentions; a `null` member is ignored.
- **Documentation**: `docs/knowledge/dashboard-guide.md` (Issue #909), `docs/knowledge/x-autocomplete-context.md`,
  `docs/knowledge/vercel-demo-login-phishing-warning.md` (Issue #724), the restricted-role steps in
  `docs/knowledge/audit-log-append-only.md`, and `docs/knowledge/scheduled-task-operations.md`.

### Changed
- **Schema authoring is stricter and `properties:` holds columns and relations** (Issues #837, #880, #1065, #1066). The
  entity-level `fields:` key is removed: columns, relation objects and arrays are entries of `properties:`, and a proxy view is
  written `x-view-of: <model>`; `code_generator/migrate_fields_into_properties.py` rewrites an existing schema. Entity-level
  `required:` lists relation embeds only (naming a Prisma column is a build error; use `_required: true`). An entity with a list
  page must declare an `x-display.table` column with `primary: true`. `x-autocomplete-context` is rejected on a plain text,
  number, decimal or `format: uri` field and on a one-to-one FK. See `docs/knowledge/schema-yaml-configuration.md`.
- **Scheduled tasks are enforced at run time** (Issues #712, #713, #774, #1037). `depends_on` is validated and enforced by a
  generated run guard backed by the `scheduled_task_run` table (consumers write the migration), `npm run task:run` and
  `task:run-all` run tasks in order, `interval` is optional, and `/scheduled_task_run` lets the `ScheduledTaskRunner` role rerun,
  resolve or skip. The business date comes from `app_setting` (`getBusinessContext()` in `lib/business-date.ts`; `businessDateOf()`
  is async), and `app_setting.business_date` is optional (existing databases run `scripts/migrations/06_app_setting_business_date_optional.sql`).
  See `docs/knowledge/scheduled-task-operations.md`.
- **`app_setting.timezone` is a native `Timezone` enum** (Issue #921). Existing rows run `scripts/migrations/04_app_setting_timezone_enum.sql`
  once (`bash scripts/check_timezone_migration.sh` checks it); the IANA spelling lives in `lib/_timezone.ts`. See `docs/knowledge/timezone-handling.md`.
- **Dashboard** (Issues #904-#913). The widget editor chooses the data source and group-by and series fields from lists, widgets
  that cannot be drawn say why (`POST /api/dashboard/aggregate` answers 400 with `{ error, code, setting, params }`), text is
  translated, and `dashboard_widget.timezone` buckets date-time fields (existing data runs `scripts/migrations/05_dashboard_widget_timezone.sql`
  after 04). `group_by_bucket` is now `day`, `week`, `month`, `quarter` or `year`; the integers `0`-`4` are removed. See
  `docs/knowledge/dashboard-guide.md` and `docs/knowledge/timezone-handling.md`.
- **`audit_log` is append-only with tamper detection, and personal data handling is tightened** (Issues #935, #945, #952, #991,
  #1062). A Prisma guard and a database trigger reject updates and deletes, the table is partitioned by month, `npm run audit-log:digest` chains
  daily digests into GCS or S3 write-once storage (opt-in `x-generator.audit-log-storage.enabled`), auth code no longer writes email
  addresses, and `anonymizeUser()` erases the person's related records and keeps the first erasure time. `x-pii` changes
  generated code only on `user`; `x-retention` and `x-gdpr-mode` do not affect generated files. Consumers add the SQL to their
  migrations and re-run `audit_log_append_only.sql` and `audit_log_app_role.sql` on existing databases (the role can create partitions). See `docs/knowledge/audit-log-append-only.md`, `docs/knowledge/x-pii.md` and `docs/knowledge/x-gdpr-mode.md`.
- **`x-payment` creates a provisional record that Stripe Checkout confirms or removes** (Issues #775, #776, #786, #788, #789).
  A `pending` row in the generated `payable` table (consumers write the migration) is marked `paid` by the webhook or by the
  success page, and removed when the session expires; the API answers `{ "record", "checkoutUrl" }`. The Stripe Price is a required
  `stripe_price_id`, specs pass without Stripe keys (`PAYMENT_FAKE_STRIPE=1`), and the success and cancel pages are write-once.
  See `docs/knowledge/stripe-payment-integration.md`.
- **Built-in administration entities share one `administration` sidebar group**. `user`, `role`, `permission`, `organization`,
  `approval_flow`, `dashboard`, `app_setting` and Audit Log sit under one heading declared with `x-nav` and `x-nav-groups`; run
  `npm run cleanup` before `generate-code` to pick it up in an existing app.
- **Relation pickers and related lists** (Issues #1013, #1015, #1050, #1075). Rows of a related list link to their record, an
  autocomplete `labelField` may go two hops (`test_case_version.title`), and `x-entity-select` also offers `audit_log` with
  dictionary words. See `docs/knowledge/schema-yaml-configuration.md` (7.5), `docs/knowledge/label-field-search-semantics.md`
  and `docs/knowledge/entity-select-options.md`.
- **DataGrid date and date-time columns use MUI pickers and the app locale** (Issues #764, #765). The list filter and the
  embedded child grid cells use `DatePicker` / `DateTimePicker`, and the theme follows `en` / `ja`. See `docs/knowledge/i18n-locale-routing.md`.
- **Query performance and indexing** (Issues #726, `docs/knowledge/performance-improvements.md`). `getModelPermissions` issues one
  `permission.findMany` per request and user, embedded relations use `relationLoadStrategy: 'join'`, and a column in
  `x-display.table` or `x-filter-values` needs an `@@index` unless it is an enum or boolean. See `docs/knowledge/prisma-schema-conventions.md`.
- **`prj:sync` removes the old copy of a renamed or deleted file** (Issue #619), and **`vercel-setup.sh` sets the project Function
  Region** (Issue #589) from the first `regions` entry of `vercel.json`. See `docs/knowledge/prj-sync-stale-file-removal.md`.
- **Generated entity screens call framework-neutral UI hooks.** `use_entity_form.ts`, `use_entity_capabilities.ts` and
  `use_entity_approval_actions.ts` hold the logic the Web and Expo screens share; Web behavior is unchanged. See
  `docs/knowledge/shared-ui-hooks.md`.
- **The Cypress helper `grantAllEntityPermissions` grants what the real seed grants** (Issue #848), and the gate documents name
  `npm run db:generate` as a prerequisite of the vitest step (Issue #1006). See `docs/knowledge/grant-all-permissions-x-generate-gate.md`.

### Removed
- **The standalone Checkout Session route `app/api/payment/checkout/route.ts` for `x-payment`** (Issue #785) is no longer
  generated: any signed-in user could POST an arbitrary `price_id` to it. Nothing generated called it. An app generated earlier
  keeps its copy unless `npm run cleanup` removes it (only when unedited); delete it by hand if the app does not use it.

### Fixed
- **List filter and sort crashed or ignored columns by type** (Issues #753, #756). Relation, enum, date, time, boolean and decimal
  columns, and a non-numeric decimal value, now filter and sort per column kind with the MUI operator, with regression tests. See
  `docs/knowledge/list-filter-sort-typed-columns.md` and `docs/knowledge/list-filter-sort-column-type-dispatch.md`.
- **Database connections, transactions and search indexes** (Issues #725, #747). `P2028` no longer returns 422 or fails list
  pagination and cross-entity search (no `$transaction` wrapper; `P2034` and `P2037` map to 409, `P2025` to 404), `lib/prisma.ts`
  caches one client in every environment, and the trigram and full-text indexes of cross-entity search are created at cold start
  in the `COALESCE` form the query uses. See `docs/knowledge/search.md` and `docs/knowledge/p2028-capacity-misclassification-fix.md`.
- **Generated writes and permissions** (Issues #500, #777, #787, #790, #890, #924, #958). A REST update that omitted a relation
  or child list no longer clears it, bulk routes reject read-only fields like the single routes, comment Server Actions check
  `update` permission and organization scope, `setAttachmentsForBridge` accepts only the record's own attachments, date values
  are validated (a `VALIDATION` error, not a 500), Approve, Reject and Withdraw wait for the request, `delete{Entity}()` skips
  rows already gone, and the `x-reservation` item detail shows the allocated FK once.
- **Dashboard aggregate checks read permission and row scope on both entry points** (Issue #910). The `aggregateForWidget` Server
  Action requires `read`, and every query is limited to the rows the user can list. See `docs/knowledge/schema-yaml-configuration.md` section 10.
- **One-to-many list children** (Issues #800-#802, #804, #805, #807). A child that already has a parent is no longer moved to
  another parent (the picker offers children without a parent, and the service rejects others), the second FK to the parent's
  model is kept in fetched data, a nullable date starts empty, and the form props of a shared target are kept.
- **Generated code, specs and test helpers** (Issues #578, #813, #835, #841, #842, #965, #1026, #1031, #1044, #1046, #997). Flattened
  one-to-one writes use `actorId`, `form_validation.ts` compiles and the API spec holds for an entity with no required field, delete
  and numeric populate examples hold, the autocomplete search matches an integer label segment, the Mobile Web card list hides delete controls when `x-generate.delete` is
  `false` (Issue #578), the Cypress helpers `selectAutocomplete` and `getDataGridCell` handle long labels and wide grids, and per-entity search and
  resubmit examples are skipped or adjusted where the grant or a read-only field makes them invalid.
- **Generator tooling** (Issues #618, #646, #786, #799, #582). `--prune-orphans` removes the pages, API routes and specs of a
  removed entity, `prj:sync` stops silently dropping generator-side Prisma models and fields, the nav group resolves non-schema
  entries, a virtual column resolver stub is announced under `ACTION REQUIRED`, and dev-tooling advisories are cleared where a fix exists. See
  `docs/knowledge/cleanup.md` and `docs/knowledge/prj-sync-schema-drop-guard.md`.
- **Gate and CI** (Issues #580, #605, #882). The UI Cypress step runs `cypress/e2e/auth/**`, a docs-only push no longer cancels the
  E2E run of a preceding code push (a consumer's `Verify ci.yml` fails after a bump until its `ci.yml` is copied from
  `docs/consumer-commands/ci.yml`), and `npm run test:flows` runs on a disposable copy. See `docs/knowledge/flows-tests.md`.
- **Raw SQL and GCP deployment** (Issues #685, #683, #686, #737). Remaining `$executeRawUnsafe` calls without a runtime value use
  the tagged form and `check_generated.py` now flags a repeat. `scripts/gcp-env.sh` falls back to the Neon URLs that
  `vercel-setup.sh` wrote, warns on an ambient `gcloud` project, and `gcp-deploy.sh` prints a `/en/login` link. See `docs/knowledge/raw-sql-policy.md`.
- **`code-generation-custom-extensions.md` no longer shows `target: [new, ...]` for `x-custom-components`.** The generator reads only
  `list`, `view` and `edit`, and an `edit` component also shows on `/new`.

## [4.1.0] - 2026-09-19
### Added
- **Added a business-date container (`app_setting`) with list/view/new/edit
  screens and a REST API** (PR #611), built on top of the existing hand-written
  `business_date`/`is_pinned`/`timezone`/`organization_id` Prisma model.
  `organization_id` is optional and left out of `required`, so the existing
  org-relationship-optional machinery makes each row visible both to its
  own organization and to every tenant — a query returns the actor's own
  organization row when one exists, plus the tenant-wide default
  (`organization_id: null`). Delete is disabled
  (`x-generate.delete: false`): the sole default row must not be removable
  through the standard entity delete action. `scripts/seed-baseline.ts`
  seeds the tenant-wide default row.

### Changed
- **Upgraded PostgreSQL from 16 to 18** across all three compose files
  (dev/test/prod) and `docker/Dockerfile.postgres` (issue #610).
  PostgreSQL 18's official image requires a single mount at
  `/var/lib/postgresql` rather than a direct mount at
  `/var/lib/postgresql/data` — its entrypoint refuses to start otherwise —
  so the compose volume mount lines were updated accordingly for all three
  files. GCP deployment script version pins were intentionally left
  untouched in this change; that migration was tracked separately (see the
  Cloud Run/Neon entry below).

### Fixed
- **`docker compose up` silently accepted a named Postgres volume left over
  from before the PostgreSQL 16→18 upgrade (issue #610), which then made
  every downstream step fail with an unrelated-looking "Can't reach
  database server"** (issue #643) — postgres:18's entrypoint
  (docker-library/postgres#1259) refuses to start against a volume whose
  root still holds a flat, pre-18 cluster, but `up -d` returns as soon as
  the container is created, not once postgres is actually accepting
  connections, so the failure was invisible until `db:push`/seed/Cypress
  hit it several steps later. `scripts/docker-compose-env.js` now runs a
  read-only pre-check before any `up` command: if a postgres service's
  resolved named volume already exists and its root holds a `PG_VERSION`
  file that doesn't match the image's major version, it refuses to run
  `docker compose` at all and names the volume plus the fix (discard and
  recreate it). A volume that doesn't exist yet, or is already correctly
  laid out, passes through unchanged.

- **`resetTestDatabase()` did not delete `app_setting` rows before `user`,
  breaking every API Cypress spec's `before each` hook** (issue #614) — the
  generated deletion order (`db_helpers_context()` in
  `code_generator/generators_test.py`) was derived purely from
  `json_schema.yaml`-declared entities, so a hand-written base Prisma model
  with no `json_schema.yaml` entry (`app_setting`, added by the
  business-date-container feature) was invisible to it. Once
  `scripts/seed-baseline.ts` started writing a real `app_setting` row, any
  consumer with at least one `user` hit `app_setting_creator_id_fkey` on
  the very first test reset, 100% of the time. Generalized the previous
  two-name hardcoded exception list (`audit_log`, `mfa_recovery_code`) into
  auto-detection: any hand-written model referencing `user` or a
  schema-declared entity, with no inbound reference of its own, is now
  scheduled for cleanup automatically — no per-model code change needed for
  `app_setting` or any future addition of the same shape.

- **Generated old-form 14.4 resubmit-after-withdraw API test always failed
  with 400 for an `x-approval` entity with a non-terminal `on_rejected` but
  no `on_withdrawn` declared** (issue #607) — a later server-side rule
  rejects any withdrawal for such an entity outright, but the generated
  test still unconditionally asserted the withdraw call itself succeeded
  with 200. `test_api_spec.cy.ts.jinja2`'s old-form 14.4 branch is now
  gated on `has_on_withdrawn`; when absent, a separate variant is generated
  instead, asserting the withdraw call is rejected with 400 and the
  approval_request is left untouched (mirroring the existing 14.2M/14.3M
  multistage withdraw-lockout pattern).

- **Post-approval edit/delete lockdown's generic fixture had no escape
  hatch when the schema's own default for the lockdown field was itself a
  frozen value** (issue #608) — for an entity with a terminal `on_rejected`,
  no `on_withdrawn`, and a default equal to `submit_on`'s own target value,
  the 3-tier fallback in `generators_test.py`'s lockdown-override
  computation gave up entirely, leaving the generic `populate{Pascal}Data()`
  fixture at the raw (locked) DB default — which 403'd every generic CRUD
  test built on it (4.1/4.2/9.1/9.2/10.1/10.2), even though none of them
  exercise approval flow. Added a 4th fallback tier: scan the field's own
  enum for a value outside the frozen-values set.

- **Generated `service.ts` failed to build (`TS2304: Cannot find name`) for an
  `x-approval-lines` / `x-reservation` (`ledger_transaction`) lines entity that
  also declares its own `x-generate` (list/view pages, e.g. for a per-line
  approve/reject UI) with no write path of its own (`new`/`edit`/`api: false`)**
  — such an entity was misclassified as independent (its own `x-generate`
  existing was read as "has a write path elsewhere"), which silently dropped
  its nested-create from the parent's `add`/`update` function while the
  approval-lines pre-create code still referenced the now-undeclared array
  parameter (issue #604). See `code_generator/build_context.py`'s
  `_build_child_data`.

- **`is_independent`'s root computation treated ANY `x-generate` block —
  even a list/view-only one — as proof a child manages its own
  create/edit/delete, wrongly hiding the parent form's "Add"/edit/delete
  controls for a child that cannot actually write itself** (e.g.
  `receiving_receipt_line`, whose `x-generate` sets `new`/`edit`/`delete`
  all `False`). The line for whether a parent may still add/edit/delete a
  child is whether the CHILD can write itself, not whether it merely has a
  page. `build_context.py`'s `_build_child_data` now computes
  `is_independent` from `new`/`edit`/`delete` (see the new
  `helpers.schema_helpers.child_has_own_write_capability`), not bare
  `x-generate` presence; the `nested_writable` flag from the #604 fix above
  is unchanged. Also corrected the two other places that mirrored the old
  (wrong) computation: `generate.py`'s `_entity_is_write_reachable` (the
  equivalent check for `x-approval`'s write-reachability axis) and
  `generators_test.py`'s `get_child_render_type` (the generated test
  suite's own expected-render-type mirror). Issue #609, which had reported
  this same child's "Add" control reappearing as a regression, was itself
  filed on the wrong premise — that reappearance was the correct behavior
  its schema calls for, once measured against the actual generated code
  rather than the (also incorrect) `receiving_receipt.lines`-has-its-own-
  new/edit-pages assumption its reproduction steps carried.

- **`app_setting`'s `organization` relation was declared one-to-many
  (`app_settings app_setting[]`) while `@@unique([organization_id])`
  constrains it to one-to-one** (issue #681) — `organization.app_setting`
  is now a singular, optional relation field (`app_setting?`), and
  `code_generator/json_schema.yaml`'s `organization_id` FK now declares
  `x-relationship: {type: one-to-one, target: organization}`, which also
  makes the New/Edit page's organization picker exclude organizations that
  already have an `app_setting` row. Fixing this surfaced a related
  generator bug: `build_context.py`'s `has_org_rel`/`org_id_client_writable`
  scanned a relationship list that excludes one-to-one FKs, so marking the
  organization FK as one-to-one silently turned off org-isolation
  (`should_filter_by_org`) for `app_setting` while the Cypress
  test-generation path kept generating cross-org-isolation tests expecting
  it enforced — both now scan the same unfiltered relationship list. No
  migration/DDL impact (no migration for `app_setting` has been cut in this
  repo yet; the fix is Prisma relation metadata only).

- **The GCP Cloud Run deployment path still provisioned and connected to a
  Cloud SQL instance** (PR #617) — `scripts/gcp-setup.sh`/
  `scripts/gcp-deploy.sh` now retire Cloud SQL provisioning entirely;
  `DATABASE_URL` (pooled) and a new `DIRECT_URL` (unpooled) are supplied via
  `.env.production.local` instead of being derived from a Cloud SQL
  instance, and the `app-migrate` Cloud Run Job now carries `DIRECT_URL` so
  `prisma migrate deploy` runs against Neon's unpooled endpoint, never the
  pooled one (see `docs/knowledge/prisma-direct-vs-pooled-connection.md`
  for why a transaction-mode pooler must not run migrations).
  `docs/knowledge/gcp-automation-design.md` is substantially rewritten for
  the Neon-based flow. **Note**: TLS/network reachability from Cloud Run to
  Neon was not empirically verified as part of this change — there was no
  live GCP deployment of this app to test against at the time; that
  verification is deferred to the next actual GCP deployment.

## [4.0.0] - 2026-09-17
### Security
- **Closed a bypass letting an ordinary user set an `x-approval` field to a value reserved for
  `on_approved`/`on_rejected` `set_fields`**, directly via the form, REST API, or CSV import —
  skipping the approval step entirely. Both the shared validator and the CSV import route now
  reject such a value (a no-op resubmit of the record's own current value is still allowed).
  Coverage depends on which of `on_approved`/`on_rejected` an entity declares `set_fields` for.
  See `docs/knowledge/x-write-locked-values-field-lockdown.md`.

- **CREATE had no read-only field enforcement**: unlike PUT's existing check, a client-submitted
  value for an `x-readonly`/`x-readonly-fields` field flowed straight into the database on create,
  via both the REST route and the server action. Both entry points now reject any client-submitted
  value for such a field on create (`x-server-value` fields are exempted — see Added). See
  `docs/knowledge/x-server-value-actor-delegation.md`.

- **Server Action approval endpoints could bypass multi-stage `preceded_by` ordering** — only the
  REST route enforced it via `assertApprovalOrder()`; the Server Action reachable from any
  authenticated client did not (a later-stage approval could succeed while an earlier stage was
  still pending). Both entry points now call the same check. See
  `docs/knowledge/appendix/approval-flow.md` §16.6.1.

- **MFA could be bypassed via Google OAuth sign-in**: `mfa_enabled` was only checked in the
  credentials sign-in path, so an SSO-provisioned user with MFA enabled reached a fully
  authenticated session via Google without a TOTP/recovery-code prompt. The `jwt()` callback now
  blocks every protected route behind a new `/mfa-challenge` page until MFA clears; a new
  `user.mfa_token_version` column also revokes an already-active session when MFA is enabled. See
  `docs/knowledge/authentication.md` "MFA on the OAuth path".

### Added
- **An independent child (own `x-generate`) may now be embedded in a parent's view with any
  non-`list`, non-`comments` `x-outputType`, even when its own `x-generate` disallows
  new/edit/delete** (issue #520). The parent-embedded display stays read-only regardless.
  `x-outputType: comments` keeps its prior restriction. See
  `docs/knowledge/schema-yaml-configuration.md` §7.4.
- **New entity-level schema key `x-write-locked-values` declares field values that only the
  system may write, independent of `x-approval`.** Composes (union) with `x-approval`'s locked
  values — existing `x-approval` entities are unaffected. **Defaults to *unlocked* on a proxy
  view** (opt back in by declaring the key on the view itself). **Renamed**:
  `derive_approval_locked_values()` → `derive_write_locked_values()`;
  `APPROVAL_LOCKED_FIELDS`/`ApprovalLockedField` → `WRITE_LOCKED_FIELDS`/`WriteLockedField` in
  `service_validation.ts` and the CSV import route (its `APPROVAL_LOCKED_VALUE` error code string
  is unchanged). See `docs/knowledge/x-write-locked-values-field-lockdown.md`.
- **Post-decision row freeze now also applies to a *terminal* rejection, not just approval.**
  **Behavior change**: an entity declaring `on_rejected.terminal: true` now rejects
  edit/delete/invalidate (`403 *_forbidden:approval_locked`) on a row at that terminal value,
  where it previously allowed it. A non-terminal rejection or withdrawal still releases the lock
  as before. See `docs/knowledge/appendix/approval-flow.md` §16.15/§16.18.
- **New pre-generation check (`validate_submit_on_default_matches_prisma()`) flags a
  value-level mismatch between an `x-approval.submit_on` field's JSON `default:` and its Prisma
  `@default(...)`** — the existing cross-schema check only checked *presence*, not value
  agreement. Scoped to `submit_on` fields only. See
  `docs/knowledge/appendix/approval-flow.md` §16.19.
- **Opt-in `binField` on `x-ledger-entities.<domain>`**, a fifth pool-entity column alongside
  the existing required `itemField`/`locationField`/`lotField`/`expirationField` (all still
  required; this key alone is optional). Omitting it is a no-op (byte-identical output). See
  `docs/knowledge/appendix/inventory-reservation-split.md` §7.3.
- **Eight in-tx write hooks now exist**: `afterCreate`, `afterUpdate`, `afterDelete`,
  `validateOnDelete`, `afterSubmit`, `beforeApprove`, `beforeReject`, `beforeWithdraw` — every
  `can_create` entity gets a no-op-by-default stub for each, called inside the write's own
  transaction (a throw rolls back everything). **Behavior change**: a non-audited entity's
  `delete{Entity}` is now wrapped in its own transaction for the first time (previously several
  independent, non-rollback-linked calls). See `docs/knowledge/post-create-side-effect-hook.md`.
- **`validateCustomRules()` now also receives the pre-edit row and the acting user's id
  (`actorId`) as a 5th parameter** — lets a hand-written rule reject a save based on what a
  field WAS, or stamp a system-owned row with the actor. Existing hand-written
  `service_validation_custom.ts` files need no edit. See
  `docs/knowledge/pre-edit-row-handoff-to-custom-validation.md` and
  `docs/knowledge/actor-id-handoff-to-custom-validation.md`.
- **README.md/README_ja.md sync gate** (`npm run check:readme-sync`) — fails closed if a
  branch's diff touches one file without the other. Added as a Completion gate step in
  `add-component.md`, `generate-schema.md`, `update-code.md`, `update-generator.md`. See
  `docs/knowledge/readme-en-ja-sync-gate.md`.
- **`x-filter-values`: view-scoped row restriction, enforced server-side on read and write.** A
  view entity can declare `x-filter-values: { field: [values], ... }` to restrict which rows it
  shows and can write to. A write to a row already outside the view is rejected (`404`).
  Composes with org isolation and `x-self-only` via AND. See
  `docs/knowledge/filter-values-row-scope.md` and `.claude/commands/generate-schema.md`'s
  "x-filter-values" section.
- **Withdraw lockout for entities that never declare `x-approval.on_withdrawn`**, plus a new
  structural validation (`_validate_x_approval_combinations()`) enforcing a truth table over
  `submit_on`/`on_withdrawn`/terminal-`on_rejected`/editability. Withdrawal is blocked at the
  API (`400`) and Server Action layers for entities lacking `on_withdrawn`, and the Withdraw
  button is hidden for them. **Breaking for schema authors**: an invalid combination now raises
  a generation-time `ValueError` naming the entity and failed condition. See
  `docs/knowledge/appendix/approval-flow.md` §16.16.

- **`x-relationship: { target: attachment, type: direct }`** — new single-file FK field
  declaration (a profile picture, a signed contract), rendered via `SingleAttachmentUpload`/
  `SingleAttachmentDisplay`. Unlike the existing `attachable_id` bridge, this `attachment` has
  no list/view/new/edit pages of its own. `attachment.attachable_id` is now nullable to allow
  this. See `docs/knowledge/schema-yaml-configuration.md` (Direct Attachment FK).
- **`x-uri-kind: file`** — a third `format: uri` field kind alongside `image`/`link`: uploads
  via `/api/upload` like `image`, but displays as a download link/icon instead of an `<img>`.
  Shares components with the direct-attachment FK above. See
  `docs/knowledge/schema-yaml-configuration.md`.
- **`NEXT_PUBLIC_APP_TITLE` / `NEXT_PUBLIC_APP_COPYRIGHT`** — optional env vars overriding the
  app title and footer copyright text without a code change. Inlined at build time (a Vercel
  rebuild, not just an env var edit, is needed to pick up a change). See
  `docs/knowledge/noindex-default-and-branding-env-vars.md`.
- **`x-scheduled-tasks`** (top-level, plural) — a bulk, entity-agnostic sibling of
  `x-scheduled-task`, for operations spanning many entities or an entire table with no row
  filter. Shares the task registry and `vercel.json` `crons` array with the entity-level form.
  See "Bulk mode" in `docs/knowledge/scheduled-task-operations.md`.
- **Docs-only changes now skip the Vercel build** for the three consumer projects, via
  `scripts/vercel-ignore-check.sh` + a root-level `vercel.json` stub (`ignoreCommand`) in each
  consumer repo — a Root-Directory-scoped `ignoreCommand` inside this repo's own `vercel.json` is
  never read by Vercel, confirmed empirically. See `docs/knowledge/vercel-docs-only-ignore-command.md`.
- **New `verify-canonical-ci` job in the canonical consumer `.github/workflows/ci.yml`** checks
  out the consumer's `app-generator` submodule and fails if its own body differs from the
  submodule's distributed `docs/consumer-commands/ci.yml` copy — closes the gap where a
  distributed copy silently drifted from canonical (a step's `name:` and several comments had
  already diverged). See `docs/knowledge/ci-workflow-canonical-source.md`.
- **New opt-in Stripe payment integration, gated by a new `x-payment` entity-level schema key.**
  Declaring `x-payment: true` writes three write-once stub files on first `generate-code`:
  `lib/stripe.ts`, `app/api/payment/checkout/route.ts`, and `app/api/webhooks/stripe/route.ts`
  (signature-verified). Scope is one-time purchases only; `.env.example` gains the three Stripe
  env var placeholders. See `docs/knowledge/stripe-payment-integration.md`.
- **`scripts/vercel-{setup,deploy,env,teardown}.sh` and `.env.vercel.production.local.example`
  promoted to a single canonical source**, replacing independently-drifting copies across
  app-template/inventory-app/insurance-app — also fixes a real gap found in the process
  (app-template's copy was missing `SEED_ADMIN_EMAIL`/`SEED_ADMIN_PASSWORD`). See
  `docs/knowledge/vercel-deploy-scripts-canonical-source.md`.
- **New Prisma `Decimal` support in the code generator, mapped to JSON schema type `"string"`
  (never `"number"`)** to avoid silent float-rounding error on read/write/CSV round-trip —
  previously unsupported (`schema_deriver.py` raised `SchemaDivergenceError`). Spans schema
  derivation, form/CSV validation, the numeric-styled form input, and a new `test:decimal-gate`
  fixture (this repo's own schema has no Decimal field, so nothing would otherwise compile these
  branches). See `docs/knowledge/decimal-field-generator-support.md`.
- **New dev/verification-only script `scripts/grant-all-permissions.ts`**
  (`npm run db:grant-all-permissions`) grants the `Administrator` role full CRUD on every
  independent entity in one step, including any entity a consumer project adds. `audit_log`/
  `mfa_recovery_code` stay excluded. `scripts/seed-baseline.ts` (the production seed) is unchanged.
  See `docs/knowledge/seed-baseline-credential-hardening.md`.
- **New opt-in Neon serverless driver adapter for `lib/prisma.ts`, gated by `USE_NEON_ADAPTER`.**
  `scripts/vercel-env.sh` now injects it as `"true"` on every consumer app provisioned via
  `vercel-setup.sh`; unset or any other value falls through to the existing `PrismaPg` path
  unchanged. GCP Cloud Run and local/CI are unaffected. See
  `docs/knowledge/architecture-overview.md`.
- **New `npm run lint:prj` script (`scripts/lint_prj_synced.py`)** lints only a consumer's own
  `prj/`-tracked `.ts`/`.tsx` files at their real synced destination paths, without linting this
  repo's templates or the consumer's fully generated codebase. Fails closed (non-zero exit) if
  nothing was measured. See `docs/knowledge/consumer-prj-scoped-lint.md`.

- **CSV export/import and approve/reject now accept `X-API-Key` as well as a browser session**
  — these five routes previously resolved the caller only via a session, so an external
  API-key client could never call them. Added `resolveActorId()`/`requireDualAuth()` to
  `lib/api-auth.ts` (same dual-auth pattern as `app/api/search/route.ts`). See
  `docs/knowledge/testing-cypress.md`.
- **New API-only regression test**: `test_api_spec.cy.ts.jinja2` gains "4.5 returns 200 for GET
  when the acting user cannot read `<fk target>`", alongside the pre-existing 4.4. See
  `docs/knowledge/fk-read-permission-graceful-degradation.md`.

- **`x-server-value` now supports actor delegation**: `x-server-value: {source: actor,
  override_permission: <Operation>}` lets an actor holding that permission supply an explicit
  value on create instead of always defaulting to their own id (e.g. filing on someone else's
  behalf). The REST create response gains an optional `_server_value_overrides` flag when this
  happens. The plain string form `x-server-value: "actor"` is unchanged. See
  `docs/knowledge/x-server-value-actor-delegation.md`.

- **New `check:generated` gate rule, `test:unexplained-login`**: scans every generated
  `cypress/e2e/api/<entity>.cy.ts` for a `cy.login(` call with no `dual-auth-session-canary`
  marker comment above it, so a future template edit that reintroduces screen-operation coupling
  fails the gate instead of silently landing. See `docs/knowledge/testing-cypress.md`'s "API test
  / UI test boundary" section.
- **FK autocomplete search now derives from `labelField`; `x-relationship.searchField` is
  removed.** The two used to be independent declarations that could silently drift apart.
  **Breaking for schema authors**: `validate.py` now rejects any schema still declaring
  `searchField`. See `docs/knowledge/schema-yaml-configuration.md` §5.
- **CSV import now supports composite/dotted `labelField` FK columns** (previously export-only)
  — a CSV cell is matched against the full rendered label text. An ambiguous match is rejected
  at row granularity (`MULTI_MATCH`). See `docs/knowledge/csv-import-composite-labelfield.md`.
- **`x-self-only`: new entity-level flag for permission-independent, per-creator data
  isolation (Stage 1).** No permission grant (including `general.read`) can widen it; a
  non-owner's row reads as `404 Not Found`. `x-self-only: { admin_bypass: true }` allows
  privileged read, with a mandatory (fail-closed) audit write. The account **Settings** page now
  uses this (other users' settings are no longer reachable via any permission grant). Row-Level
  Security (Stage 2) is not implemented. See `docs/knowledge/self-only-entity.md`.
- **Post-login redirect-back with open-redirect protection** — signing in now returns to the
  originally-requested page (`?redirect=`) instead of always landing on `/`.
  `safeRedirectPath()` rejects off-site/protocol-relative/backslash-trick values, falling back
  to `/`. See `docs/knowledge/unauthenticated-page-redirect.md`.
- **`@mention` support, server and client.** New `MentionInput`/`MentionText` components and a
  `searchMentionUserOptions()` server action; wires into any entity's `x-mention: true` field
  and comment threads. Fires a new `'mentioned_in_comment'` notification. See
  `docs/knowledge/mention-system.md`.
- **Generated permission-denial and cross-org isolation API tests (batch A)**: every generated
  `cypress/e2e/api/<entity>.cy.ts` now includes PUT/DELETE/export/import permission-denial
  tests and, for org-scoped entities, cross-organization isolation tests. Adds the
  `db:createCrossOrgScenario` test-fixture task. See `docs/knowledge/permission-e2e-test-design.md`.
- **Graceful degradation for foreign-key read-permission gaps** — a role that can create/edit
  an entity but lacks read on one of its FK targets used to crash the create/edit page entirely;
  the affected field now renders disabled instead (read-only + blocks `/new` if required,
  clearable if optional). No Prisma/migration change. See
  `docs/knowledge/fk-read-permission-graceful-degradation.md`.
- **Terms of Service / Privacy Policy pages** (`/[locale]/legal/terms`,
  `/[locale]/legal/privacy`), linked from registration. Per-locale plain Markdown under
  `content/legal/`; both are explicitly labeled templates requiring legal review before real
  use. See `docs/knowledge/legal-documents.md`.
- **New `app_setting` model** — a per-organization business-date override, container only for
  now: no read function, admin UI, scheduled-task wiring, or audit-log extension exists yet,
  only the model itself (`organization_id`, `business_date`, `is_pinned`, `timezone`). See
  `docs/knowledge/appendix/business-date-container.md`.
- **New `user.email_notifications_enabled` column** — an opt-in master switch for email
  notifications, container only for now: no sending mechanism exists yet. Defaults to `false`;
  an unrelated user must actively opt in, never be opted in by default.

### Changed
- **Approval-request creation moves off the write-once `afterCreate` hook into an
  edge-trigger emitted directly in the generated `add{Parent}`/`update{Parent}`** — fires on
  the transition into `x-approval.submit_on`'s target value, at create or update. **Behavior
  change**: `resubmitApprovalRequest` (its own server action, REST route, and UI button) is
  removed — re-submission after a non-terminal rejection is now an ordinary edit of the
  entity's own status field back to `submit_on`'s value. See
  `docs/knowledge/appendix/approval-flow.md` §16.4/§16.6.
- **`user.image` moved from a plain URL string to a direct-attachment FK** — the profile
  picture is now an uploaded file tracked as an `attachment` row. **Breaking**: OAuth sign-in
  no longer copies the provider's profile-image URL into `user.image`; a user's avatar now
  comes only from their own upload. Prisma: `user.image String?` → `user.image_id String?
  @unique` plus a relation. No data migration (pre-customer). See
  `docs/knowledge/schema-yaml-configuration.md`.

- **`scripts/seed-tenant.ts` renamed to `scripts/seed-baseline.ts`** (`npm run db:seed-tenant`
  → `npm run db:seed-baseline`), with its neighboring credential-hardening files renamed to
  match. No backward-compatible alias is provided. **Consumer impact**: any consumer invoking
  `npm run db:seed-tenant` directly must switch to `db:seed-baseline`. See
  `docs/knowledge/seed-baseline-credential-hardening.md`.
- **Generated apps now default to blocking search-engine indexing** — `app/layout.tsx` sets
  `noindex` unless `lib/site-config.ts`'s `seo.noindex` is explicitly `false`; an app with no
  `seo` block at all is also now noindexed. See
  `docs/knowledge/noindex-default-and-branding-env-vars.md`.
- **`scripts/seed-baseline.ts` now also seeds `Creator` and `Assignee` roles.** `Creator` is
  granted exactly `setting.read`+`setting.update`; `Assignee` is seeded with no permissions
  (placeholder for future use). See `docs/knowledge/seed-baseline-credential-hardening.md`.
- **Removed the dead in-process notification store from `lib/_notifier.ts`** (a no-op read
  path with zero production callers). `notify()`'s write path is unchanged except its return
  type, now `void`. See `docs/knowledge/notification-triggers.md`.

- **Generated API test spec no longer authenticates via `cy.login()` except one deliberate
  canary case** — 15 `cy.login()` call sites were classified and switched to
  `X-API-Key`/`db:createLimitedApiUser` where the route already supports it; one is kept as a
  canary proving the session-cookie half of dual-auth still works. See
  `docs/knowledge/testing-cypress.md`'s "API test / UI test boundary" section and
  `check_generated.py`'s new `test:unexplained-login` gate rule that now enforces it.
- **`fk_read_permission_graceful_degradation.cy.ts` moved from `cypress/e2e/api/` to
  `cypress/e2e/`** — every case in this hand-written spec drives the browser and never issues a
  raw `cy.request`, so it was never actually API-gate coverage despite living under `api/`. It
  now sits under the UI-spec glob instead. See
  `docs/knowledge/fk-read-permission-graceful-degradation.md`.

### Removed
- **Field-level schema key `x-fk-constrained`** (added in #484) — no consumer schema declared
  it, and the one prior usage had already been made a required column by a different fix,
  retiring the need for the key.

- **Removed `scripts/seed.ts` (`npm run db:seed`)** — unused sample-data script, not
  referenced by any npm script, prisma seed hook, or CI workflow. No replacement.

- **Removed the `x-relationships.<rel>.sameEntityField` schema key** and its generated
  `validateSameEntityRefs()` — a coincidental business rule had been generalized into the
  schema layer. Replaced with a purely structural socket: every entity now gets an
  unconditional write-once `service_validation_custom.ts` stub. See
  `docs/knowledge/same-entity-validation-socket.md`.

### Fixed
- **A missing `regions` key in `vercel.json` is now backfilled** (`['sin1']` default)
  instead of left absent forever; an existing value is never touched. See
  `docs/knowledge/vercel-region-alignment.md`.
- **An unreachable Redis no longer crashes `/api/auth/*`** (Issue #587): the rate
  limiter now fails OPEN on any Redis error instead of throwing, logging the degraded
  window (`[rate-limit:fail_open]`) rather than failing silently. See
  `docs/knowledge/authentication.md`.
- **OAuth+MFA second-factor Server Action had no rate limiting** (Issue #588):
  `completeMfaChallenge` now has its own `auth:mfa:challenge` bucket (10 attempts / 5
  min, keyed by user id), surfacing a `RATE_LIMITED` error on the challenge page. See
  `docs/knowledge/authentication.md`.
- **The generated app could show create/edit affordances (list page's "+" button,
  edit icon, and the `grant-all-permissions.ts` dev script's own grants) for an
  operation `x-generate` actually disables**, 404ing when clicked. Both the dev
  script and the shared list components (`DataGridClient`/`CardListClient`/
  `ResponsiveListClient`) now derive their allow/deny from the entity's real
  `x-generate.new`/`.edit`/`.delete`/`.list`/`.view`/`.import` (a Jinja2 `.update`
  accessor bug that had defeated the dev-script fix for `update` specifically is
  also closed). Delete was already correct and unaffected. See
  `docs/knowledge/grant-all-permissions-x-generate-gate.md`.
- **Composite/dotted `labelField` on an embedded DataGrid child's own FK relation
  rendered blank** (Issue #539): the child's Prisma include now resolves nested
  relations the same way the entity's own independent list page already does. See
  `docs/knowledge/child-datagrid-reference-columns.md`.
- **`format: date`/`time` on an embedded DataGrid child's own field always displayed
  a fixed date+time**, ignoring the field's declared format (Issue #540): now reuses
  the shared `formatLabelValue()` formatter; `date-time` columns are unaffected. See
  `docs/knowledge/child-datagrid-reference-columns.md`.

- **An independent child (its own `x-generate` permits new/edit) embedded in a parent with
  a non-`list` `x-outputType` is now read-only everywhere — the parent's edit form, not just
  its view page** (Issue #520). Fixing this also surfaced and closed three related generator
  defects in the same code paths: a datagrid child's self-referencing FK (e.g. a splittable
  `parentField`) no longer gets pulled in as a spurious extra dependency in generated tests
  (Issue #531); a generated `service.ts`'s `normalizeChildRefs` import and an unused
  `initial{Xxx}s`/`search{Xxx}Options` prop pair on `FormUpsert.tsx` are no longer emitted
  when nothing references them (Issue #532); and a second, previously-masked
  `ReferenceError` in the same generated Cypress test helper (a self-ref FK misclassified as
  an outer-model dependency) is fixed by tagging self-ref dependencies explicitly instead of
  inferring them from name equality. See `docs/knowledge/schema-yaml-configuration.md` §7.4.
- **An embedded DataGrid child's column order now follows its own `x-display.form` declaration
  when present** — order only; which columns are shown is unchanged. See
  `docs/knowledge/readonly-field-form-rendering.md`.
- **The generated submit-for-approval Server Action no longer throws across the `'use server'`
  boundary, and its caller no longer discards the result.** Failures now return the same
  `ActionFailure` shape as ordinary create/update actions (a reservation-capacity rejection
  as a new `CAPACITY` code, anything else as `UNKNOWN`), awaited and displayed inline by
  `ApprovalSection.tsx`. See
  `docs/knowledge/error-message-framework.md`.
- **An optional (nullable) enum field with no `default:` no longer seeds the first enum
  member on the "new" form** — it now stays unset until the user picks a value; fields with
  an explicit `default:` are unaffected. See `docs/knowledge/nullable-enum-default-fix.md`.
- **`sharp`/`baseline-browser-mapping` CVEs resolved** via non-breaking `npm audit fix`
  (GHSA-rgj7-g3m4-5g8c, GHSA-w5vr-8v7q-w6rv) — newly-published advisories, not a regression
  in this repo.
- **~13 more unused-variable lint-gate warning sources root-caused and fixed** across
  generator templates not exercised by this repo's own dogfood schema. See
  `docs/knowledge/cmd607-generator-lint-debt-fix.md`.
- **`.env.example` now documents `IMPORT_MAX_ROWS`/`IMPORT_MAX_BYTES`** (defaults 5000 /
  10MB), the env vars that override CSV import row/byte ceilings.
- **Internal role/honorific vocabulary removed from generator-authored comments** in
  `api_import_route.ts.jinja2` and two source-only files; reworded to English.
- **CSV import now commits through the same `lib/{entity}/service.ts` functions the REST
  route and Server Action use** (for entities without an embedded-DataGrid-child or
  bridge-child-parent shape), instead of bypassing `validateOnAdd`/`validateOnUpdate` and
  every `afterCreate`/`afterUpdate` side effect via a raw `tx.model.create/update`. See
  `docs/knowledge/import-create-missing-bridge-fk-fix.md`.
- **A composite/dotted-label FK's CSV-import lookup now includes org-null candidate rows
  when its target's `organization_id` is optional**, matching the two sibling dotted-FK
  lookup branches — a shared/global reference table with a `NULL` `organization_id`
  previously produced zero candidates and failed every import referencing it. See
  `docs/knowledge/org-optional-entity-support.md`.
- **A nullable plain-text field written as `''` now persists as `NULL`**, the same as an
  omitted value, across CREATE/UPDATE/validation — previously the two forms could silently
  fail to match on a later equality lookup (e.g. inventory bin/lot matching), creating
  duplicate rows instead of updating the existing one. Scoped to plain nullable string
  columns only; not yet extended to DataGrid child-row nested writes. See
  `docs/knowledge/import-key-null-empty-equivalence.md`.
- **An entity with `x-generate.edit: false` (create-only) is now fully protected against an
  orphaned edit page**: its Server Action now throws instead of silently creating a
  duplicate row when handed an existing record's id, and its view page no longer offers an
  Edit link regardless of the caller's `permissions.update`. See
  `docs/knowledge/create-only-upsert-rejects-update-intent.md` and
  `docs/knowledge/view-page-hides-edit-link-for-immutable-entities.md`.
- **A readonly field (`x-readonly`/`x-readonly-fields`) is no longer read from client input
  at all on save** — not FormData, not a POST/PUT body, not even as a generated service
  function's parameter — closing a gap where a hand-written custom validation rule reading
  the field directly (instead of the persisted `prevRow`) could see a fabricated coerced
  value and wrongly reject an unrelated save. See
  `docs/knowledge/pre-edit-row-handoff-to-custom-validation.md`.
- **A hand-written `service_validation_custom.ts` rejection of a present-but-invalid value
  no longer renders as the generic "field is required" text** a genuinely-missing value
  gets — `AppError`/`ActionFailure` now carries a `reason: 'missing' | 'invalid'`, rendered
  via a distinct i18n key. See `docs/knowledge/error-message-framework.md`.
- **A field narrowed via `x-autocomplete-context` no longer offers an unfiltered default
  candidate list before the user types anything** — it now live-refetches through the
  context-aware search action on mount and whenever the sibling context field changes.
- **A view's `x-readonly-fields` declaration no longer leaks onto every other view built on
  the same Prisma model** — it now stays scoped to the view entity that declares it. No
  current schema is affected. See `docs/knowledge/readonly-field-form-rendering.md`.
- **`x-readonly-fields`/`x-readonly` declared on a DataGrid child entity now actually takes
  effect** — the column renders non-editable and the write path no longer accepts a
  client-sent value for it. No current schema is affected. See
  `docs/knowledge/readonly-field-form-rendering.md`.
- **A CSV-import match key on an optional plain scalar column no longer treats an empty cell
  and a stored `NULL` as different values** — re-importing a row with a blank key column now
  matches the existing `NULL`/`''` row instead of creating a duplicate. See
  `docs/knowledge/import-key-null-empty-equivalence.md`.

- **A proxy view (`parent != model`) with `x-generate.list: true` could fail to get a
  sidebar nav entry, or fail to have it retracted on teardown** — three gates in the add
  path were keyed on `parent == model` (false for every proxy view), and `cleanup.py` kept
  its own separate, narrower copy of the same predicate. Both paths now share one
  `nav_config.nav_list_entities()` function; nav group/order can now differ per proxy view
  sharing a model, and `grant-all-permissions.ts` no longer permanently excludes every
  proxy view (now scoped to `x-self-only: {admin_bypass: true}` only). See
  `docs/knowledge/proxy-view-nav-and-permission-scope.md`.
- **`GET /api/user/{id}` leaked the password hash and raw `api_key`** when an entity's
  `x-generate.fields` allowlist omitted a write-only column (this repo's own `user`
  entity) — the write-only field set is now derived from the entity's full property set
  instead of the allowlisted subset. See `docs/knowledge/code-generation-custom-extensions.md`.
- **`db:createApiUserWithPermission` (test fixture) never enrolled its actor in any
  organization**, causing generated `4.4`/`4.5` FK-read-permission tests to 404 before
  reaching the scenario under test. The fixture now accepts an optional `organizationId`
  for `should_filter_by_org` entities. See
  `docs/knowledge/fk-read-permission-graceful-degradation.md`.
- **`get_field_metas()` (test generator) mis-categorized a direct-attachment FK field as a
  plain text column**, breaking generated fill/clear test helpers for it — direct-attachment
  fields are now excluded from that generic machinery, the same as an internal bridge FK. See
  `docs/knowledge/schema-yaml-configuration.md`.
- **i18n key collection for a child table's column headers didn't recognize `type: direct`**,
  leaving a stray unreferenced key in `messages/*.json` for a direct-attachment field
  reachable as a many-to-many child's column. See `docs/knowledge/schema-yaml-configuration.md`.
- **`build_anonymize_user_context()`'s PII-scrub field ordering anchor was a literal field
  name (`'image'`) that stopped matching once renamed to `image_id`** — anchor updated. See
  `docs/knowledge/schema-yaml-configuration.md`.
- **The comment/mention creator avatar select assumed `user.image` is always a
  direct-attachment FK**, breaking the build for a schema where `x-mention: true` but
  `user.image` is still a plain `format: uri` string column. The select now branches on the
  consuming schema's own `user` shape. See `docs/knowledge/schema-yaml-configuration.md`.

- **An `x-internal` entity's named-constant parent prefix (e.g. `COMMENT_REACTION_TYPES`)
  was derived from schema declaration order**, so an unrelated schema edit could silently
  rename an already-shipped constant. Now resolved from an explicit
  `x-relationship: {constantParent: true}` declaration; generation fails closed if none (or
  more than one) is marked. See `docs/knowledge/schema-yaml-configuration.md`.
- **`lib/attachment/direct_actions.ts` was emitted unconditionally, breaking `tsc`/`next
  build` for every consumer regardless of whether they used the direct-attachment-FK
  feature.** Now emitted only when an entity actually declares
  `x-relationship: {target: attachment, type: direct}`, with an actionable error if the
  `attachable_id`-nullable Prisma prerequisite is missing. See
  `docs/knowledge/schema-yaml-configuration.md`.
- **An `x-uri-kind: link` field could never be set through the create/edit form** (no input
  was rendered for it at all, and editing silently erased any existing value), **and the
  list page's DataGrid never rendered it as a link either** (only a parent-embedded
  `BridgeGrid` did). Both gaps are closed; an `x-uri-kind: image` field is unaffected and by
  design still never draws an image inside any DataGrid cell. See
  `docs/knowledge/schema-yaml-configuration.md` and
  `docs/knowledge/readonly-field-form-rendering.md`.
- **The new `x-scheduled-task` mechanism (Vercel Cron) had six rough edges, now closed**:
  the generated route now exports `GET` (Vercel Cron's actual invocation method) alongside
  `POST`; `vercel.json`'s `crons` array is now written automatically instead of a hand-copy
  step that `prj:sync` could silently clobber; the required system-actor account is now
  resolved by a seeded fixed-email lookup instead of an unset-by-default
  `SCHEDULED_TASK_ACTOR_ID` env var that 500'd every invocation until someone set it;
  schemas declaring over 100 scheduled tasks (Vercel's per-project cron limit) now fail at
  generate time instead of at deploy; and `scripts/vercel-env.sh` now actually injects
  `NEXT_PUBLIC_APP_TITLE`/`NEXT_PUBLIC_APP_COPYRIGHT` (previously documented but never
  injected). See `docs/knowledge/scheduled-task-operations.md`, which also now correctly
  documents that an unset `CRON_SECRET` blocks only Vercel Cron's own request, not manual
  invocation.
- **Fixed a silent output-path collision between polymorphic attachable-bridge actions and a
  standard per-entity CRUD actions file** when `attachment` itself gets an `x-generate` block
  — bridge actions now write to `lib/attachment/bridge_actions.ts` instead of clobbering
  `lib/attachment/actions.ts`. No consumer currently sets `x-generate` on `attachment`. See
  `docs/knowledge/architecture-overview.md`.
- **Fixed generated approval-flow test helpers never granting synthetic test users
  membership in a membership-scoped FK dependency**, which made the create-form FK
  autocomplete always return zero candidates and several approval tests unable to
  submit/view the record. See `docs/knowledge/testing-cypress.md`.
- **Fixed a Decimal or date field crashing the write when a user cleared it**, for any
  non-nullable-but-not-required column — now falls back to the field's schema default;
  DataGrid child rows also gained the same validation (previously none at all). See
  `docs/knowledge/decimal-and-date-empty-string-clear-crash.md`.
- **Fixed multiple generated UI e2e test gaps** found via a 68-entity real-world schema run
  (imprecise row/card lookups, a DataGrid child FK single-select ignoring `labelField`, a
  non-nullable `format: uri` field skipped in populate-helper data, an unsearchable
  composite-label autocomplete token) — 14 previously-failing UI e2e specs pass after the
  fix, no new failures elsewhere. See `docs/knowledge/testing-cypress.md`.
- **Fixed generated UI e2e tests asserting a placeholder string instead of the actual value
  for entities whose list/card primary field is a string or Prisma nativeEnum column.** See
  `docs/knowledge/testing-cypress.md`.
- **Fixed `lib/_decimal.ts` pulling the Node.js Prisma client into every client-side
  bundle**, surfacing as `TurbopackInternalError` on any consumer schema with a Decimal
  field — the Prisma-free formatter is now split into its own module. See
  `docs/knowledge/decimal-client-server-boundary-gate-limitation.md`.
- **Fixed two generated-app defects surfaced by UI e2e testing**: read-only Decimal display
  rendered `Decimal.toString()` verbatim instead of the declared scale; and an optional
  one-to-one selector FK autocomplete returned zero candidates as soon as the user typed. See
  `docs/knowledge/decimal-field-generator-support.md`.
- **Fixed the generated Stripe integration stubs throwing at module top level when a
  required Stripe env var was unset**, failing the production `next build` itself for any
  consumer with `x-payment: true` — both checks now defer to first use. See
  `docs/knowledge/stripe-payment-integration.md`.
- **The Gantt-chart projection (`x-display.chart`) now correctly serializes a required
  Decimal column** (previously a `TS2322` at build time) **and has been extended to a
  required plain Int/Float scalar and a required DateTime column** other than the chart's
  own start/end pair (previously silently dropped, or also a build-time `TS2322`); a
  required Boolean column is now explicitly excluded, and an unrecognized required type
  fails generation loudly instead of vanishing. See `.claude/commands/update-generator.md`
  Completion gate steps 8-9.
- **Fixed a one-to-one selector's "available options" getter not serializing the target
  entity's Decimal columns**, a `TS2322` at build time. See
  `.claude/commands/update-generator.md` Completion gate step 7.
- **Fixed `split_same_target_fk_deps()` leaving a stale reference after a same-target
  multi-FK split** (e.g. two FKs on one entity both pointing at the same target) —
  rendered a generated test helper with a `ReferenceError` at test-run time. Also fixed a
  related dependency-ordering bug. See
  `docs/knowledge/self-ref-dep-fixture-unique-collision.md`.
- **Removed the hardcoded Stripe `apiVersion` literal from the `x-payment` stub** — it went
  stale on every SDK bump and would eventually break `next build`. The SDK's own default is
  confirmed behaviorally identical. See `docs/knowledge/stripe-payment-integration.md`.
- **Fixed two generator defects**: a required one-to-one selector FK made the generated
  `page_new.tsx` unbuildable (see `.claude/commands/update-generator.md` Completion gate
  step 6); and a parent with no date field of its own but an inline DataGrid child with one
  generated a `dayjs()` call with no import (see
  `docs/knowledge/writable-default-value-fix.md`). Neither defect is currently live in this
  repo's own schema, app-template, or app-generator's proj_g schema.
- **Fixed `npm run lint:prj`'s fail-closed condition being too strict**: a consumer whose
  `prj/` holds only non-TypeScript content now passes with an explicit measurement message
  instead of failing outright; the genuine "could not measure" cases are unchanged. See
  `docs/knowledge/consumer-prj-scoped-lint.md`.
- **Fixed a pending SSL-mode deprecation against Neon connections**: `sslmode=require`/
  `prefer`/`verify-ca` connection strings are now rewritten to `verify-full` (currently
  behaviorally identical, immune to a future `pg` major-version change); URLs with no
  `sslmode` param are unaffected. See
  `docs/knowledge/pg-connection-string-sslmode-deprecation.md`.

- **Server Action errors (permission denied, unique-constraint violations, stale updates, and
  more) showed an opaque "Minified React error #441" screen instead of the underlying reason**
  — Next.js strips a thrown error's message at the Server Components render boundary in
  production. Fixed via a typed `AppError`/`ActionFailure` taxonomy (`lib/_errors.ts`): named
  throw sites now throw `AppError`, and `upsertXxx`/`removeXxx` (including bulk delete) catch it
  and return a value instead of letting it propagate, rendered via a new `Errors` i18n
  namespace. A genuine DB-level unique-constraint violation (`P2002`) is now also converted to
  `AppError('CONFLICT', ...)` instead of surfacing as an uncaught exception. Org isolation
  violations continue to surface as `NOT_FOUND`, never "permission denied" (would leak that the
  record exists in another org). See `docs/knowledge/error-message-framework.md`.
- **`get<Entity>ChunkForExport()` silently exported zero rows (a `200` with an empty CSV body,
  not an error) for an `X-API-Key`-only caller with genuine `read` permission** — one of its two
  permission-check branches resolved the acting user from the session cookie instead of the
  already-authenticated actor, so a caller with no session cookie always resolved to no
  permissions. Both branches now use the same resolved `userId`. See
  `docs/knowledge/multi-tenancy-and-permissions.md`.
- **`FormUpsert`'s readonly-field display was type-blind**, showing a relation as a raw FK id
  with a nonexistent i18n key instead of its resolved label (enum/date/boolean/image readonly
  fields were also affected, though only cosmetically). Now reuses `FormView`'s existing
  per-type display dispatch; an `x-readonly-fields` entry that doesn't resolve to an actual
  property now fails at generation time instead of silently leaving the field editable. See
  `docs/knowledge/readonly-field-form-rendering.md`.
- **Generated approval-flow Cypress tests used unscoped, page-wide selectors that could match
  more than one row** — a "re-submit a rejected request" test's `[aria-label="Re-submit"]`
  lookup matched every rejected `approval_request` row when an entity has more than one
  applicable `approval_flow`, and a related, previously-invisible bug surfaced while fixing it:
  `helper_context()`'s per-dependency loop reused the loop variable name `title`, permanently
  overwriting the entity's own title for the rest of the function once more than one FK pointed
  at the same target — corrupting the seeded approver-role name text the newly-scoped selector
  now actually checks. Both are fixed; the sibling `Approve`/`Reject` selectors in the same
  tests carry the identical unscoped-selector hazard and are noted as a follow-up, out of this
  fix's scope. See `docs/knowledge/testing-cypress.md`.
- **An org-scoped entity's `organization` relationship can now be declared optional, without
  breaking CREATE, making org-less rows invisible, or leaving them permanently un-updatable.**
  Declaring the relationship optional exposed four separate sites that assumed it was always
  set: the CREATE-path membership check (a real `next build` compile error once the value could
  be `string | null`); every generated read/write scope filter, which never matches SQL `NULL`
  (making an org-less row invisible to every actor including its own creator); the
  update/delete existence check (thrown `Not found` even for the row's own creator); and
  cross-entity global search. All four are now covered by a shared `org_relationship_optional`
  NULL-admission flag applied everywhere the current model's own org scoping is checked. A
  required-org entity's generated output is unaffected. See
  `docs/knowledge/org-optional-entity-support.md`.
- **A generated "edits with mixed changes" test for a `user`-FK primary field could select a
  row that was never actually seeded**, failing the autocomplete assertion — the edit path
  wasn't routed through the same dependency populator the create path already used for this
  field shape. Now routed consistently. See
  `docs/knowledge/edit-test-fk-primary-target-uniqueness.md`.
- **A generated Cypress test's per-entity `callIndex` uniqueness counter persisted for the life
  of the Cypress plugin process instead of resetting per test case**, so two `it()` blocks in
  the same spec calling the same populate helper could get different, test-order-dependent
  values and fail. A reset task is now called at the top of every generated spec's `beforeEach`
  (desktop, mobile, and API). Hand-written specs calling the same populate functions are not
  automatically covered — see `docs/knowledge/cmd614-test-data-uniqueness-design.md` §6.2.
- **`api_import_route.ts.jinja2` could reference `formatLabelValue()` with no import once a
  composite labelField segment needed date/time formatting, breaking the TS build** — a static
  read of the Jinja2 source can't see that the spliced-in label expression calls it. The import
  is now gated on the same `has_format` signal 7 other templates already use for it. Also fixed
  in the same file: a misplaced `eslint-disable-next-line` comment that silently suppressed
  nothing. See `docs/knowledge/cmd607-generator-lint-debt-fix.md`.
- **Generated UI test scaffolding no longer tries to fill an `x-server-value` field through the
  form** — two code paths generated a fill command against a field that's always excluded from
  form input by design, failing the test outright. See
  `docs/knowledge/x-server-value-actor-delegation.md`.
- **A generated test helper's find-or-create block gave `create()` a composite-labelField
  `include` but not the paired `findFirst()`**, a latent type error invisible to every gate
  (Cypress support files aren't type-checked). Both call sites in all 5 affected template
  shapes now get the same conditional include. See
  `docs/knowledge/composite-labelfield-helper-findfirst-include-mismatch.md`.
- **CSV import of an entity with a required internal bridge FK (e.g. `approvable_id` on an
  `x-approval` entity) was broken in two stages of the same underlying gap.** The CSV
  CREATE-feasibility gate wrongly counted a bridge FK as an unfillable required column, forcing
  the entire generated import route to the "not supported" stub for such an entity — fixed by
  excluding bridge FKs from that gate, the same way they're already excluded from CSV export.
  That in turn exposed a second gap: the commit-time CREATE path built its Prisma `create()`
  call from dry-run data alone, bypassing the auto-create-bridge-FK mechanism the normal
  service function already uses, so commit still failed with a Prisma validation error after a
  dry run had already reported success. Both are fixed; entities without an auto-create
  one-to-one relation are unaffected. See
  `docs/knowledge/create-feasible-internal-bridge-fk-fix.md` and
  `docs/knowledge/import-create-missing-bridge-fk-fix.md`.
- **CSV import's dotted/composite-label FK lookup left `organization`-as-lookup-target
  completely unfiltered** — a CSV row could name any organization in the system, not just one
  the actor belongs to, and have it resolve and get attached. Now filtered to the actor's own
  associated organizations. See `docs/knowledge/csv-import-dotted-fk-org-filter.md`.
- **`approval_flow.preceded_by`/`followed_by` rendered a different label on the View page than
  on the Edit page for the same row** — the legacy mechanism causing the mismatch is removed
  entirely; both pages now render the same composite label via the existing shared helper.
  Self-referential many-to-many searches for this field now also narrow candidates to the same
  `entity_name` as the record being edited, since same-`entity_name` approval chains are an
  intentionally supported configuration (the narrowing half is covered by
  `docs/knowledge/same-entity-validation-socket.md`).
- **Generator-side lint debt invisible to CI** (CI's Lint job runs before `generate-code`, so
  it never saw output-only warnings): 83 eslint warnings across a Chai-assertion false
  positive, three dead-binding bugs in two templates, and 22 warnings from scattered scenario
  branches — reduced to 5 (pre-existing, out of scope). See
  `docs/knowledge/cmd607-generator-lint-debt-fix.md`.
- **`x-reservation` test-helper generation only ever resolved the pool entity's criteria-field
  FK, silently omitting any other required FK on the pool entity**, failing test seeding with a
  missing-required-column error for any pool entity with an extra required FK. All three
  affected generated-test code paths now resolve the pool entity's required FKs generally,
  including transitive chains. Entities whose pool has no extra required FK are unaffected. See
  `docs/knowledge/x-reservation-pool-entity-extra-fk-fix.md`.
- **A field with a dynamic Prisma `@default(...)` (e.g. `now()`) or an ignored static default
  (number/boolean/plain-string) silently lost that default on the "new" page when left
  untouched** — for a non-nullable `DateTime @default(now())` column this crashed `create()`
  outright; the others silently discarded the schema's declared default. The "new" page now
  seeds a writable default for all four field classes. Also fixed a related bug where a
  legitimate `0` default could be blanked. See `docs/knowledge/writable-default-value-fix.md`.
- **`npm run cleanup`'s defaults deleted write-once stubs while leaving true orphans behind,
  and running it right after `generate-code` silently deleted the entire just-generated tree**
  (every file hash-matches the fresh manifest and reads as pristine-deletable) — `cleanup` now
  defaults to `--prune-orphans --keep-stubs` and warns when run within a minute of generation;
  correct order is `cleanup` → `generate-code`, not the reverse. Also fixed: a bridge-child
  entity's `x-bridge` declaration was silently dropped when combined with `x-generate`, which
  would have skipped its `BridgeGrid.tsx` generation (no current consumer combines the two).
  See `docs/knowledge/cleanup.md` and `docs/knowledge/schema-restructuring-build-order.md`.

- **Generated Cypress test fixtures could crash or click the wrong row for entities with a
  self-referential FK** — a self-ref dependency record's create call had no find-or-create
  guard, so calling the populate helper more than once in the same spec could duplicate the row
  and trip a `@@unique` constraint; a substring-based row lookup could also click a self-ref
  decoy sharing a name prefix with the record under test. Both fixed: existing rows are now
  reused, and self-referential entities use an anchored exact-match lookup. See
  `docs/knowledge/self-ref-dep-fixture-unique-collision.md`.
- **`x-generate.invalidate` enabled with no handler/module produced code that could not
  build.** A write-once stub (`lib/{entity}/invalidate_handler.ts`) now throws a clear,
  actionable error until a human implements real invalidate logic — no default soft-delete
  behavior is introduced. A later regression made this same stub call
  `prisma.<model>.update()` unconditionally even for a model with no `invalidated_at` column,
  breaking the build again; the stub now only emits that default update when the column
  actually exists, falling back to the original throw otherwise. See
  `docs/knowledge/invalidate-no-handler-write-once-stub.md`.
- **Item-master entity naming was silently hardcoded to `product`/`product_id` throughout the
  ledger/split generator**, silently disabling several checks (including rendering an
  always-undefined property access) for any consumer naming its item-master entity or pool
  location/lot/expiration columns differently. `x-ledger-entities.<domain>` gains four new
  **required** keys (`itemField`, `locationField`, `lotField`, `expirationField`, no defaults —
  a domain missing any fails loudly). **Breaking schema-config change**: an existing consumer
  already declaring `x-ledger-entities` must add these four keys before its next
  `generate-code` run. See `docs/knowledge/appendix/inventory-reservation-split.md` §7-8.
- **Ledger row's location column is an id-FK, not a denormalized display string** — every
  write is a plain id copy from the pool entity, with no reverse string-to-row lookup anywhere.
  The FK is `onDelete: Restrict`; renaming a location remains possible, with `x-audit: true`
  recording who renamed it and when. See
  `docs/knowledge/appendix/inventory-reservation-split.md` §7.1-7.2 and
  `docs/knowledge/appendix/cmd562-location-id-fk-consumer-migration.md`.

- **`npm run cleanup` could wipe every translated `messages/ja.json` entry** — it deleted
  every Fields/EntityLabel/Nav key for any entity in the passed schema, including entities
  still in production use. `cleanup.py` no longer touches `messages/*.json` at all;
  `generate-code` now also warns when a freshly-added key was added to a non-English locale
  file, so a partial translation gap is visible. See `docs/knowledge/i18n-locale-routing.md`.
- **Re-submitting via the (since-retired) dedicated resubmit action/route never notified the
  approver** — that path was retired later in this cycle (see the edge-trigger entry under
  Changed above); today's ordinary-edit resubmission always creates a fresh row and notifies
  normally, per `docs/knowledge/appendix/approval-flow.md` §16.4/§16.6.
- Separately (still true today): a related payload bug — rejection notification's `status`
  field hardcoded to `'rejected'` even for a `terminal_rejected` outcome — is also fixed.
- **Fixed `migrate:deploy` running through Neon's pooled connection instead of a direct one**
  — Prisma's migration engine needs a session-scoped advisory lock a transaction-mode pooler
  doesn't guarantee. `prisma.config.ts` now prefers a new `DIRECT_URL` env var; **on Vercel
  specifically, config loading now throws if `DIRECT_URL` is unset.** GCP Cloud Run and
  local/CI are unaffected. See `docs/knowledge/prisma-direct-vs-pooled-connection.md`.
- **Fixed two generated Cypress scaffold bugs**: a form with 2+ DataGrid children could fail
  with a scroll-into-view element-count error (unscoped selectors matched every grid on the
  page); and DataGrid-child date/date-time/time edit cells rejected every typed value (wrong
  date format for the browser's native input). See `docs/knowledge/testing-cypress.md`.
- **Generated test helpers' `populate*Data`/`populate*FullData` silently shared one
  FK-dependency row across repeated calls in the same test, entangling logically independent
  scenarios** — both find-or-creates are now unconditional `create()`s with a per-entity
  `callIndex` counter, and dependency-record names switched from a suffix that collided
  byte-for-byte with the loop's own rows (`'Test {Title} 2'`) to a letter-indexed one
  (`'Test {Title} A'`/`'B'`). Generated fixtures are unaffected in form; the isolation matters
  for hand-written specs calling the same populate function more than once. See
  `docs/knowledge/cmd614-test-data-uniqueness-design.md` §3-4.4.
- **Fixed `exactRe()`'s exact-match Cypress helper being gated to only 2 self-referential
  entities**, even though the substring-collision problem it guards against isn't specific to
  them — widened to all entities. Also re-anchored two post-render cleanup helpers that had
  silently stopped firing after an earlier edit (see
  `docs/knowledge/cmd607-generator-lint-debt-fix.md` and
  `docs/knowledge/self-ref-dep-fixture-unique-collision.md` for this helper's own design/history).
- **Fixed 4 Completion gate docs running `npm run lint` after `generate-code`**, linting ~230
  more generated files than CI's own Lint job ever checks. `npm run lint` is now the first
  Completion gate step in all four. See
  `docs/knowledge/lint-gate-must-match-ci-precondition.md`.

- **Mention-collection loops read the wrong field off the comment relation** — two code paths
  read `c.creator_id`, but the comment type only declares `creator?: { id, name, image }` (a
  compile error on any schema whose `comment_has_mention` branch actually renders). Both now
  read `c.creator?.id`. See `docs/knowledge/mention-system.md`.
- **`searchMentionUserOptions()`'s permission-denied flag never reached the client** — Next.js
  Server Actions serialize return values through the RSC flight protocol, which drops a
  non-indexed property from an array, so the picker's "suggestions unavailable" message never
  rendered even though the server correctly computed the denial. Contract changed to a plain
  `{ options, permissionDenied }` object (the identical pattern in `getters.ts.jinja2`'s
  `searchXxxOptions()` is presumed to share this bug and is flagged, not fixed, here). Also
  fixed: a test-generation gate missed the commentable one-to-one bridge form (zero generated
  mention-UI test coverage for that pattern), and a dynamic import in `lib/prisma.ts` that
  broke any Cypress Node task depending on it. See `docs/knowledge/mention-system.md`.
- **Multi-stage approval chains never notified the next approver when their turn arrived** —
  every flow's approver was notified once at request-creation time, but a follow-on flow isn't
  actionable until its preceding flow(s) are approved, and nothing told those approvers when
  that moment came. Both the server action and REST route now send a new
  `approval_order_reached` notification once a flow's ordering constraint is satisfied. See
  `docs/knowledge/notification-triggers.md`.

- **CSV import dotted-FK org filter gap**: a dotted `x-import-key` lookup on an
  organization-scoped entity's CSV import route was not itself organization-filtered — a
  same-named row owned by a different organization could resolve and get linked to the
  importing actor's record. Now org-filtered whenever the lookup target has `organization_id`;
  system-global lookup targets (e.g. `role`) are correctly left unfiltered. Covers both CREATE
  and UPDATE. See `docs/knowledge/csv-import-dotted-fk-org-filter.md`.
- **CSV import silently dropped screen-editable FK columns not declared in `x-import-key`** —
  such a column had no write path at all, and the route answered `200 succeeded` while
  discarding it; a *declared* dotted-key FK was also never rewritten on UPDATE. Every
  screen-editable FK relation with a simple labelField is now resolvable and written on both
  CREATE and UPDATE; a column with genuinely no write path (composite labelField, or
  read-only) now rejects the import with a new `UNIMPORTABLE_COLUMN` error instead of silently
  succeeding. A KEY-field null→value transition still creates a phantom duplicate row rather
  than updating in place — a separate, deliberately-unfixed limitation. See
  `docs/knowledge/csv-import-non-key-fk-write-path.md`.
- **Fixed a HIGH-severity transitive CVE (fast-uri, GHSA-7p8r-x3mc-p8w7) blocking the
  Dependency Audit gate**, plus 6 moderate advisories, via narrow non-breaking `overrides`.
  `npm audit --omit=dev --audit-level=high` now reports 0 vulnerabilities.
- **Fixed `x-approval.set_fields` documentation contradicting the implementation** (only a
  mapping form is actually accepted, not the documented list-of-`{field, value}` form) —
  corrected the doc and added a `validate_schema()` check that now rejects a non-mapping
  `set_fields` before generation runs. See `docs/knowledge/appendix/approval-flow.md`.
- **`npm run lint` now enforces a warning ceiling** (`--max-warnings 20`) after 216
  unused-vars/expressions warnings had silently accumulated behind a config gap. The ceiling
  only ever ratchets down. See `docs/knowledge/lint-warning-ceiling-ratchet.md`.
- **Fixed generated-test Decimal values being a fixed literal that overflowed narrow
  `@db.Decimal(p, s)` columns** — test values are now derived from the column's own
  `x-decimal-scale`/`x-decimal-precision`, including the all-fractional edge case. See
  `docs/knowledge/decimal-field-generator-support.md`.

## [3.0.0] - 2026-07-30

> Consolidates the feature areas added since 2.0.0: GCP Cloud Run deployment,
> an audit log viewer, GDPR/data-protection tooling, attachment display
> opt-out, a round of performance hardening, an inventory ledger with
> receiving/reservation workflows and split actions, CSV import/export,
> extended search and FK autocomplete/auto-inference, notification
> persistence, the single-file entity schema format, `nativeEnum` type
> safety, and organization-isolation enforcement. Released as a major bump
> because the performance, data-protection, audit-log, notification-
> persistence, enum-type-safety, and organization-isolation work include
> breaking changes.
> Full upgrade steps: [docs/UPGRADE-3.0.md](docs/UPGRADE-3.0.md).

### BREAKING
- **`statement_timeout` now enforced by default (soft breaking)** — the direct
  (PrismaPg) Prisma connection path (`lib/prisma.ts`) now applies a 30-second
  `statement_timeout` by default. Queries that previously ran unbounded (large
  exports, complex reports) will now fail with a timeout error if they exceed
  30 seconds. Configurable via the `STATEMENT_TIMEOUT_MS` env var; set it to a
  higher value or `0` to disable. Applies only to the direct-connection path —
  the Accelerate path (Vercel's `PRISMA_DATABASE_URL`) does not forward
  `statement_timeout` and is unaffected.
- **`pageSize > 200` now returns `400 Bad Request` (API contract breaking)** —
  generated REST API routes (`code_generator/templates/api_route.ts.jinja2`)
  previously truncated an over-limit `pageSize` query parameter to 200
  silently. They now reject it with `400 Bad Request`. Existing API clients
  that send `pageSize` above `MAX_PAGE_SIZE` (200) must cap the value
  client-side before upgrading.
- **`user.anonymized_at` column now required (soft breaking)** — the new
  `anonymizeUser()` GDPR-erasure function (`lib/compliance/anonymize_user.ts`)
  reads/writes `anonymized_at` on the `user` model. 3.0 adds the column as
  nullable. Pre-3.0 databases must add it: `prisma db push` or
  `prisma migrate deploy`. New nullable column — no backfill required (see
  [docs/UPGRADE-3.0.md](docs/UPGRADE-3.0.md)).
- **`audit_log.actor_user_id` now enforces a foreign key to `user.id` (schema
  breaking)** — `prisma/schema.prisma`'s `audit_log.actor_user` relation
  (`onDelete: Restrict`) and the matching `user.audit_logs` back-relation were
  added in `ec2cbb8` ("fix: Show audit log page", 2026-06-26), after the
  2.0.0 cut (`git log`/`git blame` confirm both fields are absent at the
  `v2.0.0` tag). Pre-3.0 schemas have no such constraint. `prisma db push` /
  `prisma migrate deploy` will fail if any existing `audit_log.actor_user_id`
  value references a `user` row that no longer exists — possible because the
  pre-3.0 schema let a `user` be deleted without touching their audit history.
  Clean up orphaned rows first, e.g.
  `UPDATE audit_log SET actor_user_id = NULL WHERE actor_user_id IS NOT NULL
  AND actor_user_id NOT IN (SELECT id FROM "user");`. Going forward, deleting
  a `user` with existing `audit_log` rows is rejected instead of silently
  orphaning them.
- **`nativeEnum` promotion for 6 previously-`Int` enum fields** — if any
  generated application read or wrote these columns using raw integer values
  rather than the generated enum constants, those values may fail Prisma's
  enum validation after upgrade. Affected fields: `approval_request.status`,
  `reaction.type`, `attachment.type`, `dashboard_widget.chart_type`,
  `dashboard_widget.stack_mode`, `dashboard_widget.group_by_bucket`. `prisma
  db push` or `prisma migrate deploy` required.
- **Notification persistence requires the new `notification` table** — the
  in-memory SSE notification store was replaced with a Prisma-backed
  `notification` table. Until the table is created, `GET
  /api/notifications` and `POST /api/notifications/mark-read` throw and
  return `500` to every logged-in user (the bell icon is on the shared
  header); notification writes fail silently instead. `prisma db push` or
  `prisma migrate deploy` required.
- **Organization-scoped mutation paths now deny cross-org access** —
  generated API routes and server actions for org-scoped entities previously
  authorized update/delete/CSV-import-update purely via
  `creator_id`/`assignee_id`, without checking organization membership,
  allowing a user with `general.update`/`general.delete`/`general.import` to
  act on another organization's record by ID. Cross-organization requests
  now resolve to a deny (`404` on API routes, silent no-op on session
  actions). No schema change; only bites a deployment whose client or test
  code depended on the old (permissive) cross-org behavior.
- **nativeEnum member names normalized to lowercase snake_case** —
  `ApprovalRequestStatus` (`Pending`/`Approved`/`Rejected`/`TerminalRejected`
  → `pending`/`approved`/`rejected`/`terminal_rejected`) and `ReactionType`
  (`Like`/`Love`/`Laugh`/`Surprised`/`Sad` → lowercase) are the only two
  PascalCase nativeEnum types app-generator itself ships; an inventory
  across the full default schema + the app-template consumer schema found
  lowercase snake_case already the established majority (16/20 nativeEnum
  types, 61/80 members). `code_generator/validate.py` now rejects any
  nativeEnum member that isn't lowercase snake_case at generation time.
  Existing consumer data must be migrated — see
  [docs/knowledge/enum-member-naming.md](docs/knowledge/enum-member-naming.md)
  for the naming rule, rationale, consumer-impact list, and the exact
  migration SQL (verified against an isolated test database seeded with
  pre-migration rows).
- **`db:seed-tenant` now requires `SEED_ADMIN_EMAIL`/`SEED_ADMIN_PASSWORD`
  under `NODE_ENV=production`** — `scripts/seed-tenant.ts`
  previously seeded the bootstrap admin as `admin@example.com` /
  `password123` with a fixed `api_key` literal unconditionally; since
  app-generator is a public repo, any production deployment provisioned
  without a separate manual rotation shipped with a publicly known admin
  login. Every production-equivalent entry point (`vercel-build`,
  `build:full`, GCP's `gcp-seed.sh`) now fails fast unless both env vars are
  set, and always mints a fresh random `api_key` instead of the literal.
  `test`/`development` are unaffected — the fixed defaults are unchanged, so
  existing Cypress/vitest fixtures pinned to them keep working. See
  [docs/knowledge/seed-baseline-credential-hardening.md](docs/knowledge/seed-baseline-credential-hardening.md)
  for the required env vars and the remediation runbook for a deployment
  already seeded with the old defaults.

### Added
- **GCP Cloud Run deployment** (`x-cloud` annotation, opt-in — disabled unless
  `enabled: true` and `provider: gcp` are both set explicitly) — **Vercel
  remains the default deployment target when `x-cloud` is unset**; this adds
  GCP Cloud Run as a second, opt-in target, alongside:
  multi-stage/non-root/`HEALTHCHECK` `Dockerfile`, `.dockerignore`,
  `next.config.ts` `output: 'standalone'`, a GCS Signed URL upload route
  (overrides the default Vercel Blob route), a V4 Signed URL proxy route, and
  `proxy.ts` header rewriting so Cloud Run's internal `:8080` port never leaks
  into a redirect `Location` header. Idempotent environment automation scripts
  (`scripts/gcp-env.sh`, `gcp-setup.sh`, `gcp-deploy.sh`, `gcp-seed.sh`,
  `gcp-teardown.sh`) provision Cloud SQL/service account/Upstash/Secret
  Manager/GCS and drive build+migrate+deploy. See
  [docs/knowledge/gcp-automation-design.md](docs/knowledge/gcp-automation-design.md).
  Pure opt-in — zero impact on existing (Vercel-default) apps.
- **Audit log viewer** — `app/[locale]/audit_log/page.tsx`, a schema-agnostic
  read-only viewer over the `audit_log` model. `lib/audit_log/getters.ts`
  resolves the actor user via FK join, restricts the raw `metadata` JSON to the
  admin-only detail page, and paginates via `CardListPagination`. The
  `audit_log` model's core columns (id/actor_user_id/action/target_table/
  target_id/metadata/created_at) predate 2.0.0, but the `actor_user` relation
  it's joined through is new in 3.0 — see BREAKING above.
- **Data protection / GDPR compliance** — `x-pii` annotation (`direct` /
  `sensitive` / `indirect` classification), `anonymizeUser()` scrub function
  (irreversible, transactional, preserves referential integrity), `x-gdpr-mode`
  (model/field-level `internal` / `consumer` / `both` data-subject-scope
  classification — validated by `code_generator/validate.py` but not yet read
  by any codegen template, so it has no effect on generated code in 3.0),
  AES-256-GCM at-rest attachment filename encryption
  (`lib/compliance/attachment_name_crypto.ts`), and `x-mention` user-mention
  parsing in comments.
- **Attachment display opt-out** — `AttachmentSection` (`components/_standard/`)
  gains `showImages` / `showFiles` props (both default `true`) so image/file
  previews can be hidden per entity independently.
- **Performance hardening** — automatic FK index coverage
  (`scripts/add_required_indexes.py`, generator demo schema grew from 18 to 36
  indexes), a generated pg_trgm GIN index script
  (`scripts/create-gin-indexes.sql`, kept outside `prisma/schema.prisma` to
  avoid a `prisma migrate dev` drift loop), and a `SearchOpts.count: false`
  opt-out that skips both `COUNT(*)` queries in cross-entity search
  (returns `total: -1`).
- **Inventory ledger with `x-ledger-source`** — `inventory_transaction`
  ledger entity and `transactionable` bridge generated when a ledger
  top-level declaration is present in `json_schema.yaml`. Annotate a
  receiving-receipt line or billing-detail entity with `x-ledger-source`
  to emit write / adjust / move stub templates (`ledger_write_stub.ts`,
  `ledger_adjust_stub.ts`, `ledger_move_stub.ts`).
- **Receiving workflow** — top-level `ledger` / `transactionable` / `pool`
  entity declarations and `receiving_confirm_route.ts` generated for
  receiving-receipt schemas. Replaces the `x-receiving` mechanism removed
  earlier in the 3.0 development cycle.
- **Reservation ledger-transaction migration** — `x-reservation`'s internal
  state tracking migrated from slot-based to ledger-transaction strategy;
  each reservation records an `inventory_transaction` row for audit
  fidelity. `x-reservation` is scoped to exactly two roles: inventory
  allocation (`count` mode) and specific-resource reservation (`item`
  mode, e.g. a hotel room). Lifecycle transitions (approve/reject) for the
  entity that owns the reservation go through the generic Approval Flow
  System (`x-approval`) instead of a bespoke reservation-lifecycle
  mechanism — see **Removed** below for the `x-reservation.actions`
  sub-feature this supersedes.
- **Terminal rejection with `x-readonly-fields`** — annotate fields with
  `x-readonly-fields` to prevent edits after an entity reaches a terminal
  rejected state. `on_rejected_dispatch.ts` and `service_after_reject_stub.ts`
  are generated as once-stubs for custom post-rejection logic (not overwritten
  on `generate-code` re-runs). `rejection_reason` is wired into the reject
  route automatically.
- **Rejection event dispatch** (`on_rejected_dispatch`) — the `reject` API
  route fires `on_rejected_dispatch.ts` after a terminal rejection, enabling
  downstream logic such as notifications or inventory adjustments. Paired with
  `service_after_reject_stub.ts` for application-level customization.
- **Split action (`x-splittable`)** — annotate an entity with `x-splittable`
  to generate `SplitActionSection` (UI component) and `split_action_route.ts`
  (API). Enables lot-level split operations from the list or edit page without
  requiring a custom route.
- **CSV Export** — per-entity export route (`api_export_route.ts.jinja2`)
  generated when `x-generate.export: true` (default `true`). Exported columns
  match the entity's view-page field set; individual fields opt out via
  `x-generate.export: false` on the field declaration.
- **CSV Import** — user CSV import route (`api_import_route.ts.jinja2`) and
  `ImportModal.tsx` component generated when `x-generate.import: true`.
  Batch-processes rows server-side; access controlled via the `permission.import`
  grant per entity.
- **Search — child entities without a dedicated page** — entities with
  `x-page: false` now appear in global search results; hits resolve to the
  parent entity's edit page (method②). Previously only top-level entities
  appeared in search results.
- **FK Autocomplete custom filter hook** — `autocomplete_filter_stub.ts.jinja2`
  generated per entity for narrowing autocomplete and list results beyond the
  built-in permission filter. Wired into `SplitActionSection`'s FK context
  automatically.
- **FK scalar auto-inference** — FK scalar columns (e.g. `organization_id`)
  no longer need to be declared explicitly in `json_schema.yaml`; the generator
  derives them from Prisma relation properties, reducing per-entity schema
  verbosity.
- **`x-approval-lines` helpers** — annotate an approvable entity with
  `x-approval-lines` to generate pre-create / post-create helper functions that
  wire approval-line entities to inventory ledger operations.
- **Notification persistence** (DB-backed, cursor-based polling) — in-memory
  SSE notification store replaced with a Prisma-backed `notification` table.
  Cursor-based DB polling delivers unread notifications reliably across server
  restarts. See BREAKING above — the new table requires `prisma db push` on
  existing databases.
- **Single-file entity format** (`_detail` suffix retired) —
  `json_schema.yaml` entity declarations no longer require a paired `*_detail`
  block; the generator derives field types directly from the Prisma schema.
  `build_user_schema.py`'s Prisma-derivation pipeline updated accordingly.
- **enum type safety — `nativeEnum` promotion** — 6 previously-`Int` enum
  fields promoted to Prisma `nativeEnum`; generated code gains compile-time type
  checks. See BREAKING above for the affected fields and migration steps.
- **Organization isolation enforcement** — generated API routes for org-scoped
  entities deny create / update / delete across organization boundaries. A
  session-lookup miss in an org-filtered query now returns an explicit deny
  rather than a silent miss. See BREAKING above — a client or test relying on
  the old cross-org behavior will now be denied.

> **Backward compatibility**: GCP deployment and attachment display opt-out
> are non-breaking (pure opt-in / default-preserving). FK index coverage
> (`scripts/add_required_indexes.py`), the pg_trgm GIN index script
> (`scripts/create-gin-indexes.sql`), and the `SearchOpts.count: false`
> COUNT(*) opt-out are additive only and backward-compatible. The audit log
> viewer page itself adds no required input, but it surfaces data through a
> relation that is a breaking schema change — see BREAKING above. All eight
> items in **BREAKING** above require action before upgrading a pre-3.0
> deployment — see [docs/UPGRADE-3.0.md](docs/UPGRADE-3.0.md).

### Fixed
- **Non-idempotent Cypress spec generation for enum labels** — `generate-code`
  used to feed `messages/en.json`'s existing content straight into the
  Cypress spec label lookup. A first run against a project with an
  incomplete/missing translation section produced specs with raw enum
  values (e.g. `'pie'`) baked in, while the same schema on a later run (once
  the file had been filled in) produced humanized labels (e.g. `'Pie'`) —
  and the raw-value run's specs no longer matched what the app actually
  renders, failing with `Expected to find content: 'pie' ... but never
  did`. `generate()` now always computes the schema-derived label defaults
  first and overlays any existing file values on top (file wins), so both
  runs agree and a consumer's custom translation is still honored. See
  `docs/knowledge/generate-code-idempotency.md`.

### Removed
- **`x-reservation.actions` sub-feature (2026-07-30 ruling)** — the declarative
  `ship` / `release` / `cancel` lifecycle-action mechanism under `x-reservation`
  (`reservation_actions.ts` generation, per-action
  `app/api/{parent}/[id]/actions/{ship,release,cancel}/route.ts` handlers, and the
  `ReservationActionButtons` UI component) has been removed. `x-reservation` is
  retained, scoped to exactly two roles: (1) inventory allocation (`count` mode) and
  (2) specific-resource reservation (`item` mode, e.g. a hotel `room`). Approval/
  rejection lifecycle for the owning entity goes through the generic Approval Flow
  System's `approve` / (terminal) `reject` instead (`x-approval`). No entity in the
  default schema or any known consumer schema ever declared an `actions` block, so
  this closes zero generated-output diff for existing apps — confirmed by comparing
  `generate-code` output before/after this change (identical). `code_generator/
  validate.py` now hard-rejects any schema that still declares `x-reservation.actions`.
  See [docs/knowledge/appendix/inventory-reservation-split.md](docs/knowledge/appendix/inventory-reservation-split.md)
  §1.1.

## [2.0.0] - 2026-06-25

> Consolidates the unreleased 1.5 feature set and corrects two breaking changes
> that shipped silently in 1.4 (comment reactions) and 1.5-dev (approval
> dispatch). Released as a major bump rather than patches because 1.5 was never
> announced. Full upgrade steps: [docs/UPGRADE-2.0.md](docs/UPGRADE-2.0.md).

### BREAKING
- **`reaction` model now required** (comment reactions, static since 1.4) — the
  comment-reaction code (`app/api/comment/[commentId]/reactions/toggle/route.ts`,
  `lib/db_table/actions.ts`, `CommentReactionBar.tsx`) calls `prisma.reaction.*`
  unconditionally, but the generator did not emit the model, so 1.3-era schemas
  failed to build. 1.4 adds `reaction` (+ `user`/`comment` relations,
  `@@unique([comment_id, user_id, type])`, indexes). Pre-1.4 databases must add
  the table: `prisma db push`, or `docs/sql/2.0-reaction.sql`. New empty table —
  no backfill.
- **`approvable.approved_at` column now required** (approval dispatch) —
  `approve/route.ts` and `lib/approval_request/actions.ts` read/write
  `approved_at` unconditionally as the fire-once idempotency flag, but the
  generator did not emit the column. 2.0 adds the nullable column. Pre-2.0
  databases must add it (`prisma db push`) and run the already-approved backfill
  so historical items are not re-dispatched: `docs/sql/2.0-approved_at-backfill.sql`.
- Both are additive (new table / new nullable column / new indexes), so
  `prisma db push` applies them without data loss. Verified non-breaking back to
  1.0 once present.

### Added
- **Cross-entity full-text search** (`x-generate.search: true`) via PostgreSQL FTS + pg_trgm + pg_bigm:
  - `GET /api/search` REST endpoint generated when searchable entities exist; UNION ALL query across all opted-in entities with tenant and permission filters applied per entity
  - `app/[locale]/search/page.tsx` global search UI (mobile-responsive client component) with search box, entity-type chip per result, snippet, and "View details" link
  - Facets — per-entity hit counts returned in `facets` field; rendered as filter chips above results
  - Snippet highlight — `ts_headline` output with XSS-safe `<<<`/`>>>` markers converted to `<mark>` tags in the UI
  - `text_fields` auto-derivation from entity properties: excludes PKs, FKs (`*_id`), enum fields, CUID-pattern strings, date/URI formats, and `x-search: false` opt-outs; entities left with no text fields are skipped from UNION
  - Authorization reuse: search WHERE clauses use the same `build<Entity>AccessWhere` / `RichPermissions` logic as list pages — no separate permission configuration needed
  - `x-audit: true` entities default to `search: false` (audit-safe by default); opt in with `x-generate.search: true`
  - `x-search.org_id_field` hint for entities where the organization key is not `organization_id` (e.g., `organization_detail.id`)
  - Global header search icon linking to `/search` (authenticated users only); i18n keys `Header.search` / `Header.searchAriaLabel`
- **Approval event dispatch** (DP-1~4) — post-approval hooks fired on `approve`:
  - `approvable.approved_at` DB timestamp flag for fire-once idempotency (prevents re-firing on re-approval)
  - `x-approval.on_approved.set_fields` — arbitrary field updates performed at approval time; integer/enum target fields receive the correct integer index (not a label string)
  - `x-approval.on_approved.emit_hook` — generated `service_after_approve.ts` once-stub for custom post-approval logic (not overwritten by `generate-code` re-runs)
  - `on_approved_dispatch.ts` generated per approvable entity; wired into both the API key (`approve/route.ts`) and server-action (`actions.ts`) approval paths

### Changed
- **`x-ui.rows`** — textarea row count is now schema-driven for any string field via `x-ui.rows: N` in the schema; previously only `description` fields had a hardcoded 4-row default
- **`x-ui.width`** — control form-field width on desktop; integer = 1–12 grid columns, string = literal CSS; mobile always 100%
- **Mobile header** — Setting link and Sign Out button hidden on mobile (`md:hidden`) to prevent header overflow; a mobile-only account section (Setting + Sign Out) added to the sidebar drawer with an `<hr>` separator

### Fixed
- Approval flow: the code generator updated to generate service_after_create.ts stub with approval requests for entities using approval flow

> **Backward compatibility**: Cross-entity search is opt-in per entity (`x-generate.search: true`). Approval event dispatch requires `x-approval.on_approved` in the schema to activate. **Correction:** the pre-release 1.5 note claimed "no breaking changes" — that was wrong. Upgrading a pre-2.0 database requires the additive schema changes listed in the **BREAKING** section above; see [docs/UPGRADE-2.0.md](docs/UPGRADE-2.0.md).

## [1.4.0] - 2026-06-18

### Added
- **Comment reactions** — reaction buttons on comment threads:
  - Integer-enum reaction kinds backed by named constants (`reaction_constants.ts`)
  - Per-comment toggle endpoint generated (`/api/comment/{commentId}/reactions/toggle`)
  - Batched reaction aggregation (single grouped query) and parent-owner read authorization
  - `CommentReactionBar` rendered inline within comment threads
- **Generalized bridge pattern** — the bridge mechanism previously dedicated to comments and attachments is now a reusable, schema-level relationship capability:
  - Real one-to-one relations via an internal through-table (`<model>able`) — no extra FK columns on the parent, and parent autocomplete is preserved
  - Internal bridge tables are omitted from the JSON schema output
  - Parent-label resolution (`labelField` → `x-display` primary → fallback), parent-context-only child creation, read-only parent fields on child forms, and child `DataGrid` lists on parent edit pages

### Changed
- **Wrapper components (round 2)** — auto-generated code no longer depends on MUI directly. Generated components import shared `App*` wrappers from `components/ui/` instead of `@mui/*`:
  - Hybrid wrapper API; `sx` confined to wrapper internals; icons referenced by name; public prop types defined independently of MUI
  - Outcome: MUI imports eliminated from generated output (provider setup excepted)
- **UI improvements** — consumer-grade default styling for generated apps: refreshed theme tokens (header / sidebar / footer), MUI palette and typography (Inter / Noto Sans JP), rounded surfaces, and responsive list/card layouts

> **Backward compatibility**: ~~Non-breaking from v1.3. Existing schemas work unchanged; comment reactions and the generalized bridge are opt-in. No breaking changes.~~ Comment reactions feature turned out to be breaking. See changelog for 2.0.0.

## [1.3.0] - 2026-06-10

### Added
- **Dashboard charts** — full chart rendering is now generated for entities with `x-display.dashboard: true`:
  - Chart types: `column`, `bar`, `line`, `pie` (string discriminator in schema via `chart_type`)
  - Stacking modes: `grouped`, `stacked`, `standardized` with `series_field` support
  - Timestamp bucketing and typed multi-condition filters (number / datetime)
  - CSV and Excel export per chart widget
  - REST aggregate endpoint (`/api/{entity}/aggregate`) generated alongside CRUD endpoints
  - Audit FK columns (`creator_id` / `updater_id`) added to dashboard catalog
- **Inventory reservation** (`x-reservation`) — schema-level opt-in for capacity and inventory management:
  - `mode: count` — conditional `UPDATE` on a numeric counter column (e.g., purchase order quantity reservation)
  - `mode: item` — row-level lock via a per-entity `inventory_allocation` bridge table
  - Schema validation enforced at `validate.py` with pytest coverage
  - E2E Cypress test generator templates for reservation flows
- **Integer enums** — `type: integer` fields with `enum` (string label array, values correspond to array indices) emit integer `Int` columns in Prisma (e.g., `status Int @default(0)`); dashboard fields (`chart_type`, `stack_mode`, `group_by_bucket`) migrated to integer enum
- **Wrapper component architecture** — per-entity generated components now use shared wrappers from `components/_standard/` (statically provided; not overwritten by `generate-code` re-runs):
  - Phase 1: `page_list` wrapper + `components/ui` scaffold
  - Phase 2: `FormUpsert` / `FormView` field wrappers
  - Phase 3: relation and accordion wrappers
  - Phase 4: `FormView` detail shell

### Fixed
- Optional primary FK now correctly included in `populateData` and POST body generation
- Read-only list correctly rendered for one-to-many with independent children and mandatory FK from child to parent
- E2E test regression introduced by integer enum migration resolved
- `Prisma.raw` removed from dashboard aggregation; native Prisma query builder used throughout
- `generate-code` now respects schema-defined default for integer enum fields in child-grid `createNew`

> **Backward compatibility**: Non-destructive from v1.2. Old schema is still usable as it is.
> `x-reservation`: New notation is necessary only if new features are used
> No Breaking Changes

## [1.2.0] - 2026-06-04

<!-- Security tracking: upstream-pending vulnerabilities -->
<!-- D1: prisma -> @hono/node-server (CVSS 5.3) - awaiting upstream fix -->
<!-- D3: cypress -> qs DoS (CVSS 5.3) - awaiting upstream fix in cypress -->

### Added
- Virtual display columns: fields that do not exist in `properties` under `x-display.table` can now be declared as display-only columns (virtual columns).
  Value supply is handled by a per-entity async bulk resolver in `lib/{entity}/virtual_resolvers.ts` (`resolveVirtualColumns(rows)`), and generate-code does not overwrite existing files.
  When custom logic is absent, the default is an empty string.
- Virtual resolver guide: recorded the spec of the async/bulk/per-entity single-file resolver in `docs/knowledge/virtual-resolver-guide.md`

### Fixed
- Deep labelField Prisma include merge: fixed the issue that relations with nested `label_field` are not merged correctly (commit 7aab3c9).

## [1.1.0]

### Added
- Default-deny authorization: new users start with zero permissions; Administrators
  must explicitly grant entity-level permissions via the Permission management UI
  or `db:grantAllPermissions` script. Role-based access control is enforced at the
  API layer (`lib/authz.ts`).
- Multi-factor authentication (MFA) via TOTP:
  - Time-based one-time password (TOTP) support
  - AES-256-GCM encrypted secret storage
  - 8 recovery codes generated at enrollment, stored as bcrypt hashes
  - Self-service enrollment UI at Settings → Security (`/setting/mfa`)
