import { describe, it, expect, beforeEach, vi } from 'vitest';

// Server Actions of the API key section of the settings page (Issue #1124). Every action acts on the session user's
// own keys only: a key id of another user is answered as not found and nothing is written.

const m = vi.hoisted(() => ({
  keyFindMany: vi.fn(),
  keyFindFirst: vi.fn(),
  keyCount: vi.fn(),
  keyCreate: vi.fn(),
  keyUpdate: vi.fn(),
  keyDelete: vi.fn(),
  roleFindMany: vi.fn(),
  invalidateApiKeyCache: vi.fn(),
  invalidatePermissionCache: vi.fn(),
  recordAuditEvent: vi.fn(),
}));

vi.mock('@/lib/prisma', () => {
  const client = {
    api_key: {
      findMany: m.keyFindMany,
      findFirst: m.keyFindFirst,
      count: m.keyCount,
      create: m.keyCreate,
      update: m.keyUpdate,
      delete: m.keyDelete,
    },
    role: { findMany: m.roleFindMany },
  };
  return { default: { ...client, $transaction: async (fn: (tx: typeof client) => unknown) => fn(client) } };
});
vi.mock('@/lib/authz', () => ({
  getSessionUserIdOrThrow: vi.fn(async () => 'session-user'),
  invalidatePermissionCache: m.invalidatePermissionCache,
  SPECIAL_ROLE_NAMES: ['Creator', 'Assignee'],
}));
vi.mock('@/lib/api-auth', () => ({ invalidateApiKeyCache: m.invalidateApiKeyCache }));
vi.mock('@/lib/audit-log', () => ({ recordAuditEvent: m.recordAuditEvent }));

import { issueApiKey, listApiKeys, revokeApiKey, setApiKeyExpiry, updateApiKeyScope } from './api-key-actions';
import { siteConfig } from '@/lib/site-config';
import { hashApiKey } from '@/lib/api-key';

const HELD = [{ id: 'role-sales', name: 'Sales' }];
const SPECIAL = [{ id: 'role-creator', name: 'Creator' }];

// roleOptionsFor() asks for the user's roles, then for Creator/Assignee.
function rolesAre(held = HELD, special = SPECIAL) {
  m.roleFindMany.mockImplementation(async ({ where }: { where: { users?: unknown } }) => (where.users ? held : special));
}

const keyRow = (over: Record<string, unknown> = {}) => ({
  id: 'key-1',
  name: 'CI',
  key_hint: 'mk_abcdef',
  issued_at: new Date('2026-11-01T00:00:00Z'),
  expires_at: null,
  restricted: false,
  roles: [],
  ...over,
});

beforeEach(() => {
  for (const fn of Object.values(m)) fn.mockReset();
  rolesAre();
  m.keyCount.mockResolvedValue(0);
  m.keyCreate.mockImplementation(async ({ data }: { data: Record<string, unknown> }) =>
    keyRow({ id: 'new-key', name: data.name, key_hint: data.key_hint, restricted: data.restricted, expires_at: data.expires_at }),
  );
});

describe('listApiKeys', () => {
  it("lists only the session user's keys, with the roles they can be limited to and the issue defaults", async () => {
    m.keyFindMany.mockResolvedValueOnce([keyRow(), keyRow({ id: 'key-2', restricted: true, roles: HELD })]);

    const overview = await listApiKeys();

    expect(m.keyFindMany.mock.calls[0][0].where).toEqual({ user_id: 'session-user' });
    expect(JSON.stringify(m.keyFindMany.mock.calls[0][0].select)).not.toContain('key_hash');
    expect(overview.roleOptions).toEqual([...HELD, ...SPECIAL]);
    expect(overview.defaultExpiryDays).toBe(90);
    expect(overview.maxKeys).toBe(10);
    expect(overview.keys.map((k) => [k.id, k.restricted, k.noPermission])).toEqual([
      ['key-1', false, false],
      ['key-2', true, false],
    ]);
  });

  it('marks a restricted key whose roles are all gone as having no permission', async () => {
    m.keyFindMany.mockResolvedValueOnce([
      keyRow({ restricted: true, roles: [] }),
      // An association with a role the user no longer holds counts for nothing.
      keyRow({ id: 'key-2', restricted: true, roles: [{ id: 'role-gone', name: 'Gone' }] }),
    ]);

    const { keys } = await listApiKeys();

    expect(keys.map((k) => [k.noPermission, k.roles])).toEqual([
      [true, []],
      [true, []],
    ]);
  });
});

describe('issueApiKey', () => {
  it('stores only the hash and a short hint, returns the key once and audits the issue', async () => {
    const result = await issueApiKey({ name: ' CI deploy ', restricted: false, roleIds: [] });

    if (!result.ok) throw new Error(result.reason);
    const data = m.keyCreate.mock.calls[0][0].data;
    expect(data.user_id).toBe('session-user');
    expect(data.name).toBe('CI deploy');
    expect(data.key_hash).toBe(hashApiKey(result.apiKey));
    expect(data.key_hint).toBe(result.apiKey.slice(0, 9));
    expect(data.restricted).toBe(false);
    expect(data.roles).toEqual({ connect: [] });
    expect(JSON.stringify(m.keyCreate.mock.calls[0][0])).not.toContain(result.apiKey);
    expect(JSON.stringify(result.key)).not.toContain(result.apiKey);
    expect(m.recordAuditEvent).toHaveBeenCalledWith(expect.objectContaining({
      action: 'auth:apikey.issue', actor_user_id: 'session-user', target_table: 'api_key', target_id: 'new-key',
    }));
    expect(JSON.stringify(m.recordAuditEvent.mock.calls)).not.toContain(result.apiKey);
    // Issuing never touches the user's other keys.
    expect(m.keyUpdate).not.toHaveBeenCalled();
    expect(m.keyDelete).not.toHaveBeenCalled();
  });

  it('limits a key to roles the user holds and to Creator / Assignee', async () => {
    const result = await issueApiKey({ name: 'limited', restricted: true, roleIds: ['role-sales', 'role-creator'] });

    expect(result.ok).toBe(true);
    const data = m.keyCreate.mock.calls[0][0].data;
    expect(data.restricted).toBe(true);
    expect(data.roles).toEqual({ connect: [{ id: 'role-sales' }, { id: 'role-creator' }] });
  });

  it.each([
    ['a role the user does not hold', { restricted: true, roleIds: ['role-admin'] }, 'roleNotAllowed'],
    ['no role for a restricted key', { restricted: true, roleIds: [] }, 'rolesRequired'],
    ['roles for an unrestricted key', { restricted: false, roleIds: ['role-sales'] }, 'roleNotAllowed'],
  ])('refuses %s and stores nothing', async (_label, scope, reason) => {
    expect(await issueApiKey({ name: 'x', ...scope })).toEqual({ ok: false, reason });
    expect(m.keyCreate).not.toHaveBeenCalled();
  });

  it.each([['an empty name', '  '], ['a name over 100 characters', 'n'.repeat(101)]])('refuses %s', async (_label, name) => {
    expect(await issueApiKey({ name, restricted: false, roleIds: [] })).toEqual({ ok: false, reason: 'nameInvalid' });
    expect(m.keyCreate).not.toHaveBeenCalled();
  });

  it('refuses a key past the per-user limit', async () => {
    m.keyCount.mockResolvedValueOnce(10);
    expect(await issueApiKey({ name: 'x', restricted: false, roleIds: [] })).toEqual({ ok: false, reason: 'limitReached' });
    expect(m.keyCreate).not.toHaveBeenCalled();
  });

  it('applies the site default expiry (90 days) when none is chosen, and none when the default is none', async () => {
    await issueApiKey({ name: 'x', restricted: false, roleIds: [] });
    const days = ((m.keyCreate.mock.calls[0][0].data.expires_at as Date).getTime() - Date.now()) / 86_400_000;
    expect(days).toBeGreaterThan(89.9);
    expect(days).toBeLessThan(90.1);

    const auth = siteConfig.auth as { apiKeyDefaultExpiryDays: number | null };
    const saved = auth.apiKeyDefaultExpiryDays;
    auth.apiKeyDefaultExpiryDays = null;
    try {
      await issueApiKey({ name: 'y', restricted: false, roleIds: [] });
      expect(m.keyCreate.mock.calls[1][0].data.expires_at).toBeNull();
    } finally {
      auth.apiKeyDefaultExpiryDays = saved;
    }
  });

  it('uses the expiry the owner chose, or none, and refuses a past or malformed one', async () => {
    const future = new Date(Date.now() + 7 * 86_400_000).toISOString();
    await issueApiKey({ name: 'x', expiresAt: future, restricted: false, roleIds: [] });
    expect((m.keyCreate.mock.calls[0][0].data.expires_at as Date).toISOString()).toBe(future);
    await issueApiKey({ name: 'x', expiresAt: null, restricted: false, roleIds: [] });
    expect(m.keyCreate.mock.calls[1][0].data.expires_at).toBeNull();

    for (const bad of ['2001-01-01T00:00:00.000Z', 'not-a-date']) {
      expect(await issueApiKey({ name: 'x', expiresAt: bad, restricted: false, roleIds: [] })).toEqual({ ok: false, reason: 'expiryInvalid' });
    }
    expect(m.keyCreate).toHaveBeenCalledTimes(2);
  });
});

describe('actions on one key', () => {
  it.each([
    ['updateApiKeyScope', () => updateApiKeyScope('other-users-key', { restricted: false, roleIds: [] })],
    ['setApiKeyExpiry', () => setApiKeyExpiry('other-users-key', null)],
    ['revokeApiKey', () => revokeApiKey('other-users-key')],
  ])("%s answers another user's key as not found and writes nothing", async (_label, call) => {
    m.keyFindFirst.mockResolvedValueOnce(null);

    expect(await call()).toEqual({ ok: false, reason: 'notFound' });

    expect(m.keyFindFirst.mock.calls[0][0].where).toEqual({ id: 'other-users-key', user_id: 'session-user' });
    expect(m.keyUpdate).not.toHaveBeenCalled();
    expect(m.keyDelete).not.toHaveBeenCalled();
    expect(m.recordAuditEvent).not.toHaveBeenCalled();
    expect(m.invalidateApiKeyCache).not.toHaveBeenCalled();
  });

  it('updateApiKeyScope replaces the roles and drops the cached key and permissions', async () => {
    m.keyFindFirst.mockResolvedValueOnce({ id: 'key-1', key_hash: 'hash-1' });
    m.keyUpdate.mockResolvedValueOnce(keyRow({ restricted: true, roles: HELD }));

    const result = await updateApiKeyScope('key-1', { restricted: true, roleIds: ['role-sales'] });

    expect(result).toMatchObject({ ok: true, key: { restricted: true, roles: HELD, noPermission: false } });
    expect(m.keyUpdate.mock.calls[0][0]).toMatchObject({
      where: { id: 'key-1' },
      data: { restricted: true, roles: { set: [{ id: 'role-sales' }] } },
    });
    expect(m.invalidateApiKeyCache).toHaveBeenCalledWith('hash-1');
    expect(m.invalidatePermissionCache).toHaveBeenCalled();
    expect(m.recordAuditEvent).toHaveBeenCalledWith(expect.objectContaining({ action: 'auth:apikey.scope', target_id: 'key-1' }));
  });

  it('updateApiKeyScope refuses a role the user does not hold', async () => {
    m.keyFindFirst.mockResolvedValueOnce({ id: 'key-1', key_hash: 'hash-1' });
    expect(await updateApiKeyScope('key-1', { restricted: true, roleIds: ['role-admin'] })).toEqual({ ok: false, reason: 'roleNotAllowed' });
    expect(m.keyUpdate).not.toHaveBeenCalled();
  });

  it('setApiKeyExpiry changes, clears and refuses a past expiry', async () => {
    const future = new Date(Date.now() + 86_400_000).toISOString();
    m.keyFindFirst.mockResolvedValue({ id: 'key-1', key_hash: 'hash-1' });
    m.keyUpdate.mockImplementation(async ({ data }: { data: { expires_at: Date | null } }) => keyRow({ expires_at: data.expires_at }));

    expect(await setApiKeyExpiry('key-1', future)).toMatchObject({ ok: true, key: { expiresAt: future } });
    expect(await setApiKeyExpiry('key-1', null)).toMatchObject({ ok: true, key: { expiresAt: null } });
    expect(await setApiKeyExpiry('key-1', '2001-01-01T00:00:00.000Z')).toEqual({ ok: false, reason: 'expiryInvalid' });
    expect(m.keyUpdate).toHaveBeenCalledTimes(2);
    expect(m.invalidateApiKeyCache).toHaveBeenCalledWith('hash-1');
  });

  it('revokeApiKey deletes the key and drops it from the cache', async () => {
    m.keyFindFirst.mockResolvedValueOnce({ id: 'key-1', key_hash: 'hash-1' });

    expect(await revokeApiKey('key-1')).toEqual({ ok: true });

    expect(m.keyDelete).toHaveBeenCalledWith({ where: { id: 'key-1' } });
    expect(m.invalidateApiKeyCache).toHaveBeenCalledWith('hash-1');
    expect(m.recordAuditEvent).toHaveBeenCalledWith(expect.objectContaining({ action: 'auth:apikey.revoke', target_id: 'key-1' }));
  });
});
