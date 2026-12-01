# API keys: several per user, limited to roles

## What this is

Issue #1124. A user can hold several API keys. Each key either uses every permission of its user, or is limited to
some of the user's roles. Keys are rows of `api_key` (`prisma/schema.prisma`); a key is stored only as its SHA-256
hash ([api-key-hashing.md](api-key-hashing.md)) and may expire ([api-key-expiry.md](api-key-expiry.md)). The design
record is `planning/api-key-role-scope-design.md` in app-generator-project-docs.

| Column of `api_key` | Meaning |
|---|---|
| `user_id` | The owner. Deleting the user deletes the keys (`onDelete: Cascade`). |
| `name` | Label chosen by the owner, at most 100 characters. |
| `key_hash` | Lowercase-hex SHA-256 of the key. Unique; the lookup column. |
| `key_hint` | `mk_` and the first 6 hex characters (24 of 256 random bits), shown to tell keys apart. `(migrated)` for a key moved from the single-key column. Never used to find or verify a key. |
| `restricted` | `false`: every permission of the user. `true`: only `roles`. |
| `roles` | Roles the key is limited to (implicit many-to-many `_ApiKeyRoles`). Empty for an unrestricted key. |
| `issued_at`, `expires_at` | Issue time; optional expiry (`null` = never). |

`api_key` is not in `code_generator/json_schema.yaml`: no generated form, REST route, CSV import or export, search or
OpenAPI schema can read or write it. Keys are managed only through the account settings page.

`audit_log.api_key_id` holds the key a request authenticated with, on every audit row the request writes (`null` for
a session, a mobile access token and events outside a request). It is a plain id without a foreign key, so the row
keeps it after the key is revoked.

## What a key may do

| Key | Permissions |
|---|---|
| `restricted = false` | Every permission of the user, now and later: a role given to the user later applies to the key, a role taken away stops applying. The same as a session. |
| `restricted = true` | Only the roles associated with the key **that the user still holds**. `Creator` and `Assignee` count as held by every user and apply only when associated. Global permission rows (`role_id = null`) do not apply. |
| `restricted = true`, no such role | **No permission at all.** Every operation is refused (403). It never falls back to every permission. |

The mode is a column of its own because "no role means every permission" would turn a limited key whose roles were
all removed into a key with every permission. `restricted` is set by the owner only; removing roles never changes it.

### Where it is enforced

`authenticateApiKey()` (`lib/api-auth.ts`) finds the key by its hash, refuses it when expired or when its user is
invalidated or erased, and records `{ userId, apiKeyId, restricted }` in the request scope (`setApiKeyScope()` in
`lib/_request_scope.ts`, an `AsyncLocalStorage` store). Everything below reads it from there, so generated routes and
Server Actions reused by REST routes (`withActor()`) need no change.

- **Permission rows.** `getPermissionRowsForUser()` (`lib/authz.ts`) asks, for a restricted key, only for the rows of
  roles the user belongs to *and* the key is associated with, plus Creator / Assignee rows when associated. Every
  permission check (`getModelPermissions`, `requireApiPermission`, `requireApiRecordPermission`, `canAccess*`) and
  cross-entity search go through it.
- **Role-membership checks no permission row expresses.** `actorHoldsRole(userId, roleName)` (`lib/authz.ts`) counts a
  role only when the restricted key is associated with it. It backs the Administrator read shortcut and bypass of
  `x-self-only` entities (`lib/authz.ts`, `lib/self_only.ts`) and the `ScheduledTaskRunner` role
  (`requireScheduledTaskRole()`, `lib/scheduled-tasks/access.ts`, `app/api/mobile/nav/route.ts`). Use it, never a
  direct `role.count({ where: { users: { some: … } } })`, for any new check on role membership.
- **Approval roles.** `getUserRoleIds()` returns only the roles of a restricted key, so a key not associated with the
  approver role cannot approve or reject.
- **Only the key's owner is narrowed.** The scope applies when the user being asked about is the key's owner. A
  question about another user (who may read a record to be notified, the assignee's permissions) is answered in full.

A session cookie and a mobile access token set no scope: they act with every permission of their user.

### The audit log

`audit_log` access comes from an ordinary permission row (Issue #1124). The baseline seed
(`scripts/seed-baseline.ts`) and the test helper `grantAllEntityPermissions` grant `audit_log` read to Administrator.
Before, holding the Administrator role was enough, so a key limited to other roles could still read the audit log.
Only `read` is ever granted: `getModelPermissions` drops the other flags of an `audit_log` row, since the database
client refuses every write to the table (`lib/prisma.ts`).

The Administrator bypass of `x-self-only` entities and the `ScheduledTaskRunner` role stay role checks: a permission
row cannot express them without changing what a general `read` grant on `setting` means. They go through
`actorHoldsRole()`.

## Removing an association

| Event | Effect | Where |
|---|---|---|
| The role is deleted | Its association rows are deleted | Database cascade of `_ApiKeyRoles` |
| The user is taken out of the role (user screen `roles`, role screen `users`, REST, bulk, CSV import) | The association is deleted in the same transaction | `pruneStaleApiKeyRoles()` (`lib/api-key-scope.ts`), called by the generated `update` of `user` and `role` (`API_KEY_ROLE_PRUNE_MODELS` in `code_generator/build_context.py`) |
| Hand-written code changes role membership | Must call `pruneStaleApiKeyRoles(tx, { userIds })` or `{ roleIds }` in its transaction, as it must call `invalidatePermissionCache()` | — |

The association is deleted, not just ignored, so that giving the role back later does not bring it back to the key.
Permission resolution also joins the user's current membership, so a membership change that missed the cleanup
still grants nothing beyond what the user holds.

## Invalidated users

`authenticateApiKey()` refuses (401 `Invalid API key.`, like an unknown key) a key whose user has `invalidated_at` or
`anonymized_at` set. Erasure (`anonymizeUser()`, the user entity's invalidate action) also deletes every key of the
user and drops their hashes from the authentication cache. Deleting a user row deletes its keys (cascade), and the
generated delete drops their hashes from the cache.

## Settings page

`components/setting/ApiKeyPanel.tsx` lists the session user's keys (name, hint, issue time, expiry, what the key may
do, a warning for a limited key with no role left) and issues new ones. Server Actions in
`lib/setting/api-key-actions.ts`, each acting on the session user's own keys only (another user's key id is answered as
not found):

| Action | Does | Audit event |
|---|---|---|
| `listApiKeys()` | The keys, the roles a key can be limited to (the user's roles, then Creator and Assignee), the default expiry and the key limit | — |
| `issueApiKey({ name, expiresAt?, restricted, roleIds })` | Issues a key and returns it once. Other keys are not affected. | `auth:apikey.issue` |
| `updateApiKeyScope(id, { restricted, roleIds })` | Changes what the key may do; the key itself does not change | `auth:apikey.scope` |
| `setApiKeyExpiry(id, expiresAt)` | Changes or clears the expiry | `auth:apikey.expiry` |
| `revokeApiKey(id)` | Deletes the key | `auth:apikey.revoke` |

A refused input comes back as `{ ok: false, reason }` (`notFound`, `nameInvalid`, `expiryInvalid`, `rolesRequired`,
`roleNotAllowed`, `limitReached`), which the panel shows as a message. A restricted key needs at least one role when it
is issued or changed; it can be left with none only by a role change (above).

`siteConfig.auth.apiKeyMaxPerUser` (default 10, `lib/api-key-limits.ts`) caps how many keys a user holds. It bounds
how many keys accumulate; concurrent issues can pass it together.

The `api:read` / `api:write` rate limits stay per user: more keys do not raise them.

## Caches

| Cache | Key | Dropped by |
|---|---|---|
| API key cache (`lib/api-auth.ts`, 5 min) | key hash → user, key id, expiry, `restricted` | revoke, scope or expiry change, erasure, user delete |
| Permission caches (`lib/authz.ts`, 30 s) | user id + `full` or the restricted key's id (+ model) | `invalidatePermissionCache()`: role, permission and membership writes, scope change, revoke |

The roles of a restricted key are not cached with the key: the permission query joins them, so a role or membership
change needs only the permission cache dropped. Other server processes keep their entries until they expire, as for
any permission change.

## Consumer migration

The generator ships no migrations. `prisma/sql/api_key_multi_migration.sql` creates `api_key` and `_ApiKeyRoles`, moves
each stored key to an `api_key` row (named `Default`, hint `(migrated)`, unrestricted, same hash and expiry), drops
`user.api_key_hash`, `api_key_issued_at` and `api_key_expires_at`, and adds `audit_log.api_key_id`, in one transaction.
Existing keys keep working with the same permissions.

1. Bump the generator submodule; run `npm run prj:sync` and `npm run generate-code`.
2. `prisma migrate dev --create-only`, then replace the generated `migration.sql` body with
   `prisma/sql/api_key_multi_migration.sql` (Prisma's own diff drops the key columns before anything can copy them).
3. Apply it to a copy of the database first: every key that authenticated before must authenticate after. Then deploy
   with `prisma migrate deploy`.
4. Re-run `npm run db:seed-baseline` (idempotent): it adds the Administrator's `audit_log` read row when it is missing.
   An Administrator role without that row can no longer read the audit log. A deployment whose administrators use
   another role adds an `audit_log` read permission to that role on the Permission screen.
5. Code of your own that reads `user.api_key_hash`, `api_key_issued_at` or `api_key_expires_at` uses `api_key`
   (`hashApiKey()` / `apiKeyHint()` in `lib/api-key.ts` for a key you create). Code that checks role membership with
   `role.count({ where: { users: … } })` uses `actorHoldsRole()`; code that changes role membership calls
   `pruneStaleApiKeyRoles()`.

## Tests

| What is proved | Test |
|---|---|
| A restricted key's permission query, global rows left out, no role = no permission, another user not narrowed, audit_log read-only, `actorHoldsRole`, `getUserRoleIds` | `lib/authz_api_key_scope.test.ts` |
| The key's mode recorded in the request scope; a key of an invalidated or erased user refused | `lib/api-auth.test.ts` |
| Stale associations removed, Creator / Assignee kept | `lib/api-key-scope.test.ts` |
| The generated `user` / `role` update prunes in its transaction; user delete drops its keys' hashes | `code_generator/tests/test_api_key_cache_invalidation.py` |
| Server Actions: own keys only, validation, limit, hash and hint only, audit events, cache drops | `lib/setting/api-key-actions.test.ts` |
| Panel: list, issue, limit to roles, refusals, change roles and expiry, revoke | `components/setting/ApiKeyPanel.test.tsx` |
| End to end: full / limited / no-role keys, a role given or taken (user and role screens), a deleted role, the Administrator's audit log and bypass, erasure, `audit_log.api_key_id` | `cypress/e2e/api/api_key_scope.cy.ts` |
| Settings page: several keys, revoke, limit to roles, expiry | `cypress/e2e/auth/settings_api_key_issue.cy.ts` |
| Erasure deletes every key | `lib/compliance/anonymize_user.test.ts` |
