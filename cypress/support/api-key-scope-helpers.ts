// Hand-written Cypress task helpers for cypress/e2e/api/api_key_scope.cy.ts (Issue #1124): a user holding three roles,
// with API keys that use every permission, some of the roles, Creator only, or no role at all.
import 'dotenv/config';
import { apiKeyHint, hashApiKey } from '@/lib/api-key';
import { createId } from '@paralleldrive/cuid2';
import { prisma } from './db-helpers';
import { TEST_CREDENTIALS } from './test-credentials';

export type ApiKeyScopeScenario = {
  userId: string;
  adminId: string;
  roles: { org: string; role: string; audit: string; permission: string; creator: string };
  keys: { full: string; onlyOrg: string; onlyRole: string; onlyCreator: string; none: string };
};

const KEY = (label: string) => `mk_scope_${label}_${'0'.repeat(48)}`;

async function permissionRole(name: string, entity: string, actorId: string): Promise<string> {
  const role = await prisma.role.create({ data: { name, creator_id: actorId, updater_id: actorId } });
  await prisma.permission.create({
    data: {
      name: entity,
      role_id: role.id,
      create: false,
      read: true,
      update: false,
      delete: false,
      import: false,
      creator_id: actorId,
      updater_id: actorId,
    },
  });
  return role.id;
}

function keyCreate(apiKey: string, name: string, restricted: boolean, roleIds: string[] = []) {
  return {
    name,
    key_hash: hashApiKey(apiKey),
    key_hint: apiKeyHint(apiKey),
    restricted,
    ...(roleIds.length ? { roles: { connect: roleIds.map((id) => ({ id })) } } : {}),
  };
}

/**
 * Seeds the scenario. Run after db:reset, db:seed and db:grantAllPermissions: the admin (TEST_CREDENTIALS) changes
 * the user's roles and erases them through the REST routes, as an operator would.
 */
export async function seedApiKeyScopeScenario(): Promise<ApiKeyScopeScenario> {
  const admin = await prisma.user.findUnique({ where: { email: TEST_CREDENTIALS.email } });
  if (!admin) throw new Error('Test user not found. Run db:seed first.');
  // Erasing a user is the user entity's invalidate action, which needs `delete` on it (Issue #848).
  await prisma.permission.updateMany({ where: { name: 'user', role: { name: 'Administrator' } }, data: { delete: true } });

  const org = await permissionRole('ScopeOrgReader', 'organization', admin.id);
  const role = await permissionRole('ScopeRoleReader', 'role', admin.id);
  const audit = await permissionRole('ScopeAuditor', 'audit_log', admin.id);
  const permission = await permissionRole('ScopePermissionReader', 'permission', admin.id);

  // Creator grants reading one's own settings (as scripts/seed-baseline.ts seeds it).
  let creator = await prisma.role.findFirst({ where: { name: 'Creator' } });
  if (!creator) creator = await prisma.role.create({ data: { name: 'Creator', creator_id: admin.id, updater_id: admin.id } });
  await prisma.permission.upsert({
    where: { name_role_id: { name: 'setting', role_id: creator.id } },
    update: { read: true },
    create: {
      name: 'setting', role_id: creator.id, create: false, read: true, update: false, delete: false, import: false,
      creator_id: admin.id, updater_id: admin.id,
    },
  });

  // Administrator reads every user's settings through a general row, as scripts/seed-baseline.ts grants it (the
  // read shortcut of lib/authz.ts applies only while no `setting` row exists at all, and Creator has one above).
  const adminRole = await prisma.role.findFirstOrThrow({ where: { name: 'Administrator', users: { some: { id: admin.id } } } });
  await prisma.permission.upsert({
    where: { name_role_id: { name: 'setting', role_id: adminRole.id } },
    update: { read: true },
    create: {
      name: 'setting', role_id: adminRole.id, create: false, read: true, update: false, delete: false, import: false,
      creator_id: admin.id, updater_id: admin.id,
    },
  });

  const keys = {
    full: KEY('full'),
    onlyOrg: KEY('org'),
    onlyRole: KEY('role'),
    onlyCreator: KEY('creator'),
    none: KEY('none'),
  };
  // Its own creator, as a registered user is: its settings row is its own (x-self-only).
  const userId = createId();
  const user = await prisma.user.create({
    data: {
      id: userId,
      email: 'api_key_scope@example.com',
      name: 'Scoped Key User',
      password: 'not_needed',
      creator_id: userId,
      updater_id: userId,
      roles: { connect: [{ id: org }, { id: role }, { id: audit }] },
      api_keys: {
        create: [
          keyCreate(keys.full, 'full', false),
          keyCreate(keys.onlyOrg, 'onlyOrg', true, [org]),
          keyCreate(keys.onlyRole, 'onlyRole', true, [role]),
          keyCreate(keys.onlyCreator, 'onlyCreator', true, [creator.id]),
          keyCreate(keys.none, 'none', true),
        ],
      },
    },
  });
  return { userId: user.id, adminId: admin.id, roles: { org, role, audit, permission, creator: creator.id }, keys };
}

/** Adds a key to the user with `email`, limited to the roles named (none = every permission). */
export async function addApiKey(params: { email: string; apiKey: string; roleNames?: string[] }): Promise<null> {
  const user = await prisma.user.findUniqueOrThrow({ where: { email: params.email } });
  const roleIds = params.roleNames?.length
    ? (await prisma.role.findMany({ where: { name: { in: params.roleNames } }, select: { id: true } })).map((r) => r.id)
    : [];
  await prisma.api_key.create({
    data: { user_id: user.id, ...keyCreate(params.apiKey, 'added', Boolean(params.roleNames?.length), roleIds) },
  });
  return null;
}

/** The ids of the roles the key is associated with, sorted. */
export async function apiKeyRoleIds(apiKey: string): Promise<string[]> {
  const row = await prisma.api_key.findUniqueOrThrow({
    where: { key_hash: hashApiKey(apiKey) },
    select: { roles: { select: { id: true } } },
  });
  return row.roles.map((r) => r.id).sort();
}

/** The id of the API key row of `apiKey`, or null when there is none. */
export async function apiKeyId(apiKey: string): Promise<string | null> {
  const row = await prisma.api_key.findUnique({ where: { key_hash: hashApiKey(apiKey) }, select: { id: true } });
  return row?.id ?? null;
}

/** The api_key_id of every audit row about the record `targetId`. */
export async function auditApiKeyIds(targetId: string): Promise<(string | null)[]> {
  const rows = await prisma.audit_log.findMany({ where: { target_id: targetId }, select: { api_key_id: true } });
  return rows.map((r) => r.api_key_id);
}
