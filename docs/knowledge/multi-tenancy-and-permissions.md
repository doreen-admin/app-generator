# Multi-tenancy and Permissions

This document describes how the app-generator handles tenant isolation at the organization level and how the role-based permission system controls access to data.

Note: `docs/multi-tenancy.md`, referenced below by phase number, was removed
as a planning doc in commit b11269b. Its content is not superseded by
anything in-repo; recover it via `git show b11269b^:docs/multi-tenancy.md`
if you need the full phase-by-phase plan or the "Decisions" rationale.

---

## 1. Organization-based tenant isolation

### Overview

The app uses **two** scoping layers:

| Layer | Model | Scope |
|---|---|---|
| Deployment-level | `tenant` | One SaaS customer = one tenant (Phases 1–4 of `docs/multi-tenancy.md` — not yet fully wired into generated code) |
| Application-level | `organization` | Sub-grouping of users within a deployment; currently active in generated queries |

In practice today, **organization** is the active isolation boundary that generated code enforces. The `tenant` model exists in `prisma/schema.prisma` and `user.tenant_id` is populated, but tenant-level scoping in generated service/getter code is deferred to the multi-tenancy roadmap.

### Schema structure

```prisma
// prisma/schema.prisma

model tenant {
  id     String @id @default(cuid())
  name   String
  slug   String @unique
  status String @default("active")  // "active" | "suspended"
  users  user[] @relation("UserTenant")
}

model user {
  tenant_id String  @default("default")
  tenant    tenant  @relation("UserTenant", fields: [tenant_id], references: [id], onDelete: Restrict)
  organizations organization[] @relation("UserOrganizations")
  ...
}

model organization {
  id    String @id @default(cuid())
  name  String
  users user[] @relation("UserOrganizations")
  ...
}
```

The `organization` model is a many-to-many join: a user belongs to zero or more organizations, and an entity's `organization_id` field points to exactly one organization.

### Which models are org-scoped

An entity gets automatic org-scoped filtering when both conditions hold:

1. The entity has an `organization_id` FK field pointing to `organization` (declared in `code_generator/json_schema.yaml` via `x-relationship`)
2. The model name is NOT `organization` or `user`

This is computed in `code_generator/build_context.py:1707-1708` (line numbers have
shifted since this doc was written as the file grew; the logic itself is unchanged):

```python
has_org_rel          = any(r['target'] == 'organization' for r in parent_rels)
should_filter_by_org = has_org_rel and model not in ('organization', 'user')
```

The `should_filter_by_org` flag is threaded into every generated getter and API route for that entity.

### `audit_log` is exempt from org-scoped filtering

`audit_log` is not a schema-defined entity (it has no `code_generator/json_schema.yaml` `definitions` entry) and carries no `organization_id` column, so the `should_filter_by_org` mechanism above never applies to it. Reading it is gated by an ordinary `audit_log` permission row, with no organization restriction (Issue #1124; before, holding the `Administrator` role was enough). The baseline seed grants `audit_log` read to `Administrator`; a role without such a row is denied outright -- there is no partial, per-organization view. Only `read` is ever granted: `getModelPermissions()` drops any other flag of an `audit_log` row, since the database client refuses every write to the table.

This is a deliberate design choice, not an oversight: audit records exist to let an administrator review activity across the whole deployment. If per-organization narrowing is ever added, it must be keyed on the organization of the *target record* each entry is about (the same basis mentions and approval-flow notifications already use), which would require a column copied at write time -- not the viewer's own organization membership, which is unrelated to what a given audit entry concerns.

### How filtering is applied in Prisma where clauses

For an entity with `should_filter_by_org = True`, the generated `lib/{entity}/getters_internal.ts` (from `code_generator/templates/getters_internal.ts.jinja2`) inserts an `organization_id` filter into every query:

```typescript
// Generated: lib/{entity}/getters_internal.ts
import { getAssociatedOrganizations } from '@/lib/organization/associated_internal';

const associatedOrganizations = await getAssociatedOrganizations(userId);
const associatedOrganizationIds = associatedOrganizations.map((o) => o.id);

// findFirst (not findUnique) for detail queries when org-scoped
const item = await prisma.{model}.findFirst({
  where: {
    id,
    organization_id: { in: associatedOrganizationIds },
  },
});
```

For list queries, `build{Entity}AccessWhere()` adds the org filter as the first AND clause:

```typescript
function build{Entity}AccessWhere(perms, userId, associatedOrganizationIds) {
  const and = [];
  and.push({ organization_id: { in: associatedOrganizationIds } });   // org gate
  if (!perms.general.read) {
    // creator / assignee fallback ...
  }
  return and;
}
```

`getAssociatedOrganizations(userId)` is defined in `lib/organization/associated_internal.ts` and fetches only organizations the user is a member of:

```typescript
await prisma.organization.findMany({
  where: { users: { some: { id: userId } } },
});
```

### Org-scoped filtering trigger conditions

The filter activates when ALL of the following are true at code-generation time:

- The entity's JSON schema definition includes an `organization_id` property with `x-relationship: { type: 'many-to-one', target: 'organization' }`
- The model name is not `organization` or `user`
- The `organization_id` field has an `@@index([organization_id])` in `prisma/schema.prisma` (enforced by `validate.py`'s `_REQUIRED_INDEX_COLUMNS` check, `code_generator/validate.py:40`/125-153 — not line 21 as an earlier version of this doc had it; line numbers have shifted as the file grew)

At runtime, the filter is always applied — there is no per-request bypass.

---

## 2. Permission and authorization system

### Core types (`lib/authz.ts`)

```typescript
// lib/authz.ts

export type Operation = 'create' | 'read' | 'update' | 'delete' | 'import';
export type OperationFlags = Record<Operation, boolean>;

export interface RichPermissions extends OperationFlags {
  general:  OperationFlags;           // from global + non-special roles
  creator:  OperationFlags | null;    // null = no Creator role defined
  assignee: OperationFlags | null;    // null = no Assignee role defined
}
```

**Update**: `Operation` gained a fifth member, `'import'`, since this doc was written
(`lib/authz.ts:23`) — `OperationFlags` is now five boolean flags, not four (the
in-code comment on the adjacent `ModelPermissions` type alias still says "four", which
is itself stale, but that's a source-code comment, not this doc's claim to fix). The
`import` flag is checked via `assertPermission(permissions, 'import', ...)` in CSV
import routes (`api_import_route.ts.jinja2`) — a distinct permission from `create`,
gating whether a user may bulk-import rows even if they can't otherwise create them
one at a time (or vice versa). `RichPermissions` adds sub-objects for item-level
resolution as before.

### `getModelPermissions()` — the entry point

```typescript
// lib/authz.ts:151 (line shifted since this doc was written; was 141)
export const getModelPermissions = cache(async (
  model: ModelName,
  userId?: string | null,
): Promise<{ permissions: RichPermissions; userId: string | null }>
```

This function:

1. Resolves `userId` from the session if not provided
2. Checks a per-process TTL LRU cache (production only, 30s TTL, 1000 entries)
3. Queries `prisma.permission.findMany()` with three OR branches:
   - `role_id: null` — global permissions (no role attached)
   - User's non-special roles
   - All `Creator` and `Assignee` role definitions (fetched for deferred item-level resolution)
4. Merges flags into `general`, `creator`, `assignee` sub-objects

For a request authenticated by an API key limited to roles (Issue #1124), step 3 asks only for the rows of the roles
associated with the key that the user still holds (Creator / Assignee only when associated), without the global rows;
a key with no such role gets no row. See [api-key-scope.md](api-key-scope.md).

**Default deny**: if no permission rows match the model at all, `deriveRichPermissionsFromRows` returns all-false flags, so every operation is denied. A new entity is unusable until a role is granted permission rows for it (see [authorization-default-deny.md](authorization-default-deny.md)); the only exception is the read-only shortcut for the `Administrator` role on `x-self-only` entities with `admin_bypass: true`. `audit_log` is read through an ordinary permission row (the baseline seed grants it to Administrator), and only its `read` flag is ever granted.

**Role checks outside permission rows**: a check on role membership that no permission row expresses (the Administrator
bypass of `x-self-only` entities, the `ScheduledTaskRunner` role) uses `actorHoldsRole(userId, roleName)`, and the
approval role checks use `getUserRoleIds()`. Both follow an API key limited to roles. Never count role membership
directly (`role.count({ where: { users: { some: … } } })`).

### Creator and Assignee roles

Two role names are treated specially: `Creator` and `Assignee` (defined in `lib/authz.ts:57` as `SPECIAL_ROLE_NAMES` — line shifted since this doc was written; was 30).

These roles grant item-level access — they apply only to records the user created or is assigned to, not to all records of that type.

Top-level flags on `RichPermissions` (without item context) include these roles so that `assertPermission` passes on list pages for Creator/Assignee-only users. This is by design — a user who can only see their own records still needs `read: true` to reach the list page.

### Record-scoped and entity-only checks

`lib/authz.ts` has two families of permission functions. The record is part of the name and of the type, so a call site that has a record cannot silently fall back to the broader entity-level answer:

| Question | Record-scoped (a record is required) | Entity-only (no record) |
|---|---|---|
| Effective flags | `resolveRecordPermissions(perms, item, userId)` | `resolveEntityPermissions(perms)` |
| Assert, fetching permissions | `requireRecordPermission(model, op, item, userId?)` | `requireEntityPermission(model, op, userId?)` |
| Boolean | `canAccessRecord(model, op, item, userId?)` | `canAccessEntity(model, op, userId?)` |
| REST (`lib/api-auth.ts`) | `requireApiRecordPermission(userId, model, op, item)` | `requireApiPermission(userId, model, op)` |

Only the record-scoped functions resolve Creator/Assignee grants. The entity-only functions answer "may this user ever do X on this entity" with the broad (general | creator | assignee) union, which is right for list pages and for the coarse gate in front of a record lookup, and wrong for authorizing an operation on a specific record. `RecordContext` (`{ creator_id?, assignee_id?, ... }`) has no `null` or `undefined` member: a call site whose record may be missing has to branch and say which question it is asking, as the detail-page getters do (record found: `resolveRecordPermissions`; not found: `resolveEntityPermissions`, then the page 404s).

```typescript
export async function resolveRecordPermissions(
  perms: RichPermissions,
  item: RecordContext,   // { creator_id?, assignee_id?, ... }
  userId: string,
): Promise<RichPermissions>
```

Called after fetching a specific record to compute the accurate effective permissions for that item:

```typescript
if (item.creator_id === userId && perms.creator) {
  read   = read   || perms.creator.read;
  update = update || perms.creator.update;
  del    = del    || perms.creator.delete;
}
if (item.assignee_id === userId && perms.assignee) {
  read   = read   || perms.assignee.read;
  update = update || perms.assignee.update;
  del    = del    || perms.assignee.delete;
}
```

`create` is never granted by Creator/Assignee roles — creation is a model-level operation, not item-level.

`code_generator/tests/test_authz_call_site_enumeration.py` enumerates every source that can put a call into a generated app (the templates, the Python that emits call text, the hand-written `lib/`, `app/`, `components/` and `cypress/` files) and fails on a removed name, an import that `lib/authz.ts` or `lib/api-auth.ts` does not export, or a record-scoped call that passes `undefined`/`null` as its record.

### `assertPermission()`

```typescript
// takes pre-fetched permissions
export async function assertPermission(
  permissions: OperationFlags, operation, model?,
): Promise<void>
```

`requireEntityPermission`, `requireRecordPermission` and `assertPermission` throw "Access denied: {model}.{operation}". API routes catch this via `requireApiPermission()` / `requireApiRecordPermission()` in `lib/api-auth.ts` and convert it to a 403 response.

### Foreign keys: a write may only point at a row the actor can reach

A client-written foreign key is checked before the value is stored (`assertFkReferencesUsable`, `lib/_fk_reference.ts`, called from `add<Entity>`/`update<Entity>` in `service.ts`). Because REST routes, Server Actions, bulk create/update and CSV import all converge on those two functions, one check covers every entry point, for the entity's own foreign keys, for the foreign keys of nested child rows, and for the members of a to-many set chosen on the entity (a many-to-many set, or a one-to-many list attached through the child's nullable foreign key).

The referenced row must be *reachable* by the actor (`isRowReachable`, `lib/_reachability.ts`) — the in-memory form of the read-scope filter the target's own list and detail reads apply:

1. its organization is one the actor belongs to (a row with no organization is reachable);
2. for an `x-self-only` target, the actor created it (or holds the audited admin bypass); no permission widens this;
3. otherwise the actor holds read permission on that row: a general grant, or a Creator/Assignee grant on a row they created / are assigned to.

The decision is made on the model's own entity, not on a proxy view of it: read permission, organization and `x-self-only` are those of the model, and neither a proxy view's permission, its `x-filter-values` nor an `x-self-only` declared only on a view is consulted. An actor who holds permission only on a proxy view therefore cannot reference the model's rows (the safe side; `lib/_reachability.test.ts` pins this). An unreachable row is reported exactly like a missing one (`NOT_FOUND`, "Not found"), so a write cannot be used to probe which ids exist.

Which foreign keys are checked is decided at generation time (`_fk_reference_check` in `build_context.py`): every client-writable foreign key except those to `organization` (own membership rule) and `user` (creator/assignee, covered by the server-value rules). Columns the server sets or that are read-only are not client writes and are not checked. A target that is not a generated entity has no permission rows to check and is skipped. An update compares against the stored value, so an unchanged reference is not re-checked.

A to-many set is a set of references to rows of the member entity (`_set_fk_checks` in `build_context.py`; the member entity is checked by the same `_fk_reference_check`). Each member is treated like a single foreign key: a member *added* by the write must be reachable (`NOT_FOUND` otherwise, including an id that does not exist), and a member the write keeps is not re-checked. With a Creator or Assignee grant on the member entity, some members of one set can be reachable and others not; only the members the write adds or removes are judged.

#### Records that already point at a row the actor cannot reach

The same reachability test is applied to the value a record *currently* stores. A record whose foreign key points at a row the actor cannot reach (another organization, no read permission, outside their Creator/Assignee scope, or someone else's `x-self-only` row) is still visible to the actor, but its reference is not theirs to take away:

- **Re-pointing** that foreign key to another row, or **clearing** it (setting an optional foreign key to `null`, or omitting it), is refused with `PERMISSION_DENIED` (HTTP 403; the record itself is visible to the actor, so nothing is masked as `NOT_FOUND`). Nothing is written.
- **Deleting** the record is refused the same way ("if you cannot update it, you cannot delete it"). `assertDeleteReferencesReachable<Entity>` in `service.ts` runs in the single-record route, the bulk route and the Server Action before `delete<Entity>`; the bulk route reports the item as `Access denied` and deletes the rest.
- **Removing a member** of a to-many set that the actor cannot reach, or **dropping an inline child row** whose foreign key points at such a row (the parent update's nested `deleteMany` of the rows not sent back), is refused the same way (`PERMISSION_DENIED`, 403). Removing a reachable member, or dropping a row whose references are reachable, is allowed even when another member of the same set is not.
- Updating *other* fields is unchanged, as long as the foreign key is sent back unchanged. An omitted **required** foreign key keeps its stored value (as before), so it is not a clearing. A to-many set left out of a REST `PUT` keeps its stored members (the route reads them back), so it is not a removal; an omitted **optional** foreign key is a clearing.
- A stored id with no row behind it protects nothing and does not block the write or the delete.

Both directions use the same predicate (`isRowReachable`), so the rule for "may point at" and "may leave" cannot drift apart. The system-driven deletes (payment rollback, the payment webhook) have no acting user and are not subject to it. The delete check (`assertDeleteReferencesReachable<Entity>`) reads the record's own foreign keys, the members of its to-many sets and the foreign keys of its inline child rows, because deleting the record removes all of them (a set's join rows, a one-to-many list's link column set to `null`, the inline rows by cascade). It is generated whenever any of the three exists (`delete_reference_check`). The rows of an x-bridge child count as inline rows of each parent: they are read through the parent's bridge row (`<bridge>: { select: { <children>: ... } }`, `_child_select` in `build_context.py`), since the parent model has no relation to the child itself (Issue #1466).

Tests: `lib/_fk_reference.test.ts` (the predicate), `code_generator/tests/test_fk_write_reference_check.py`, `test_fk_write_nested_child_check.py` and `test_fk_set_reference_check.py` (what is generated), the generated API specs G3.8–G3.15 (the primary display field), and the security fixture's `cypress/e2e/fk_reference_shapes.cy.ts` and `flows/fk_reference_actions.test.ts` (`npm run test:security-matrix-e2e-gate`), which cover every reference shape (many-to-one and one-to-one, required and optional; inline child rows, including the rows of the x-bridge children of `sx_order` and `sx_split`; many-to-many and one-to-many sets) on the REST single and bulk routes, CSV import and the Server Actions, against a row of another organization and against rows outside the actor's Creator / Assignee read scope. Each refusal names the expected status code and re-reads the record, its set members, its inline rows and the referenced row to prove nothing was written or deleted.

### Permission cache

Two layers of caching are in place (production-only, gated by `process.env.NODE_ENV === 'production'`):

| Cache | TTL | Scope |
|---|---|---|
| React `cache()` | Per request | Deduplicates concurrent calls within one render |
| `TtlLruCache` (`lib/_ttl_lru.ts`) | 30 seconds, 1000 entries | Per-process; spans multiple requests |

The cache is held on `globalThis`, so every bundle of `lib/authz.ts` in a process shares it. `invalidatePermissionCache()` from `lib/authz.ts` clears it. The generated `service.ts` of `role`, `permission` and `user` (whose `roles` field sets role membership) calls it after each create, update or delete commits, so these writes apply at once on the instance that handled them (`PERMISSION_CACHE_MODELS` in `code_generator/build_context.py` lists the entities). Code that changes permissions, roles or role membership outside those service functions must call it too. The cache key carries the API key scope (`full`, or the id of a key limited to roles), so a limited key never reads an answer cached for the user's full permissions.

The generated `update` of `user` and `role` also removes, in its transaction, the association of an API key with a role its user no longer holds (`pruneStaleApiKeyRoles()` in `lib/api-key-scope.ts`, `API_KEY_ROLE_PRUNE_MODELS` in `code_generator/build_context.py`). Code that changes role membership outside those service functions must call it too.

---

## 3. API route auth patterns

### Session authentication (browser clients)

All browser-facing routes authenticate via NextAuth session. The session cookie is issued by `/api/auth/[...nextauth]/route.ts` and verified with `auth()` from `@/auth`.

```typescript
// Example: app/api/notifications/route.ts
import { getSessionUserId } from '@/lib/authz';

export async function GET() {
  const userId = await getSessionUserId();
  if (!userId) {
    return NextResponse.json({ error: 'Unauthorized' }, { status: 401 });
  }
  // ...
}
```

`getSessionUserId()` (`lib/authz.ts`) wraps `auth()` with React `cache()` to deduplicate session lookups within a single render.

### API key authentication (external integrations)

Machine clients use the `X-API-Key` header (or `Authorization: Bearer <key>`):

```typescript
// lib/api-auth.ts
export async function authenticateApiKey(request: NextRequest): Promise<{ userId: string }>
```

When a request carries more than one credential, one order applies in every
helper (`authenticate`, `resolveActorId`, `requireCaller`, `requireDualAuth`)
and in routes that accept both a token and a session (`/api/notifications`):
`X-API-Key` first, then `Authorization: Bearer` (a mobile access token if it
has three dot-separated segments, otherwise an API key), then the session cookie.

The SHA-256 of the presented key is looked up against `user.api_key_hash` in the DB (see `api-key-hashing.md`). A TTL LRU cache keyed by that hash (5 min, 1000 entries) reduces DB load. The cache is gated to production (`process.env.NODE_ENV === 'production'`) so Cypress test resets do not encounter stale entries.

### Dual authentication (session OR API key)

A handful of routes are reachable from both a browser (session cookie) and an external API-key
client — because a client-side widget in the app itself calls them via `fetch`, not a server
action (`app/api/search/route.ts` is the original case; `search{Entity}Options()` FK autocomplete,
by contrast, is invoked from a Server Component and a bound server-action prop, never a fetchable
route, so it stays session-only by construction). `lib/api-auth.ts` provides two helpers for this:

```typescript
// lib/api-auth.ts
export async function resolveActorId(request: NextRequest): Promise<string | null>
export async function requireDualAuth(request: NextRequest): Promise<{ userId: string }>
```

Both check the credential headers first and fall back to the session cookie. `X-API-Key` is always an
API key. An `Authorization: Bearer` token is dispatched by shape, as `authenticate()` does: a mobile
access token (a JWT, three dot-separated segments) is verified as such, anything else is looked up as an
API key. A request therefore authenticates the same way whether it comes from a browser, an API-key
client or the mobile app. Only authentication changes: the caller's `userId` still goes through the
route's own permission checks and the organization filter, so a token holder sees exactly what the same
user would see through the web UI. A credential header that is present but invalid ends in `401`; it
never falls back to the session cookie. `resolveActorId` returns `null` when no credential is present
(for routes that build their own 401 JSON body), `requireDualAuth` throws `ApiError(401, ...)` instead
(for routes that already funnel every error through `handleApiError`). `authenticateApiKey()` itself is
API-key-only and throws if the header is absent.

Currently, the dual-auth routes are: `api_export_route.ts.jinja2`, `api_import_route.ts.jinja2`,
`split_action_route.ts.jinja2` (all via `resolveActorId`/`requireDualAuth`), and the static
`app/api/approval_request/[id]/approve/route.ts` / `.../reject/route.ts` / `.../withdraw/route.ts`
(via `requireDualAuth` — the `withdraw` route was added after this doc was originally written and
is not a later omission from the design, just an undocumented addition). Everything else under
`app/api/<entity>/` is either plain API-key-only (`authenticateApiKey`, the entity CRUD/bulk/detail
routes — the browser UI reaches these through server actions, not this REST surface) or plain
session-only (`app/api/notifications/*` is session-only — not in that dual-auth rollout's scope).

**Update**: `app/api/search/route.ts` (generated by `search_route.ts.jinja2`, so absent from a
worktree until `generate-code` has run) no longer uses `resolveActorId`/`requireDualAuth` at all —
it now inlines its own dual check directly (`authenticateApiKey()` first, falling back to
`auth()` from `@/auth` for the session case), rather than going through the shared helpers it was
originally extracted from. Functionally still dual-auth (API key or session cookie), just no
longer routed through `lib/api-auth.ts`'s two dedicated helper functions.

There is no `app/api/approval_request/[id]/resubmit/route.ts` — the dedicated resubmit action/route was
retired; re-submission is now an ordinary edit through the entity's own routes (see
`docs/knowledge/appendix/approval-flow.md` §16.4/§16.6).

**Fixed: `get<Entity>ChunkForExport()` silently exported zero rows for an `X-API-Key`-only
caller with genuine `read` permission.** The export getter takes the already-resolved `userId`
as a parameter, but its non-org-filtered branch called `getModelPermissions('{{ parent }}',
userId)` without actually threading that parameter through in one code path, so
`getModelPermissions` fell back to reading the session cookie via `getSessionUserId()` instead —
silently returning empty permissions for a caller with no session cookie at all (every
`X-API-Key` caller). `api_export_route.ts.jinja2` itself already asserts `read` permission via
`resolveActorId` above before ever calling this getter, so the caller was never actually
unauthorized — the getter's own second, redundant permission check just resolved the wrong
actor. Both of the getter's permission-check branches now use the same resolved `userId`.

### Full API route pattern with permission check

```typescript
// Generated API route pattern (from api_route.ts.jinja2 + api-auth.ts)
import { authenticateApiKey, requireApiPermission, handleApiError } from '@/lib/api-auth';

export async function GET(request: NextRequest) {
  try {
    const { userId } = await authenticateApiKey(request);
    await requireApiPermission(userId, 'my_entity', 'read');
    // ... fetch and return data
  } catch (error) {
    return handleApiError(error);   // ApiError → 401/403; other → 500
  }
}
```

`requireApiPermission` (`lib/api-auth.ts`) calls `requireEntityPermission` with the resolved `userId` and wraps any `Error("Access denied: ...")` into `ApiError(403, ...)`.

### Middleware protection

The project does **not** have a `middleware.ts` at the project root. Route-level auth is enforced inside each API handler and server action — there is no middleware-layer blanket rejection of unauthenticated requests. Protection depends entirely on each handler calling `getSessionUserId()` or `authenticateApiKey()`.

### Hand-written API routes: `npm run check:handwritten-routes`

`check_generated.py` only covers files the generator writes. A route you add under `app/api/**/route.ts` yourself goes through neither the service layer nor that check, so `code_generator/check_handwritten_routes.py` scans those routes separately.

- **Which routes**: every `route.ts` under `app/api/` that is not a regenerated file (not listed in `.generated-manifest.json` as an overwritten file, and without the `AUTO-GENERATED` marker). A write-once stub counts as hand-written once generated.
- **What counts as a write**: an exported `POST`, `PUT`, `PATCH` or `DELETE` handler, or a direct `prisma.<model>.create/update/delete/upsert/...Many(` call.
- **What is flagged**: a writing route whose source (comments stripped) has no call to `requireApiPermission(`, `requireApiRecordPermission(`, `requireEntityPermission(`, `requireRecordPermission(` or `requireScheduledTaskRole(` (permission check), or no call to `getRateLimiter(` (rate limiting). Each missing guard is reported separately. Authentication alone (`authenticate(`, `requireSession(`, ...) is not a permission check.
- **Limits**: it is a per-file text match and does not follow imports. A route that delegates both guards to a shared wrapper in another file must call the helper itself or be listed in the allowlist. A match shows the call is present, not that it guards the right operation or checks the right organization; review still decides that.
- **Exemptions**: `code_generator/check_handwritten_routes_allowlist.yaml` (or a file passed with `--allowlist`). An entry names the route `path`, the guards it skips (`permission`, `rate-limit`) and a required `reason`. An entry that no longer matches a flagged route is reported as stale. The shipped list covers the routes this repository writes by hand.
- **A consumer app's own entries** (Issue #1505): `prj/code_generator/check_handwritten_routes_allowlist.consumer.yaml`, which `prj:sync` copies next to the script (or a file passed with `--consumer-allowlist`). It is read *in addition to* the generator's list, so the consumer never edits the submodule, and has the same two sections (`exemptions:`, `direct_writes:`). Every entry there needs a `reason` and an `expires` date (`YYYY-MM-DD`); an entry without either is a configuration error (exit 2), and one past its date exempts nothing and fails the check until it is renewed or the code is fixed. A stale consumer entry is reported with `[consumer allowlist]`. The generator ships no such file (it is gitignored).

  ```yaml
  direct_writes:
    - path: lib/puzzle/drill_sync.ts
      reason: Normalizes the drill's own layout inside the drill save (afterUpdate of drill).
      expires: 2027-06-30
  ```

Run it from the project root after `npm run generate-code` (the manifest is written then). Exit status: 0 clean, 1 violations or stale entries, 2 configuration error. The generator's own pytest (`test_check_handwritten_routes.py`) runs it against this repository's routes with the shipped allowlist. It runs in CI as the `Hand-written Route Guards` job; it is not part of the generator's completion gate.

---

### Hand-written writes: `lib/<entity>/checked.ts`

The generated service functions (`add<Entity>`, `update<Entity>`, `delete<Entity>` in `lib/<entity>/service.ts`) check
no permission: the generated Server Actions and REST routes check before they call them. Hand-written code (a custom
route, Server Action, job or integration) writes through the generated `lib/<entity>/checked.ts` instead (Issue #1257):

```ts
import { checkedUpdateOrder } from '@/lib/order/checked';

const { userId: actorId } = await authenticate(request);
await checkedUpdateOrder(actorId, id, /* same arguments as updateOrder after actorId, id */);
```

| Function | Checks, in order, before it calls the service |
|----------|-----------------------------------------------|
| `checkedAdd<Entity>(actorId, ...args)` | the entity's `create` permission (403). A client-supplied `organization_id` and foreign keys are then checked by `add<Entity>` itself. |
| `checkedUpdate<Entity>(actorId, id, ...args)` | the entity's `update` permission (403), before the record is read; the record within the actor's organizations (404); an `x-filter-values` record outside the view (404); the record-scoped permission, so Creator/Assignee grants count only on their own records (403). For `x-self-only`, only the creator may write; another user's record is 404. |
| `checkedDelete<Entity>(actorId, ids)` | the same checks for every id (all or nothing, duplicates checked once), then the references the records hold (`assertDeleteReferencesReachable<Entity>`), then `delete<Entity>`. |
| `checked<Op><Entity>InTx(tx, actorId, ...)` | the function above, run inside the transaction `tx` (Issue #1502, below). |

A denial throws `AppError` (`PERMISSION_DENIED`, `NOT_FOUND`), which `handleApiError` and the Server Action helpers
translate to 403/404. The arguments after the actor (and id) are exactly the service function's, so the wrapper never
drifts from the service. The checks live in `lib/_checked_write.ts` (unit-tested with denied, cross-organization,
filtered-view and self-only cases in `lib/_checked_write.test.ts`); the generated wiring is pinned by
`code_generator/tests/test_checked_service_template.py`. The module carries no `'use server'`, so it is never a
client-callable action: resolve the actor from the session or API key first.

#### Writing another entity from an after-hook: the `InTx` forms

An after-hook (`service_after_create.ts`, `_update.ts`, `_delete.ts`) runs inside the parent's transaction and
receives its `tx`. To write another entity atomically with the parent, pass that `tx` to the other entity's
`InTx` form; a write straight through `tx.<model>` is a direct write (flagged below).

```ts
// lib/drill/service_after_update.ts
import { checkedAddUserStageProgressInTx } from '@/lib/user_stage_progress/checked';

export async function afterUpdate(tx: Tx, drillId: string): Promise<void> {
  const drill = await tx.drill.findUniqueOrThrow({ where: { id: drillId }, select: { creator_id: true } });
  await checkedAddUserStageProgressInTx(tx, drill.creator_id!, /* addUserStageProgress arguments */);
}
```

- The `InTx` form wraps the plain one in `joinTransaction(tx, ...)` (`lib/_transaction.ts`). Every generated
  service write opens its transaction with `runInTransaction`, which inside a join runs on `tx` instead of a new
  transaction. The permission checks, validation, audit event and the other entity's own hooks therefore run
  in the parent's transaction, and the record the check loads is read through `tx` (a row written earlier in
  the same transaction is found).
- A throw anywhere rolls back the parent too. Do not catch it and carry on: PostgreSQL refuses every further
  statement of a transaction after a failed one.
- Work a service does only after its commit (notifications, permission/API key cache invalidation, removing
  stored files) waits, through `afterCommit`, for the parent's commit and is dropped on a rollback. For a `tx`
  from a hand-written `prisma.$transaction`, `joinTransaction` cannot see the commit and runs that work when
  the joined call returns.
- Only an explicit join joins. A service call reached from a hook without one opens its own transaction, as
  before.
- No `InTx` form exists for a write that needs a transaction of its own: an x-payment create (the Checkout
  Session opens after the commit) and an item-reservation create or update (Serializable isolation).
  `runInTransaction` refuses such a write inside a join.
- The hooks are not given the acting user; read it from the row through `tx` (for example `creator_id`).

`npm run check:handwritten-routes` fails on a direct `prisma.<model>.<write>(` or `tx.<model>.<write>(` in
hand-written code under `lib/`, `app/`, `components/`, `auth.ts` or `proxy.ts`, unless the file is listed under
`direct_writes` in `code_generator/check_handwritten_routes_allowlist.yaml` with a reason (authentication tokens,
sessions, notifications, the approval engine and similar rows that no generated service owns). A consumer app
lists its own in `check_handwritten_routes_allowlist.consumer.yaml` (above).

## 4. Org-scoped filtering — when it fires

The org filter is injected at **generation time** (not at runtime configuration). An entity either always has org filtering or never does, based on its schema definition.

Conditions that activate the filter:

```yaml
# code_generator/json_schema.yaml
my_entity_detail:
  properties:
    organization_id:
      type: string
      x-relationship:
        type: many-to-one
        target: organization   # ← this triggers should_filter_by_org
```

Plus:
- `organization_id @@index` present in `prisma/schema.prisma` (validated by `validate.py`)
- Model name is not `organization` or `user`

At runtime the filter fires on every list and detail read for that entity. There is no opt-out path per request.

### Mutation-path lookups are org-scoped too

Read paths (list/search/detail-GET/export) scope by `organization_id` via `buildAccessWhere()`/`getDetail()`, as described above. Every mutation-path lookup applies the same org-scoped `findFirst`/`findMany` pattern instead of a global `findUnique`/`findMany` by id, so a caller with a general `update`/`delete`/`import` permission cannot act on another organization's record just by supplying its id:

- **API detail routes** (`api_detail_route.ts.jinja2` `PUT`/`DELETE`): re-fetch the target row with `prisma.{model}.findFirst({ where: { id, organization_id: { in: associatedOrganizationIds } } })` before calling `requireRecordPermission()`.
- **Session upsert actions** (`generators.py`'s `_upsert_body`, used by `actions.ts.jinja2`): the same org-scoped `findFirst` replaces the pre-update `findUnique` in all three upsert code shapes (reservation, combined create+update, update-only). The generated code also throws immediately (`if (!existing) throw ...`) when the lookup misses, rather than falling through — `requireRecordPermission()` treats a missing item as "no item context" and falls back to the top-level `general` permission, so without the explicit throw the org filter would gate only the permission check's input and not the actual write.
- **Session delete action** (`removeX` in `actions.ts.jinja2`): fetches associated organizations first, guards against a null `userId` (unauthenticated session) by throwing before the lookup, then filters the batch `findMany` by `organization_id`.
- **CSV import update path** (`api_import_route.ts.jinja2`): the actor's associated organization ids are fetched once before the per-row loop (not per row, to avoid N+1), and every existing-row lookup adds the `organization_id` filter.

A cross-organization id resolves to a null/empty lookup result instead of succeeding: this returns a 404 on API routes and is a silent no-op on session actions. This guard applies only to entities where `should_filter_by_org` is true (see "Which models are org-scoped" above) — non-org-scoped entities are unaffected.

### Foreign-key writes are checked too

A foreign key is a reference, so writing one is checked as well. In the generated `add{Entity}` / `update{Entity}` functions in `service.ts` (shared by the REST routes, the Server Actions and both bulk routes), every client-writable many-to-one or selector one-to-one foreign key whose target entity has an `organization_id` column (`fk_write_checks` in `build_context.py`) goes through `assertFkReferencesUsable` (`lib/_fk_reference.ts`) before the write. The referenced row must belong to an organization the actor is a member of (or have no organization) and the actor must be allowed to read it, with creator/assignee item rules applied. A row that fails either condition, or does not exist, is answered with the same 404 `Not found`. On update, a value equal to the one already stored is not re-checked, so editing other fields of a record whose reference the actor can no longer read keeps working. Read-only foreign keys, `organization` and `user` targets, and targets without an `organization_id` column are not checked. The foreign keys of nested child rows written through the parent (`child_fk_check_create` / `child_fk_check_update`) follow the same rule, with the stored value looked up per existing child row on update; the members of a to-many set chosen on the entity, and the rows an update drops, are checked in the same blocks (see "Foreign keys: a write may only point at a row the actor can reach" above). CSV import resolves foreign keys through its own organization-scoped lookups.

---

## 5. Current limitations

### App-level filtering, not database-level

Org-based isolation is enforced by Prisma `where` clauses inside generated getters, not by Postgres row-level security (RLS). A bug in the application layer — e.g., a hand-written query that omits the org filter — would silently expose cross-organization data. The `check_generated.py` tool (`code_generator/check_generated.py`) guards against direct `prisma.<model>.write` calls outside the service layer, but cannot guarantee the where clauses in custom code are correct. Hand-written routes are scanned by a separate check, described in section 3 ("Hand-written API routes").

See `docs/multi-tenancy.md` § "Decisions" for the rationale (app-layer for v1, RLS deferred until compliance requires it).

### Tenant-level scoping is not yet in generated code

`user.tenant_id` exists and is populated, but the generated getters and services do not yet filter on `tenant_id`. All tenant-aware isolation work is in the roadmap (Phases 2–4 of `docs/multi-tenancy.md`). Currently, users from different tenants sharing the same deployment could see each other's data if they happen to be in the same organization — or if the entity is not org-scoped.

### Permission granularity is model-level, not field-level

`getModelPermissions('my_entity', userId)` grants or denies CRUD at the model level. There is no mechanism to restrict which fields a user may read or write within a model.

### Permission cache lag on other instances

A role, permission or role-membership write clears the permission cache of the process that handled it (see the caching table above). Another server process keeps its cached answer until the 30-second TTL expires, so a revoked grant can stay usable there for up to 30 seconds.

### API key cache has a 5-minute lag

Revoking a key, or changing its scope or expiry, through the settings page (`lib/setting/api-key-actions.ts`) calls `invalidateApiKeyCache(hash)` in the same process, so the change applies there at once. Another server process keeps its cached entry until it ages out, up to 5 minutes in production. Erasing a user (`anonymizeUser()`) drops the cached entries for the user's removed keys the same way, and so does deleting a `user` row through the generated service (`deleteUser()`, which collects the hashes of the deleted rows' `api_key` rows inside the transaction and drops them after it commits; `API_KEY_CACHE_MODELS` in `code_generator/build_context.py`, Issue #1397). Any other code that deletes or changes an `api_key` row must call `invalidateApiKeyCache()` with its hash.

### No approval-flow permission integration

The `approval_request` / `approval_flow` system (`prisma/schema.prisma: approval_flow, approval_request, approval_history`) operates separately from `getModelPermissions`. Approval-gated operations must be checked in custom service hooks (`lib/{entity}/service_after_create.ts`) — there is no automatic bridge between the two systems.
