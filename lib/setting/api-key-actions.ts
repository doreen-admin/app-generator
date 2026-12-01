'use server';

import prisma from '@/lib/prisma';
import { getSessionUserIdOrThrow, invalidatePermissionCache, SPECIAL_ROLE_NAMES } from '@/lib/authz';
import { apiKeyHint, generateApiKey, hashApiKey } from '@/lib/api-key';
import { invalidateApiKeyCache } from '@/lib/api-auth';
import { recordAuditEvent } from '@/lib/audit-log';
import {
  ApiKeyExpiryError,
  getDefaultApiKeyExpiry,
  getDefaultApiKeyExpiryDays,
  parseRequestedApiKeyExpiry,
} from '@/lib/api-key-expiry';
import { getApiKeyMaxPerUser } from '@/lib/api-key-limits';

// Server Actions of the API key section of the account settings page
// (components/setting/ApiKeyPanel.tsx; Issue #1124, docs/knowledge/api-key-scope.md).
// Every action acts on the session user's own keys only: none takes a user id,
// and a key id of another user is answered as not found.

export type ApiKeyRoleRef = { id: string; name: string };

export type ApiKeySummary = {
  id: string;
  name: string;
  /** `mk_` and the first characters of the key, or `(migrated)`. */
  hint: string;
  issuedAt: string;
  expiresAt: string | null;
  /** True when the expiry has passed. */
  expired: boolean;
  /** false: every permission of the user; true: only `roles`. */
  restricted: boolean;
  /** Roles the key is associated with (empty for an unrestricted key). */
  roles: ApiKeyRoleRef[];
  /** A restricted key left with no role: it is refused every operation. */
  noPermission: boolean;
};

export type ApiKeyOverview = {
  keys: ApiKeySummary[];
  /** Roles a key can be associated with: the user's roles, then Creator and Assignee. */
  roleOptions: ApiKeyRoleRef[];
  /** Days a newly issued key lives unless its owner picks otherwise; null = never expires. */
  defaultExpiryDays: number | null;
  /** How many keys one user may hold. */
  maxKeys: number;
};

/** Why an action refused its input; the panel shows a message per reason. */
export type ApiKeyRefusal =
  | 'notFound'
  | 'nameInvalid'
  | 'expiryInvalid'
  | 'rolesRequired'
  | 'roleNotAllowed'
  | 'limitReached';

export type ApiKeyResult<T> = ({ ok: true } & T) | { ok: false; reason: ApiKeyRefusal };

export type ApiKeyScopeInput = { restricted: boolean; roleIds: string[] };

const NAME_MAX_LENGTH = 100;

const KEY_SELECT = {
  id: true,
  name: true,
  key_hint: true,
  issued_at: true,
  expires_at: true,
  restricted: true,
  roles: { select: { id: true, name: true }, orderBy: { name: 'asc' as const } },
} as const;

type KeyRow = {
  id: string;
  name: string;
  key_hint: string;
  issued_at: Date;
  expires_at: Date | null;
  restricted: boolean;
  roles: ApiKeyRoleRef[];
};

/** The roles `userId` may associate a key with: theirs, then Creator and Assignee. */
async function roleOptionsFor(userId: string): Promise<ApiKeyRoleRef[]> {
  const [held, special] = await Promise.all([
    prisma.role.findMany({
      where: { users: { some: { id: userId } }, name: { notIn: [...SPECIAL_ROLE_NAMES] } },
      select: { id: true, name: true },
      orderBy: { name: 'asc' },
    }),
    prisma.role.findMany({
      where: { name: { in: [...SPECIAL_ROLE_NAMES] } },
      select: { id: true, name: true },
      orderBy: { name: 'asc' },
    }),
  ]);
  return [...held, ...special];
}

function toSummary(row: KeyRow, allowedRoleIds: Set<string>): ApiKeySummary {
  // The association of a role the user no longer holds is removed when the
  // membership changes; filtering here as well keeps the page right if one
  // was missed (permission resolution ignores it too).
  const roles = row.roles.filter((r) => allowedRoleIds.has(r.id));
  return {
    id: row.id,
    name: row.name,
    hint: row.key_hint,
    issuedAt: row.issued_at.toISOString(),
    expiresAt: row.expires_at?.toISOString() ?? null,
    expired: row.expires_at !== null && row.expires_at.getTime() <= Date.now(),
    restricted: row.restricted,
    roles: row.restricted ? roles : [],
    noPermission: row.restricted && roles.length === 0,
  };
}

/** Validates a requested scope against the roles the user may use. */
function checkScope(scope: ApiKeyScopeInput, options: ApiKeyRoleRef[]): ApiKeyRefusal | null {
  if (typeof scope?.restricted !== 'boolean' || !Array.isArray(scope.roleIds)) return 'roleNotAllowed';
  if (!scope.restricted) return scope.roleIds.length === 0 ? null : 'roleNotAllowed';
  if (scope.roleIds.length === 0) return 'rolesRequired';
  const allowed = new Set(options.map((r) => r.id));
  return scope.roleIds.every((id) => typeof id === 'string' && allowed.has(id)) ? null : 'roleNotAllowed';
}

function parseExpiry(value: string | null | undefined): Date | null | ApiKeyRefusal {
  if (value === undefined) return getDefaultApiKeyExpiry();
  try {
    return parseRequestedApiKeyExpiry(value);
  } catch (e) {
    if (e instanceof ApiKeyExpiryError) return 'expiryInvalid';
    throw e;
  }
}

/** The session user's keys, the roles a key can be limited to and the issue defaults. */
export async function listApiKeys(): Promise<ApiKeyOverview> {
  const userId = await getSessionUserIdOrThrow();
  const [rows, roleOptions] = await Promise.all([
    prisma.api_key.findMany({ where: { user_id: userId }, select: KEY_SELECT, orderBy: { issued_at: 'desc' } }),
    roleOptionsFor(userId),
  ]);
  const allowed = new Set(roleOptions.map((r) => r.id));
  return {
    keys: rows.map((row) => toSummary(row, allowed)),
    roleOptions,
    defaultExpiryDays: getDefaultApiKeyExpiryDays(),
    maxKeys: getApiKeyMaxPerUser(),
  };
}

/**
 * Issues a new API key for the session user and returns it. This is the only
 * time the key exists in readable form: the database receives its SHA-256 hash
 * and a short hint. Keys already issued are not affected.
 *
 * `expiresAt`: an ISO date-time in the future, `null` for a key that never
 * expires, or omitted for the site default (`siteConfig.auth.apiKeyDefaultExpiryDays`).
 * `restricted: false` issues a key with every permission of the user (no
 * roles); `restricted: true` one limited to `roleIds`, at least one of the
 * user's roles or Creator / Assignee.
 */
export async function issueApiKey(input: {
  name: string;
  expiresAt?: string | null;
} & ApiKeyScopeInput): Promise<ApiKeyResult<{ apiKey: string; key: ApiKeySummary }>> {
  const userId = await getSessionUserIdOrThrow();
  const name = typeof input?.name === 'string' ? input.name.trim() : '';
  if (name.length === 0 || name.length > NAME_MAX_LENGTH) return { ok: false, reason: 'nameInvalid' };
  const expiresAt = parseExpiry(input.expiresAt);
  if (typeof expiresAt === 'string') return { ok: false, reason: expiresAt };
  const roleOptions = await roleOptionsFor(userId);
  const scopeRefusal = checkScope(input, roleOptions);
  if (scopeRefusal) return { ok: false, reason: scopeRefusal };

  const apiKey = generateApiKey();
  const row = await prisma.$transaction(async (tx) => {
    // Counted in the transaction that creates the key. Concurrent requests can
    // still pass it together: the limit bounds how many keys accumulate, it is
    // not a security boundary.
    const count = await tx.api_key.count({ where: { user_id: userId } });
    if (count >= getApiKeyMaxPerUser()) return null;
    const created = await tx.api_key.create({
      data: {
        user_id: userId,
        name,
        key_hash: hashApiKey(apiKey),
        key_hint: apiKeyHint(apiKey),
        restricted: input.restricted,
        expires_at: expiresAt,
        roles: { connect: [...new Set(input.roleIds)].map((id) => ({ id })) },
      },
      select: KEY_SELECT,
    });
    await recordAuditEvent({
      action: 'auth:apikey.issue',
      actor_user_id: userId,
      target_table: 'api_key',
      target_id: created.id,
      tx,
    });
    return created;
  });
  if (!row) return { ok: false, reason: 'limitReached' };
  return { ok: true, apiKey, key: toSummary(row, new Set(roleOptions.map((r) => r.id))) };
}

/** The session user's key `id` with its hash, or null when it is not theirs. */
async function ownKey(userId: string, id: unknown): Promise<{ id: string; key_hash: string } | null> {
  if (typeof id !== 'string' || id.length === 0) return null;
  return prisma.api_key.findFirst({ where: { id, user_id: userId }, select: { id: true, key_hash: true } });
}

/**
 * Changes what the session user's key `id` may do: every permission of the
 * user, or only the given roles. The key itself does not change.
 */
export async function updateApiKeyScope(id: string, scope: ApiKeyScopeInput): Promise<ApiKeyResult<{ key: ApiKeySummary }>> {
  const userId = await getSessionUserIdOrThrow();
  const current = await ownKey(userId, id);
  if (!current) return { ok: false, reason: 'notFound' };
  const roleOptions = await roleOptionsFor(userId);
  const scopeRefusal = checkScope(scope, roleOptions);
  if (scopeRefusal) return { ok: false, reason: scopeRefusal };

  const row = await prisma.$transaction(async (tx) => {
    const updated = await tx.api_key.update({
      where: { id: current.id },
      data: {
        restricted: scope.restricted,
        roles: { set: [...new Set(scope.roleIds)].map((roleId) => ({ id: roleId })) },
      },
      select: KEY_SELECT,
    });
    await recordAuditEvent({
      action: 'auth:apikey.scope',
      actor_user_id: userId,
      target_table: 'api_key',
      target_id: current.id,
      tx,
    });
    return updated;
  });
  // The mode is cached with the key, the permissions it resolves to per key.
  invalidateApiKeyCache(current.key_hash);
  await invalidatePermissionCache();
  return { ok: true, key: toSummary(row, new Set(roleOptions.map((r) => r.id))) };
}

/**
 * Changes or clears the expiry of the session user's key `id` without issuing a
 * new one. `null` clears it (the key never expires); a date must be in the future.
 */
export async function setApiKeyExpiry(id: string, expiresAt: string | null): Promise<ApiKeyResult<{ key: ApiKeySummary }>> {
  const userId = await getSessionUserIdOrThrow();
  const expiry = parseExpiry(expiresAt === undefined ? null : expiresAt);
  if (typeof expiry === 'string') return { ok: false, reason: expiry };
  const current = await ownKey(userId, id);
  if (!current) return { ok: false, reason: 'notFound' };

  const row = await prisma.$transaction(async (tx) => {
    const updated = await tx.api_key.update({
      where: { id: current.id },
      data: { expires_at: expiry },
      select: KEY_SELECT,
    });
    await recordAuditEvent({
      action: 'auth:apikey.expiry',
      actor_user_id: userId,
      target_table: 'api_key',
      target_id: current.id,
      tx,
    });
    return updated;
  });
  invalidateApiKeyCache(current.key_hash);
  const roleOptions = await roleOptionsFor(userId);
  return { ok: true, key: toSummary(row, new Set(roleOptions.map((r) => r.id))) };
}

/** Revokes (deletes) the session user's key `id`. It stops working at once on this server. */
export async function revokeApiKey(id: string): Promise<ApiKeyResult<object>> {
  const userId = await getSessionUserIdOrThrow();
  const current = await ownKey(userId, id);
  if (!current) return { ok: false, reason: 'notFound' };
  await prisma.$transaction(async (tx) => {
    await tx.api_key.delete({ where: { id: current.id } });
    await recordAuditEvent({
      action: 'auth:apikey.revoke',
      actor_user_id: userId,
      target_table: 'api_key',
      target_id: current.id,
      tx,
    });
  });
  invalidateApiKeyCache(current.key_hash);
  await invalidatePermissionCache();
  return { ok: true };
}
