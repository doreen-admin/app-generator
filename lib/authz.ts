// Deliberately NOT a 'use server' module. Every export of a 'use server' file is a
// Server Action that a signed-in browser can invoke with arguments of its choosing;
// several helpers here take a caller-supplied user id (API key and mobile token
// paths pass the authenticated actor), so as actions they would disclose another
// user's roles and permission flags. Keep this file a plain server-side module
// (lib/authz_not_server_action.test.ts enforces it).

import { auth } from '@/auth';
import { headers } from 'next/headers';
import { FORWARDED_SESSION_HEADER, decodeForwardedSession, forwardingSecret } from '@/lib/auth/forwarded-session';
import prisma from '@/lib/prisma';
import { cache } from 'react';
import { TtlLruCache } from '@/lib/_ttl_lru';
import { cacheOnGlobal } from '@/lib/global-singleton';
import { SELF_ONLY_ADMIN_BYPASS_ENTITIES } from '@/lib/self_only_admin_bypass_entities';
import { AppError } from '@/lib/_errors';
import { logAuthzDenied } from '@/lib/security-event';
import { enterRequestScope, getActorOverride, getApiKeyScope, memoizeInRequestScope, type ApiKeyScope } from '@/lib/_request_scope';

const getCookieSession = cache(async function getCookieSession() {
  enterRequestScope();
  // The session proxy.ts already resolved for this request (lib/auth/forwarded-session.ts), so
  // the jwt() callback's DB lookup runs once per request instead of once in the proxy and again
  // here. Absent, stale or unverifiable (a path the proxy does not run on, code outside a request):
  // resolve it as before.
  const forwarded = decodeForwardedSession(await readForwardedSessionHeader(), forwardingSecret());
  if (forwarded) return forwarded;
  return auth();
});

async function readForwardedSessionHeader(): Promise<string | null> {
  try {
    return (await headers()).get(FORWARDED_SESSION_HEADER);
  } catch {
    return null; // not inside a request (scripts, scheduled tasks, unit tests)
  }
}

const getCookieSessionUserId = cache(async function getCookieSessionUserId(): Promise<string | null> {
  const session = await getCookieSession();
  // Issue #1281: a user who must enrol in MFA (MFA_REQUIRED_ROLES) and has not
  // is treated as signed out everywhere except the MFA settings page.
  if (session?.mfa_enrollment_required) return null;
  return session?.user?.id ?? null;
});

/**
 * The cookie session as Auth.js resolves it, for the root layout to hand to the
 * client `SessionProvider` (app/[locale]/providers.tsx). It is the same object
 * `GET /api/auth/session` returns to the browser, so passing it discloses
 * nothing new; passing it means the browser does not request that endpoint on
 * every page load, each of which runs the jwt() callback's user/session lookup
 * (auth.ts). Shares this request's `auth()` call with getSessionUserId(). Not
 * for authorization: use getSessionUserId(), which also honours required MFA
 * enrolment (Issue #1281) and `runAsActor()`.
 */
export async function getSessionForClientProvider() {
  return getCookieSession();
}

/**
 * The session user for the MFA settings page and its Server Actions only. Unlike
 * getSessionUserId(), it also answers for a session restricted by required MFA
 * enrolment (Issue #1281), so that user can enrol. Never use it elsewhere.
 */
export async function getSessionUserIdForMfaSetup(): Promise<string | null> {
  const session = await getCookieSession();
  return session?.user?.id ?? null;
}

/** getSessionUserIdForMfaSetup(), throwing SESSION_EXPIRED when nobody is signed in. */
export async function requireMfaSetupUserId(): Promise<string> {
  const userId = await getSessionUserIdForMfaSetup();
  if (!userId) {
    throw new AppError('SESSION_EXPIRED', 'User not authenticated');
  }
  return userId;
}

/**
 * The signed-in user's id. Inside `runAsActor()` (lib/_request_scope.ts) this is
 * the user a REST route already authenticated by another credential; everywhere
 * else it is the session cookie's user.
 */
export async function getSessionUserId(): Promise<string | null> {
  return getActorOverride() ?? getCookieSessionUserId();
}

export async function getSessionUserIdOrThrow(): Promise<string> {
  const userId = await getSessionUserId();
  if (!userId) {
    throw new AppError('SESSION_EXPIRED', 'User not authenticated');
  }
  return userId;
}

export type Operation = 'create' | 'read' | 'update' | 'delete' | 'import';
export type ModelName = string;
export type OperationFlags = Record<Operation, boolean>;

/** The public permissions type: just the four effective boolean flags. Used by all components. */
export type ModelPermissions = OperationFlags;

/**
 * Rich permissions carrying sub-objects for deferred item-level resolution.
 * Returned by getModelPermissions, resolveEntityPermissions and resolveRecordPermissions.
 * Stripped to ModelPermissions via toPermissions() before passing to components.
 *
 *   general  — from global permissions + user's non-special roles
 *   creator  — from Creator role (null = no Creator role defined for this model)
 *   assignee — from Assignee role (null = no Assignee role defined for this model)
 *
 * Top-level create/read/update/delete without item context: general | creator | assignee,
 * so assertPermission on list pages passes for Creator/Assignee-only users.
 * After resolveRecordPermissions: accurately reflects the specific record.
 */
export interface RichPermissions extends OperationFlags {
  general: OperationFlags;
  creator: OperationFlags | null;
  assignee: OperationFlags | null;
}

/** The record a record-scoped check is about. Never null: a call site without a record must use an entity-only function. */
export type RecordContext = {
  creator_id?: string | null;
  assignee_id?: string | null;
  [key: string]: unknown;
};

const EMPTY_FLAGS: OperationFlags = { create: false, read: false, update: false, delete: false, import: false };
const READ_ONLY_FLAGS: OperationFlags = { create: false, read: true, update: false, delete: false, import: false };
export const SPECIAL_ROLE_NAMES = ['Creator', 'Assignee'] as const;

const ADMINISTRATOR_ROLE_NAME = 'Administrator';

/** The same permissions with every operation but `read` removed. */
function readOnly(p: RichPermissions): RichPermissions {
  const only = (f: OperationFlags): OperationFlags => ({ ...EMPTY_FLAGS, read: f.read });
  return {
    ...only(p),
    general: only(p.general),
    creator: p.creator ? only(p.creator) : null,
    assignee: p.assignee ? only(p.assignee) : null,
  };
}

function mergeFlags(a: OperationFlags, b: OperationFlags): OperationFlags {
  return {
    create: a.create || b.create,
    read: a.read || b.read,
    update: a.update || b.update,
    delete: a.delete || b.delete,
    import: a.import || b.import,
  };
}

/** Strip RichPermissions down to the five effective boolean flags for use in components. */
export async function toPermissions(p: RichPermissions): Promise<ModelPermissions> {
  return { create: p.create, read: p.read, update: p.update, delete: p.delete, import: p.import };
}

/**
 * Entity-only check: what the user may do to this entity in general, without
 * looking at any record. read/update/delete are the broadest answer
 * (general | creator | assignee), so it fits list pages and "may this user
 * ever do X" questions. It never resolves Creator/Assignee-scoped flags for a
 * specific record and must not be used to authorize an operation on one.
 * Use {@link resolveRecordPermissions} when a record is in hand.
 */
export async function resolveEntityPermissions(perms: RichPermissions): Promise<RichPermissions> {
  return perms;
}

/**
 * Record-scoped check: apply the record's creator/assignee to compute the
 * effective permissions for that one record. Creator/Assignee roles can grant
 * read/update/delete on records the user owns/is assigned to, but never grant
 * create (which is an entity-level operation).
 *
 * The record is required (the type has no null/undefined), so a call site that
 * has no record cannot reach the Creator/Assignee-scoped flags by accident --
 * it has to call {@link resolveEntityPermissions} and say so. The returned
 * read/update/delete are the record's own flags: general, plus the Creator
 * and Assignee grants that actually match this record.
 */
export async function resolveRecordPermissions(
  perms: RichPermissions,
  item: RecordContext,
  userId: string,
): Promise<RichPermissions> {
  let { read, update, delete: del } = perms.general;

  if (userId) {
    if (item.creator_id === userId && perms.creator) {
      read = read || perms.creator.read;
      update = update || perms.creator.update;
      del = del || perms.creator.delete;
    }
    if (item.assignee_id === userId && perms.assignee) {
      read = read || perms.assignee.read;
      update = update || perms.assignee.update;
      del = del || perms.assignee.delete;
    }
  }

  return {
    create: perms.general.create,
    read,
    update,
    delete: del,
    import: perms.general.import,
    general: perms.general,
    creator: perms.creator,
    assignee: perms.assignee,
  };
}

/**
 * Per-process cache of (userId, model) → permission result (Phase 2 #3 from
 * performance-plan-session.md). The original implementation ran a 3-branch OR
 * permission query (`permission.findMany`) on every server-rendered page and
 * every API call, gated only by the per-request React `cache()` wrapper —
 * which does not dedupe inside a Next.js Route Handler (see
 * `getModelPermissions`'s own doc comment below); this per-process cache is
 * what actually bounds the Route Handler cost across requests. Within one
 * request, `lib/_request_scope.ts`'s `memoizeInRequestScope` now provides
 * the real one-call guarantee `cache()`'s comment used to (incorrectly)
 * claim on its own.
 *
 * Trade-off: a user's role/permission change takes effect within one TTL
 * window. We don't track a roles_version, so changes don't invalidate
 * instantly — `invalidatePermissionCache()` is exposed for callers that need
 * tighter bounds (admin tools, role-mutation endpoints).
 *
 * Gated on NODE_ENV === 'production' — which is always true here: `next build`
 * bakes NODE_ENV=production into the bundle regardless of the runtime env
 * (.env.test's NODE_ENV=test is not honored by a built server), so the cache
 * is effectively always on for `cy:test:api` runs too. `cy.task('db:reset')`
 * resets the DB between tests but cannot reach into the server's process to
 * clear this cache; without an explicit clear, a stale cached entry would
 * silently widen permissions for the next run — see
 * `invalidatePermissionCache()` below, invoked via the
 * `/api/test-utils/reset-caches` endpoint.
 */
const PERMISSION_TTL_MS = 30 * 1000;
const PERMISSION_MAX_ENTRIES = 1000;
const permissionCacheEnabled = process.env.NODE_ENV === 'production';
type PermissionEntry = { permissions: RichPermissions; userId: string };
// Held on globalThis so the Server Actions and route handlers that clear the
// caches share one instance even when the build bundles this module separately
// for each of them (same reason as the api-key cache in lib/api-auth.ts).
const permissionCache = cacheOnGlobal(
  globalThis as unknown as Record<string, unknown>,
  '__permissionCache',
  () => new TtlLruCache<string, PermissionEntry>(PERMISSION_MAX_ENTRIES, PERMISSION_TTL_MS),
);

/**
 * The restricted API key scope that applies when resolving `userId`'s
 * permissions in this request (Issue #1124), or null when the user acts with
 * every permission they have: a session cookie, a mobile access token, an
 * unrestricted key, or a question about another user than the key's owner (a
 * notification or approval check asking what someone else may do must not be
 * narrowed by the caller's key).
 */
function restrictedApiKeyScopeFor(userId: string): ApiKeyScope | null {
  const scope = getApiKeyScope();
  return scope && scope.restricted && scope.userId === userId ? scope : null;
}

/** Cache-key suffix for a user's permission state: `full`, or the restricted key's id. */
function permissionScopeKey(userId: string): string {
  const scope = restrictedApiKeyScopeFor(userId);
  return scope ? `k:${scope.apiKeyId}` : 'full';
}

type PermissionRow = {
  name: string;
  create: boolean;
  read: boolean;
  update: boolean;
  delete: boolean;
  import: boolean;
  role: { name: string } | null;
};

/**
 * Per-process cache of userId → every permission row relevant to that user,
 * across ALL models (not just one). Backs `getPermissionRowsForUser` below.
 * Same TTL/size bounds as `permissionCache`; both are cleared together by
 * `invalidatePermissionCache()`.
 */
const permissionRowsCache = cacheOnGlobal(
  globalThis as unknown as Record<string, unknown>,
  '__permissionRowsCache',
  () => new TtlLruCache<string, PermissionRow[]>(PERMISSION_MAX_ENTRIES, PERMISSION_TTL_MS),
);

/**
 * Fetch every permission row relevant to a user in a single query, instead of
 * one `findMany` per model. `getModelPermissions` used to filter by
 * `name: model` in the query itself, so a caller that asks about N models
 * (e.g. a 25-entity cross-entity search) issued N separate queries. Dropping
 * the `name` filter here and having callers group/filter the single result
 * set by `row.name` collapses that fan-out to one query per (request, user)
 * — the existing 3-branch OR (global / role-membership / special-role) is
 * unchanged, so which rows come back for a given model is identical to
 * before.
 *
 * Layered caching, same shape as `getModelPermissions`: request-scope
 * memoization (`memoizeInRequestScope`, dedups every model a request asks
 * about into the same call — works in Route Handlers as well as Server
 * Components/Actions, unlike the React `cache()` wrapper this function also
 * carries, which only dedupes inside a React render tree), then per-process
 * TTL LRU (`permissionRowsCache`, deduplicates across requests until expiry).
 */
export const getPermissionRowsForUser = cache((resolvedUserId: string): Promise<PermissionRow[]> => {
  const scope = restrictedApiKeyScopeFor(resolvedUserId);
  const cacheKey = `${resolvedUserId}|${permissionScopeKey(resolvedUserId)}`;
  return memoizeInRequestScope(`permRows|${cacheKey}`, async () => {
    if (permissionCacheEnabled) {
      const cached = permissionRowsCache.get(cacheKey);
      if (cached) return cached;
    }

    // A restricted API key (Issue #1124) acts only with the roles associated
    // with it that the user still holds -- Creator / Assignee only when
    // associated -- and without the global (role-less) rows. A key with no
    // such role gets no row, which resolves to "no permission" below, never to
    // every permission of its user. See docs/knowledge/api-key-scope.md.
    const where = scope
      ? {
          OR: [
            {
              role: {
                users: { some: { id: resolvedUserId } },
                name: { notIn: [...SPECIAL_ROLE_NAMES] },
                api_keys: { some: { id: scope.apiKeyId } },
              },
            },
            { role: { name: { in: [...SPECIAL_ROLE_NAMES] }, api_keys: { some: { id: scope.apiKeyId } } } },
          ],
        }
      : {
        OR: [
          { role_id: null }, // Global permissions (no role)
          // Regular roles the user belongs to, excluding special roles
          {
            role: {
              users: { some: { id: resolvedUserId } },
              name: { notIn: [...SPECIAL_ROLE_NAMES] },
            },
          },
          // Always fetch all special role definitions for deferred item-level resolution
          { role: { name: { in: [...SPECIAL_ROLE_NAMES] } } },
        ],
      };

    const rows = await prisma.permission.findMany({
      where,
      select: {
        name: true,
        create: true,
        read: true,
        update: true,
        delete: true,
        import: true,
        role: { select: { name: true } },
      },
    });

    if (permissionCacheEnabled) permissionRowsCache.set(cacheKey, rows);
    return rows;
  });
});

export async function invalidatePermissionCache(): Promise<void> {
  permissionCache.clear();
  permissionRowsCache.clear();
}

/**
 * Pure (no DB access) grouping of a set of permission rows (already filtered
 * to one model, e.g. via
 * `getPermissionRowsForUser(userId).filter(row => row.name === model)`) into
 * the general/creator/assignee RichPermissions shape. `async` only to keep
 * the signature stable for its callers — there is no actual asynchronous work
 * inside.
 *
 * Shared by `getModelPermissions` below and by `buildSearchQuery`
 * (search_helpers.ts.jinja2) so the merge rule (general OR creator OR
 * assignee for read/update/delete; general-only for create/import) is
 * defined in exactly one place. Does not itself query the DB or apply the
 * `audit_log` read-only mask / SELF_ONLY_ADMIN_BYPASS_ENTITIES fallback below —
 * those are single-model special cases that cross-entity search never
 * needs (search already applies its own x-self-only handling directly in
 * the template, with no admin-bypass path).
 */
export async function deriveRichPermissionsFromRows(rows: PermissionRow[]): Promise<RichPermissions> {
  if (rows.length === 0) {
    return { ...EMPTY_FLAGS, general: { ...EMPTY_FLAGS }, creator: null, assignee: null };
  }

  let general = { ...EMPTY_FLAGS };
  let creatorFlags: OperationFlags | null = null;
  let assigneeFlags: OperationFlags | null = null;

  for (const row of rows) {
    const flags: OperationFlags = {
      create: row.create,
      read: row.read,
      update: row.update,
      delete: row.delete,
      import: row.import,
    };
    const roleName = row.role?.name;
    if (roleName === 'Creator') {
      creatorFlags = creatorFlags ? mergeFlags(creatorFlags, flags) : { ...flags };
    } else if (roleName === 'Assignee') {
      assigneeFlags = assigneeFlags ? mergeFlags(assigneeFlags, flags) : { ...flags };
    } else {
      general = mergeFlags(general, flags);
    }
  }

  // Top-level flags: broadest possible without item context.
  // create/import are general-only (special roles are item-scoped, not meaningful
  // for new items or bulk import). read/update/delete include special roles so
  // assertPermission passes for Creator/Assignee-only users on list pages.
  return {
    create: general.create,
    read: general.read || (creatorFlags?.read ?? false) || (assigneeFlags?.read ?? false),
    update: general.update || (creatorFlags?.update ?? false) || (assigneeFlags?.update ?? false),
    delete: general.delete || (creatorFlags?.delete ?? false) || (assigneeFlags?.delete ?? false),
    import: general.import,
    general,
    creator: creatorFlags,
    assignee: assigneeFlags,
  };
}

/**
 * Fetch permissions for a model and return them together with the resolved userId.
 * Returning userId avoids a separate getSessionUserId() call in callers and
 * enables fully parallel fetching alongside entity data.
 *
 * Layered caching: request-scope memoization (`memoizeInRequestScope`,
 * dedups concurrent AND sequential calls within one request — Route
 * Handler, Server Action, or Server Component render alike), then
 * per-process TTL LRU (`permissionCache`, deduplicates across requests
 * until expiry). The underlying row fetch is itself batched across every
 * model a request asks about — see `getPermissionRowsForUser`.
 *
 * This is the ONLY place in the generated app that queries the DB for a
 * user's permissions — `requireApiPermission`/`requireEntityPermission`/
 * `requireRecordPermission`/`canAccessEntity`/`canAccessRecord` all resolve through this one function (see their own doc
 * comments), so a request that asks about the same (model, userId) more
 * than once (e.g. a capabilities endpoint checking read, then update, then
 * delete on one item) issues at most one `permission.findMany` for it,
 * not one per call.
 *
 * Still wrapped in React `cache()` too: harmless where it already worked
 * (Server Component render trees dedupe there before this function's body
 * even runs), and a no-op fallback path when `memoizeInRequestScope` finds
 * no active request scope (see that module's own doc comment).
 */
export const getModelPermissions = cache(async (
  model: ModelName,
  userId?: string | null,
): Promise<{ permissions: RichPermissions; userId: string | null }> => {
  const resolvedUserId = userId ?? (await getSessionUserId());
  const empty = { ...EMPTY_FLAGS, general: { ...EMPTY_FLAGS }, creator: null, assignee: null };
  if (!resolvedUserId) {
    return { permissions: empty, userId: null };
  }

  const scopeKey = permissionScopeKey(resolvedUserId);
  return memoizeInRequestScope(`modelPerms|${resolvedUserId}|${scopeKey}|${model}`, async () => {
    const cacheKey = `${resolvedUserId}|${scopeKey}|${model}`;
    if (permissionCacheEnabled) {
      const cached = permissionCache.get(cacheKey);
      if (cached) return cached;
    }

    const allRows = await getPermissionRowsForUser(resolvedUserId);
    const rows = allRows.filter((row) => row.name === model);

    if (rows.length === 0) {
      // x-self-only entities with admin_bypass:true (cmd_536, e.g. `setting`) are
      // deliberately excluded from ALL_ENTITIES-driven permission grants — there is
      // nothing to "grant" for a self-service, per-user entity — so they never have
      // an explicit permission row for anyone. Without this fallback, the
      // privileged role's item-level bypass — trySelfOnlyAdminBypass(), which
      // independently re-checks role membership and writes the audit row inside
      // each entity's own getters — would never even be reached: this coarse
      // operation-level check would deny first. Only a READ shortcut is granted
      // — there is no admin bypass on write for these entities. The role check
      // goes through actorHoldsRole(), so an API key not associated with the
      // Administrator role does not get the shortcut (Issue #1124). Checked only in the no-rows branch so it can never shadow a real
      // grant (e.g. `dashboard`, an ordinary entity that IS in ALL_ENTITIES and can
      // have full CRUD granted through the ordinary path above).
      if (SELF_ONLY_ADMIN_BYPASS_ENTITIES.has(model)) {
        if (await actorHoldsRole(resolvedUserId, ADMINISTRATOR_ROLE_NAME)) {
          const adminPerms: RichPermissions = { ...READ_ONLY_FLAGS, general: READ_ONLY_FLAGS, creator: null, assignee: null };
          const result = { permissions: adminPerms, userId: resolvedUserId };
          if (permissionCacheEnabled) permissionCache.set(cacheKey, result);
          return result;
        }
      }
      // Default: deny all if no explicit permissions
      const full = await deriveRichPermissionsFromRows([]);
      const result = { permissions: full, userId: resolvedUserId };
      if (permissionCacheEnabled) permissionCache.set(cacheKey, result);
      return result;
    }

    const derived = await deriveRichPermissionsFromRows(rows);
    // audit_log is read-only for everyone: the database client refuses any
    // write to it (lib/prisma.ts), so a create/update/delete/import flag on an
    // audit_log permission row grants nothing and is dropped here. Read access
    // comes from an ordinary permission row (the baseline seed grants it to
    // Administrator), so an API key limited to other roles cannot read it.
    const permissions = model === 'audit_log' ? readOnly(derived) : derived;
    const result = { permissions, userId: resolvedUserId };
    if (permissionCacheEnabled) permissionCache.set(cacheKey, result);
    return result;
  });
});

/** Entity-only: may the user ever perform `operation` on this entity (any record)? */
export async function canAccessEntity(
  model: ModelName,
  operation: Operation,
  userId?: string | null,
): Promise<boolean> {
  const { permissions } = await getModelPermissions(model, userId);
  return Boolean((await resolveEntityPermissions(permissions))[operation]);
}

/** Record-scoped: may the user perform `operation` on this specific record? */
export async function canAccessRecord(
  model: ModelName,
  operation: Operation,
  item: RecordContext,
  userId?: string | null,
): Promise<boolean> {
  const { permissions, userId: resolvedUserId } = await getModelPermissions(model, userId);
  if (!resolvedUserId) return false;
  return Boolean((await resolveRecordPermissions(permissions, item, resolvedUserId))[operation]);
}

/** Builds the denial error and writes the security-event line for it. */
function permissionDenied(model: ModelName, operation: Operation): AppError {
  const error = new AppError('PERMISSION_DENIED', `Access denied: ${model}.${operation}`);
  logAuthzDenied(error);
  return error;
}

/**
 * Entity-only assertion, fetching permissions internally. Accepts an optional
 * explicit userId (for API key auth) or falls back to the session user.
 * Returns the RichPermissions for use in filtering.
 */
export async function requireEntityPermission(
  model: ModelName,
  operation: Operation,
  userId?: string | null,
): Promise<RichPermissions> {
  const { permissions } = await getModelPermissions(model, userId);
  const resolved = await resolveEntityPermissions(permissions);
  if (!resolved[operation]) {
    throw permissionDenied(model, operation);
  }
  return resolved;
}

/**
 * Record-scoped assertion: the permission is resolved against the given
 * record, so Creator/Assignee grants count only for records the user owns or
 * is assigned to. Returns the record-resolved RichPermissions.
 */
export async function requireRecordPermission(
  model: ModelName,
  operation: Operation,
  item: RecordContext,
  userId?: string | null,
): Promise<RichPermissions> {
  const { permissions, userId: resolvedUserId } = await getModelPermissions(model, userId);
  const resolved = resolvedUserId
    ? await resolveRecordPermissions(permissions, item, resolvedUserId)
    : await resolveEntityPermissions(permissions);
  if (!resolved[operation]) {
    throw permissionDenied(model, operation);
  }
  return resolved;
}

export async function assertPermission(permissions: OperationFlags, operation: Operation, model?: ModelName): Promise<void> {
  if (!permissions[operation]) {
    // A plain Error, as callers have always received; the denial is still
    // written to the security-event log once (Issue #1307).
    const error = new Error(`Access denied: ${model ?? 'model'}.${operation}`);
    logAuthzDenied(error);
    throw error;
  }
}

/**
 * Returns the IDs of the roles the current user (or given userId) acts with:
 * every role they belong to, or -- for a request authenticated by a restricted
 * API key of that user (Issue #1124) -- only those associated with the key.
 * Request-scope memoized (see `getModelPermissions`'s doc comment) so a
 * request that asks more than once (e.g. once per pending approval sibling
 * in a capabilities check) issues at most one query for it.
 */
export const getUserRoleIds = cache((userId?: string | null): Promise<string[]> => {
  return memoizeInRequestScope(`userRoleIds|${userId ?? '(session)'}`, async () => {
    const resolvedUserId = userId ?? await getSessionUserId();
    if (!resolvedUserId) return [];
    const scope = restrictedApiKeyScopeFor(resolvedUserId);
    const roles = await prisma.role.findMany({
      where: {
        users: { some: { id: resolvedUserId } },
        ...(scope ? { api_keys: { some: { id: scope.apiKeyId } } } : {}),
      },
      select: { id: true },
    });
    return roles.map((r) => r.id);
  });
});

/**
 * Whether `userId` acts as a member of the role named `roleName` in this
 * request: they belong to it and, for a request authenticated by a restricted
 * API key of theirs (Issue #1124), the key is associated with it. Use this --
 * never a direct `role.count({ where: { users: { some: … } } })` -- for a check
 * on role membership that no permission row expresses (the Administrator
 * bypass of x-self-only entities, the ScheduledTaskRunner role), so an API key
 * limited to other roles cannot pass it.
 */
export async function actorHoldsRole(userId: string, roleName: string): Promise<boolean> {
  return memoizeInRequestScope(`holdsRole|${userId}|${roleName}`, async () => {
    const scope = restrictedApiKeyScopeFor(userId);
    const count = await prisma.role.count({
      where: {
        name: roleName,
        users: { some: { id: userId } },
        ...(scope ? { api_keys: { some: { id: scope.apiKeyId } } } : {}),
      },
    });
    return count > 0;
  });
}
