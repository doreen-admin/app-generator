import { describe, it, expect, vi, beforeEach } from 'vitest';

vi.mock('@/lib/prisma', () => ({ default: {} }));
vi.mock('@/auth', () => ({ auth: vi.fn(async () => null) }));

import { pruneStaleApiKeyRoles } from './api-key-scope';

// Issue #1124: taking a role away from a user removes it from that user's API keys, so giving it back later does not
// bring it back to a key limited to it. Creator / Assignee are held by every user and never removed.

const findMany = vi.fn();
const update = vi.fn();
const tx = { api_key: { findMany, update } };

beforeEach(() => {
  findMany.mockReset();
  update.mockReset();
});

const key = (id: string, held: string[], roles: [string, string][]) => ({
  id,
  user: { roles: held.map((r) => ({ id: r })) },
  roles: roles.map(([rid, name]) => ({ id: rid, name })),
});

describe('pruneStaleApiKeyRoles', () => {
  it('removes the roles the key user no longer holds, keeps held roles and Creator / Assignee', async () => {
    findMany.mockResolvedValueOnce([
      key('k1', ['sales'], [['sales', 'Sales'], ['admin', 'Administrator'], ['creator', 'Creator'], ['assignee', 'Assignee']]),
      key('k2', ['sales'], [['sales', 'Sales']]),
    ]);

    const changed = await pruneStaleApiKeyRoles(tx, { userIds: ['u1'] });

    expect(findMany.mock.calls[0][0].where).toEqual({ OR: [{ user_id: { in: ['u1'] } }] });
    expect(update).toHaveBeenCalledTimes(1);
    expect(update).toHaveBeenCalledWith({ where: { id: 'k1' }, data: { roles: { disconnect: [{ id: 'admin' }] } } });
    expect(changed).toEqual(['k1']);
  });

  it('checks the keys associated with a changed role', async () => {
    findMany.mockResolvedValueOnce([key('k3', [], [['sales', 'Sales']])]);

    await pruneStaleApiKeyRoles(tx, { roleIds: ['sales'] });

    expect(findMany.mock.calls[0][0].where).toEqual({ OR: [{ roles: { some: { id: { in: ['sales'] } } } }] });
    expect(update).toHaveBeenCalledWith({ where: { id: 'k3' }, data: { roles: { disconnect: [{ id: 'sales' }] } } });
  });

  it('does nothing without a target', async () => {
    expect(await pruneStaleApiKeyRoles(tx, {})).toEqual([]);
    expect(findMany).not.toHaveBeenCalled();
  });
});
