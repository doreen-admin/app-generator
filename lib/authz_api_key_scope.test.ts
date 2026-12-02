/**
 * API key scope in permission resolution (Issue #1124, docs/knowledge/api-key-scope.md).
 *
 * A request authenticated by a restricted API key acts only with the roles
 * associated with the key that the user still holds: the permission rows,
 * role-membership checks (actorHoldsRole) and the role ids used by approvals
 * (getUserRoleIds) are all narrowed to them, global rows are left out, and a
 * key with no such role resolves to no permission at all. An unrestricted key,
 * a session and a question about another user are not narrowed.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';

const { permissionFindMany, roleCount, roleFindMany } = vi.hoisted(() => ({
  permissionFindMany: vi.fn(),
  roleCount: vi.fn(),
  roleFindMany: vi.fn(),
}));

vi.mock('@/lib/prisma', () => ({
  default: { permission: { findMany: permissionFindMany }, role: { count: roleCount, findMany: roleFindMany } },
}));
vi.mock('@/auth', () => ({ auth: vi.fn(async () => ({ user: { id: 'session-user' } })) }));

import { actorHoldsRole, getModelPermissions, getPermissionRowsForUser, getUserRoleIds } from './authz';
import { enterRequestScope, runInRequestScope, setApiKeyScope } from './_request_scope';

const USER = 'key-owner';
const KEY = 'key-1';

function withKey<T>(restricted: boolean, fn: () => Promise<T>): Promise<T> {
  return runInRequestScope(() => {
    enterRequestScope();
    setApiKeyScope({ userId: USER, apiKeyId: KEY, restricted });
    return fn();
  });
}
const withoutKey = <T>(fn: () => Promise<T>) => runInRequestScope(fn);

const row = (name: string, roleName: string | null, flags: Partial<Record<'create' | 'read' | 'update' | 'delete' | 'import', boolean>>) => ({
  name,
  create: false,
  read: false,
  update: false,
  delete: false,
  import: false,
  ...flags,
  role: roleName ? { name: roleName } : null,
});

beforeEach(() => {
  permissionFindMany.mockReset();
  roleCount.mockReset();
  roleFindMany.mockReset();
});

describe('permission rows', () => {
  it('a restricted key asks only for the rows of its roles the user holds, without global rows', async () => {
    permissionFindMany.mockResolvedValueOnce([]);
    await withKey(true, () => getPermissionRowsForUser(USER));
    const where = permissionFindMany.mock.calls[0][0].where;
    expect(where).toEqual({
      OR: [
        {
          role: {
            users: { some: { id: USER } },
            name: { notIn: ['Creator', 'Assignee'] },
            api_keys: { some: { id: KEY } },
          },
        },
        { role: { name: { in: ['Creator', 'Assignee'] }, api_keys: { some: { id: KEY } } } },
      ],
    });
    expect(JSON.stringify(where)).not.toContain('"role_id":null');
  });

  it.each([
    ['an unrestricted key', (fn: () => Promise<unknown>) => withKey(false, fn)],
    ['a session', withoutKey],
  ])('%s asks for every row of the user, global rows included', async (_label, run) => {
    permissionFindMany.mockResolvedValueOnce([]);
    await run(() => getPermissionRowsForUser(USER));
    const where = permissionFindMany.mock.calls[0][0].where;
    expect(where.OR[0]).toEqual({ role_id: null });
    expect(JSON.stringify(where)).not.toContain('api_keys');
  });

  it("a restricted key does not narrow a question about another user's permissions", async () => {
    permissionFindMany.mockResolvedValueOnce([]);
    await withKey(true, () => getPermissionRowsForUser('someone-else'));
    const where = permissionFindMany.mock.calls[0][0].where;
    expect(where.OR[0]).toEqual({ role_id: null });
    expect(JSON.stringify(where)).not.toContain('api_keys');
  });

  it('a restricted key with no remaining role resolves to no permission, never to every permission', async () => {
    permissionFindMany.mockResolvedValueOnce([]);
    const { permissions } = await withKey(true, () => getModelPermissions('organization', USER));
    expect(permissions).toMatchObject({ create: false, read: false, update: false, delete: false, import: false });
    expect(permissions.creator).toBeNull();
    expect(permissions.assignee).toBeNull();
  });

  it('a restricted key resolves the flags of the rows it gets', async () => {
    permissionFindMany.mockResolvedValueOnce([row('organization', 'Sales', { read: true })]);
    const { permissions } = await withKey(true, () => getModelPermissions('organization', USER));
    expect(permissions.read).toBe(true);
    expect(permissions.update).toBe(false);
  });
});

describe('audit_log', () => {
  it('is read through an ordinary permission row, and only read is ever granted', async () => {
    permissionFindMany.mockResolvedValueOnce([
      row('audit_log', 'Auditor', { create: true, read: true, update: true, delete: true, import: true }),
    ]);
    const { permissions } = await withoutKey(() => getModelPermissions('audit_log', USER));
    expect(permissions).toMatchObject({ create: false, read: true, update: false, delete: false, import: false });
    expect(permissions.general).toEqual({ create: false, read: true, update: false, delete: false, import: false });
  });

  it('is denied without a permission row, whatever role the user holds', async () => {
    permissionFindMany.mockResolvedValueOnce([]);
    const { permissions } = await withoutKey(() => getModelPermissions('audit_log', USER));
    expect(permissions.read).toBe(false);
    expect(roleCount).not.toHaveBeenCalled();
  });
});

describe('role membership checks', () => {
  it('actorHoldsRole: a restricted key counts only a role associated with it', async () => {
    roleCount.mockResolvedValueOnce(0);
    expect(await withKey(true, () => actorHoldsRole(USER, 'Administrator'))).toBe(false);
    expect(roleCount).toHaveBeenCalledWith({
      where: { name: 'Administrator', users: { some: { id: USER } }, api_keys: { some: { id: KEY } } },
    });
  });

  it('actorHoldsRole: an unrestricted key and a session count the membership alone', async () => {
    roleCount.mockResolvedValue(1);
    expect(await withKey(false, () => actorHoldsRole(USER, 'Administrator'))).toBe(true);
    expect(await withoutKey(() => actorHoldsRole(USER, 'Administrator'))).toBe(true);
    for (const call of roleCount.mock.calls) {
      expect(call[0]).toEqual({ where: { name: 'Administrator', users: { some: { id: USER } } } });
    }
  });

  it('getUserRoleIds: a restricted key returns only the roles associated with it', async () => {
    roleFindMany.mockResolvedValueOnce([{ id: 'role-a' }]);
    expect(await withKey(true, () => getUserRoleIds(USER))).toEqual(['role-a']);
    expect(roleFindMany.mock.calls[0][0].where).toEqual({
      users: { some: { id: USER } },
      api_keys: { some: { id: KEY } },
    });
  });

  it('getUserRoleIds: a session returns every role of the user', async () => {
    roleFindMany.mockResolvedValueOnce([{ id: 'role-a' }, { id: 'role-b' }]);
    expect(await withoutKey(() => getUserRoleIds(USER))).toEqual(['role-a', 'role-b']);
    expect(roleFindMany.mock.calls[0][0].where).toEqual({ users: { some: { id: USER } } });
  });

  it('the Administrator read shortcut of x-self-only entities needs the role on a restricted key', async () => {
    permissionFindMany.mockResolvedValueOnce([]);
    roleCount.mockResolvedValueOnce(0);
    const { permissions } = await withKey(true, () => getModelPermissions('setting', USER));
    expect(permissions.read).toBe(false);
    expect(roleCount.mock.calls[0][0].where.api_keys).toEqual({ some: { id: KEY } });
  });
});
