// AUTO-GENERATED - DO NOT EDIT (hand-edited sections: grantAllEntityPermissions, createLimitedApiUser, createSessionUserWithPermission, createApiUserWithPermission, createCrossOrgScenario)
import 'dotenv/config'
import { apiKeyHint, hashApiKey } from '@/lib/api-key';
import { PrismaPg } from '@prisma/adapter-pg'
import { PrismaClient } from '@/app/generated/prisma/client';
import { TEST_CREDENTIALS, TEST_API_KEY, getTestPasswordHash } from './test-credentials';
import { createId } from "@paralleldrive/cuid2";
import { SEED_ENTITY_GRANTS } from '../../scripts/generated/seed-entities';

// Use direct database connection for tests
// Accelerate extension is required but will use direct connection for non-Accelerate URLs
const connectionString = `${process.env.DATABASE_URL}`;

const adapter = new PrismaPg(
  { connectionString },
);

const prisma = new PrismaClient({ adapter })

/**
 * Reset test database to clean state
 */
export async function resetTestDatabase() {
  // Delete all records in correct order to respect foreign key constraints
  // Delete child tables first, then parent tables

  // audit_log and audit_log_digest are append-only: a row trigger rejects
  // DELETE, so they are emptied with TRUNCATE (which row triggers do not
  // see). The connection here is the table owner; the application role has
  // no TRUNCATE privilege. See docs/knowledge/audit-log-append-only.md.
  await prisma.$executeRaw`TRUNCATE TABLE audit_log, audit_log_digest`;

  // Level 1: account, session, api_key, approval_history, audit_log, idempotency_key, mfa_recovery_code, mobile_session, web_session
  await prisma.account.deleteMany();
  await prisma.session.deleteMany();
  await prisma.api_key.deleteMany();
  await prisma.approval_history.deleteMany();
  await prisma.idempotency_key.deleteMany();
  await prisma.mfa_recovery_code.deleteMany();
  await prisma.mobile_session.deleteMany();
  await prisma.web_session.deleteMany();

  // Level 2: app_setting, approval_request, attachment, dashboard_widget, notification, permission, reaction
  await prisma.app_setting.deleteMany();
  await prisma.approval_request.deleteMany();
  await prisma.attachment.deleteMany();
  await prisma.dashboard_widget.deleteMany();
  await prisma.notification.deleteMany();
  await prisma.permission.deleteMany();
  await prisma.reaction.deleteMany();

  // Level 3: approvable, approval_flow, attachable, comment, dashboard, organization
  await prisma.approvable.deleteMany();
  await prisma.approval_flow.deleteMany();
  await prisma.attachable.deleteMany();
  await prisma.comment.deleteMany();
  await prisma.dashboard.deleteMany();
  await prisma.organization.deleteMany();

  // Level 4: commentable, role
  await prisma.commentable.deleteMany();
  await prisma.role.deleteMany();

  // Level 5: user
  await prisma.user.deleteMany();

  // Clear in-process LRU caches (api-key, permission) on the running server.
  // Production builds keep these caches active across requests; after the
  // db delete above, the cached api_key → userId mapping would still point at
  // a deleted user_account row, causing the next write to fail with a
  // <model>_updater_id_fkey violation. The endpoint is gated by
  // TEST_RESET_TOKEN — only enabled in .env.test.
  //
  // Keyed off PORT, not NEXTAUTH_URL: PORT is what actually varies when a
  // caller overrides it to dodge a residual process on the default port
  // (e.g. `PORT=3001 npm run test:e2e:cy:api`). NEXTAUTH_URL stays pinned to
  // .env.test's default and does not track that override, so using it here
  // sends this call to a server that isn't listening — the fetch fails
  // silently (see catch below), the cache never clears, and a later request
  // resolves a stale/deleted userId, surfacing as a `<model>_x_id_fkey`
  // violation or a spurious 403 several tests later.
  const baseUrl = `http://localhost:${process.env.PORT ?? 3000}`;
  const token = process.env.TEST_RESET_TOKEN;
  if (token) {
    try {
      await fetch(`${baseUrl}/api/test-utils/reset-caches`, {
        method: 'POST',
        headers: { 'X-Test-Reset-Token': token },
      });
    } catch {
      // Server may not be reachable yet (e.g. start-server-and-test bootstrap).
      // The first test will still see a clean DB; cache survives until the
      // next reset succeeds. Not worth failing the suite over.
    }
  }
}

/**
 * Seed test database with minimal data
 */
export async function seedTestDatabase() {
  // Hash password - consistent across all environments
  const hashedPassword = await getTestPasswordHash();
  const userId = createId();
  // Create test user
  const user = await prisma.user.create({
    data: {
      id: userId,
      creator_id: userId,
      updater_id: userId,
      email: TEST_CREDENTIALS.email,
      name: TEST_CREDENTIALS.name,
      password: hashedPassword,
      api_keys: apiKeyCreate(TEST_API_KEY),
    },
  });

  return { user };
}

type _UserCreateData = Parameters<typeof prisma.user.create>[0]['data'];

/**
 * Nested-create value of `user.api_keys` for one key (Issue #1124): the database
 * stores only the key's hash and hint. `restricted` / `roleIds` limit the key
 * to roles; the default is a key with every permission of its user.
 */
export function apiKeyCreate(apiKey: string, scope: { restricted?: boolean; roleIds?: string[]; name?: string } = {}) {
  return {
    create: {
      name: scope.name ?? 'test',
      key_hash: hashApiKey(apiKey),
      key_hint: apiKeyHint(apiKey),
      restricted: scope.restricted ?? false,
      ...(scope.roleIds?.length ? { roles: { connect: scope.roleIds.map((id) => ({ id })) } } : {}),
    },
  };
}

// Creates a user whose API key is `apiKey`. The database stores only the key's hash;
// the returned user carries the plain key as `api_key` (test-only) for request headers.
export async function createKeyedUser(
  apiKey: string,
  args: { data: _UserCreateData },
  scope: { restricted?: boolean; roleIds?: string[] } = {},
) {
  const user = await prisma.user.create({
    data: { ...args.data, api_keys: apiKeyCreate(apiKey, scope) } as _UserCreateData,
  });
  return { ...user, api_key: apiKey };
}

// Entities the test Administrator gets a permission row on: every entity with generated specs, every
// entity with a REST API (also one whose specs are hand-written, x-generate.test: false), and every
// entity a labelField reaches (db_helpers_context() in code_generator/generators_test.py).
export const ALL_ENTITIES = [
  'app_setting',
  'approval_flow',
  'dashboard',
  'organization',
  'permission',
  'role',
  'user',
];

/**
 * Grant the test user the permissions a real seeded Administrator holds, via an Administrator role.
 * For every entity that `npm run db:grant-all-permissions` also covers, the operations come from the
 * same generated SEED_ENTITY_GRANTS (which respects each entity's x-generate flags), so a spec never
 * holds a right that no real role has. Entities outside SEED_ENTITY_GRANTS (for example labelField
 * targets) keep full CRUD. A spec that needs a right beyond this adds it explicitly.
 * Call after seedTestDatabase() for normal-flow tests that require access to CRUD pages.
 *
 * Required because authz.ts uses default-deny: a user with no permission records is
 * denied all operations. Only users with explicit grants (via a role) can access resources.
 */
export async function grantAllEntityPermissions(): Promise<void> {
  const testUser = await prisma.user.findUnique({
    where: { email: TEST_CREDENTIALS.email },
  });
  if (!testUser) throw new Error('Test user not found. Run db:seed first.');

  const adminRole = await prisma.role.create({
    data: {
      name: 'Administrator',
      creator_id: testUser.id,
      updater_id: testUser.id,
    },
  });

  await Promise.all(ALL_ENTITIES.map(entity => {
    const grant = SEED_ENTITY_GRANTS[entity] ?? { create: true, read: true, update: true, delete: true, import: true };
    return prisma.permission.create({
      data: {
        name: entity,
        role_id: adminRole.id,
        create: grant.create,
        read: grant.read,
        update: grant.update,
        delete: grant.delete,
        import: grant.import,
        creator_id: testUser.id,
        updater_id: testUser.id,
      },
    });
  }));

  // Read access to the audit log comes from an ordinary permission row (Issue
  // #1124), as scripts/seed-baseline.ts grants it to Administrator; any other
  // flag on it would be dropped (lib/authz.ts).
  if (!(ALL_ENTITIES as readonly string[]).includes('audit_log')) {
    await prisma.permission.create({
      data: {
        name: 'audit_log',
        role_id: adminRole.id,
        create: false,
        read: true,
        update: false,
        delete: false,
        import: false,
        creator_id: testUser.id,
        updater_id: testUser.id,
      },
    });
  }

  await prisma.user.update({
    where: { id: testUser.id },
    data: { roles: { connect: [{ id: adminRole.id }] } },
  });
}

/**
 * Create a limited API user with explicit deny permissions for a given model.
 * Returns the limited user's API key.
 *
 * How permission denial works (after default-deny change):
 * - Main test user has no roles → no permission records match → default-deny (all false)
 * - Limited user has a DenyRole with explicit false permissions → all operations denied → 403
 * createLimitedApiUser is used to test the explicit-deny path (role present but all false).
 */
export async function createLimitedApiUser(entityName: string): Promise<string> {
  const testUser = await prisma.user.findUnique({
    where: { email: TEST_CREDENTIALS.email },
  });
  if (!testUser) throw new Error('Test user not found. Run db:seed first.');

  const limitedApiKey = `test_mk_limited_${entityName}`;
  const limitedUserId = createId();

  const denyRole = await prisma.role.create({
    data: {
      name: `DenyRole_${entityName}`,
      creator_id: testUser.id,
      updater_id: testUser.id,
    },
  });

  await prisma.permission.create({
    data: {
      name: entityName,
      role_id: denyRole.id,
      create: false,
      read: false,
      update: false,
      delete: false,
      import: false,
      creator_id: testUser.id,
      updater_id: testUser.id,
    },
  });

  await prisma.user.create({
    data: {
      id: limitedUserId,
      creator_id: limitedUserId,
      updater_id: limitedUserId,
      email: `limited_${entityName}@example.com`,
      name: `Limited User (${entityName})`,
      password: 'not_needed',
      api_keys: apiKeyCreate(limitedApiKey),
      roles: { connect: [{ id: denyRole.id }] },
    },
  });

  return limitedApiKey;
}

/**
 * Create an API-key-bearing user with a custom permission set for a given model.
 * Needed for cmd_452 org-isolation X-API-Key route tests (detail GET/PUT/DELETE,
 * list, export): createLimitedApiUser only covers the all-false explicit-deny
 * case, and createSessionUserWithPermission issues no api_key (session-only).
 *
 * `organizationId`, when supplied, enrolls the new user in that one organization
 * — org membership (not `organization`-entity read permission) is what governs
 * reaching a should_filter_by_org row the actor belongs to, so a fixture
 * exercising "has the RBAC role but can't read the `organization` entity itself"
 * must still grant membership, or every should_filter_by_org PUT/DELETE
 * existence check (`api_detail_route.ts.jinja2`, `getAssociatedOrganizations`-
 * scoped) 404s before the scenario under test is ever reached — org isolation
 * firing, not the thing being tested (cmd_799). Omit it (or pass no
 * organization at all) for the original cmd_452 IDOR fixture shape: an actor
 * enrolled in zero organizations, deliberately a different org from any row's.
 */
export async function createApiUserWithPermission(
  entityName: string,
  flags: { create?: boolean; read?: boolean; update?: boolean; delete?: boolean; import?: boolean },
  label = 'custom',
  organizationId?: string,
): Promise<string> {
  const testUser = await prisma.user.findUnique({
    where: { email: TEST_CREDENTIALS.email },
  });
  if (!testUser) throw new Error('Test user not found. Run db:seed first.');

  const newUserId = createId();
  const apiKey = `test_mk_${label}_${entityName}_${newUserId}`;

  const customRole = await prisma.role.create({
    data: {
      name: `ApiRole_${label}_${entityName}_${newUserId}`,
      creator_id: testUser.id,
      updater_id: testUser.id,
    },
  });

  await prisma.permission.create({
    data: {
      name: entityName,
      role_id: customRole.id,
      create: flags.create ?? false,
      read: flags.read ?? false,
      update: flags.update ?? false,
      delete: flags.delete ?? false,
      import: flags.import ?? false,
      creator_id: testUser.id,
      updater_id: testUser.id,
    },
  });

  await prisma.user.create({
    data: {
      id: newUserId,
      creator_id: newUserId,
      updater_id: newUserId,
      email: `api_${label}_${entityName}@example.com`,
      name: `API User (${label}/${entityName})`,
      password: 'not_needed',
      api_keys: apiKeyCreate(apiKey),
      roles: { connect: [{ id: customRole.id }] },
      ...(organizationId ? { organizations: { connect: [{ id: organizationId }] } } : {}),
    },
  });

  return apiKey;
}

/**
 * Create a session-loginable user with a custom permission set for a given model.
 * Needed for testing session-based routes (e.g. CSV import/export) where authz is
 * resolved from the session cookie via getSessionUserId(), not X-API-Key —
 * createLimitedApiUser's password ('not_needed') cannot pass the login form, so it
 * cannot be used for these routes.
 * The returned user always logs in with TEST_CREDENTIALS.password (same hash as the
 * main test user); only the email differs.
 */
export async function createSessionUserWithPermission(
  entityName: string,
  flags: { create?: boolean; read?: boolean; update?: boolean; delete?: boolean; import?: boolean },
  label = 'custom',
): Promise<string> {
  const testUser = await prisma.user.findUnique({
    where: { email: TEST_CREDENTIALS.email },
  });
  if (!testUser) throw new Error('Test user not found. Run db:seed first.');

  const hashedPassword = await getTestPasswordHash();
  const newUserId = createId();
  const email = `session_${label}_${entityName}@example.com`;

  const customRole = await prisma.role.create({
    data: {
      name: `SessionRole_${label}_${entityName}_${newUserId}`,
      creator_id: testUser.id,
      updater_id: testUser.id,
    },
  });

  await prisma.permission.create({
    data: {
      name: entityName,
      role_id: customRole.id,
      create: flags.create ?? false,
      read: flags.read ?? false,
      update: flags.update ?? false,
      delete: flags.delete ?? false,
      import: flags.import ?? false,
      creator_id: testUser.id,
      updater_id: testUser.id,
    },
  });

  await prisma.user.create({
    data: {
      id: newUserId,
      creator_id: newUserId,
      updater_id: newUserId,
      email,
      name: `Session User (${label}/${entityName})`,
      password: hashedPassword,
      roles: { connect: [{ id: customRole.id }] },
    },
  });

  return email;
}

/**
 * Creates a cross-org test fixture for G3: orgA (the main
 * test user, TEST_CREDENTIALS/TEST_API_KEY, IS a member of), orgB (the main
 * test user is NOT a member of), and — when entityId is supplied — reassigns
 * that existing  row into orgB.
 *
 * Deliberately generic across entities: rather than re-deriving each entity's
 * full FK/required-field construction logic here (already handled by that
 * entity's own db:populate<Entity> task), the caller creates the row first via
 * db:populate<Entity> and passes its id in — this helper's only entity-aware
 * step is a direct Prisma reassignment of that row's organization_id, which
 * every should_filter_by_org entity has by construction. Deliberately bypasses
 * the service layer's own org-membership validation (lib/<entity>/service.ts)
 * — constructing a "row belongs to an org the actor isn't a member of" fixture
 * is the whole point, so going around that validation for fixture setup is
 * correct, not a bug.
 */
export async function createCrossOrgScenario(
  entityName: string,
  entityId?: string,
): Promise<{ orgA: { id: string }; orgB: { id: string }; entityInOrgB?: { id: string } }> {
  const testUser = await prisma.user.findUnique({
    where: { email: TEST_CREDENTIALS.email },
  });
  if (!testUser) throw new Error('Test user not found. Run db:seed first.');

  const orgA = await prisma.organization.create({
    data: {
      name: `CrossOrgA_${entityName}_${createId()}`,
      creator_id: testUser.id,
      updater_id: testUser.id,
      users: { connect: [{ id: testUser.id }] },
    },
  });
  const orgB = await prisma.organization.create({
    data: {
      name: `CrossOrgB_${entityName}_${createId()}`,
      creator_id: testUser.id,
      updater_id: testUser.id,
      // Deliberately NOT connecting testUser — orgB is the "foreign" org.
    },
  });

  let entityInOrgB: { id: string } | undefined;
  if (entityId) {
    const updated = await (prisma as Record<string, any>)[entityName].update({
      where: { id: entityId },
      data: { organization_id: orgB.id },
    });
    entityInOrgB = { id: updated.id };
  }

  return JSON.parse(JSON.stringify({ orgA: { id: orgA.id }, orgB: { id: orgB.id }, entityInOrgB }));
}

// Every Prisma model, in the same enumeration `resetTestDatabase()` already
// derives from the schema — reused here so the write-once side-effect
// round-trip probe below (cmd_941 gate 2) never drifts from the model list
// as the schema grows.
export const ALL_PRISMA_MODELS = [
  'account',
  'session',
  'api_key',
  'approval_history',
  'audit_log',
  'idempotency_key',
  'mfa_recovery_code',
  'mobile_session',
  'web_session',
  'app_setting',
  'approval_request',
  'attachment',
  'dashboard_widget',
  'notification',
  'permission',
  'reaction',
  'approvable',
  'approval_flow',
  'attachable',
  'comment',
  'dashboard',
  'organization',
  'commentable',
  'role',
  'user',
];

/**
 * cmd_941 gate 2: snapshot every OTHER Prisma model's current row content —
 * the "what did this operation touch" probe for the write-once side-effect
 * round-trip test. See docs/knowledge/write-once-side-effect-roundtrip-test.md
 * for the full pattern (create → edit → snapshot → revert-edit → snapshot →
 * assert the revert touched at least one of whatever the edit touched).
 *
 * Row order is never assumed stable: each row is serialized independently
 * and the per-model list is sorted before joining, so two snapshots compare
 * equal iff the row *content* is unchanged, regardless of return order.
 * `excludeModel` is the entity under test's own model — its own row is
 * expected to change and is not "another model".
 */
export async function snapshotOtherModels(excludeModel: string): Promise<Record<string, string>> {
  const snapshot: Record<string, string> = {};
  for (const model of ALL_PRISMA_MODELS) {
    if (model === excludeModel) continue;
    const delegate = (prisma as Record<string, any>)[model];
    if (typeof delegate?.findMany !== 'function') continue;
    const rows: unknown[] = await delegate.findMany();
    snapshot[model] = rows.map((row) => JSON.stringify(row)).sort().join('\n');
  }
  return snapshot;
}

/**
 * Models whose snapshotOtherModels() content differs between two calls —
 * i.e. were created in, updated in, or deleted from in between.
 */
export function diffTouchedModels(
  before: Record<string, string>,
  after: Record<string, string>,
): string[] {
  return Object.keys(before).filter((model) => before[model] !== after[model]);
}

export { prisma };
