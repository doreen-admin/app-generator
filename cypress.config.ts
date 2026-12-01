import { loadEnvConfig } from '@next/env'
loadEnvConfig(process.cwd(), false);

const port = process.env.PORT;
if (!port) {
  throw new Error('[cypress.config] PORT not set. Ensure .env.test defines PORT and NODE_ENV=test is set.');
}

import { defineConfig } from "cypress";
import { getGeneratedTasks } from "./cypress/support/generated-tasks";

export default defineConfig({
  e2e: {
    baseUrl: `http://localhost:${port}`,
    setupNodeEvents(on, config) {
      config.defaultCommandTimeout = 10000; // Increase default command timeout to 10 seconds

      // Load project-specific task registrations if present.
      // prj:sync copies prj/cypress/support/project-tasks.ts here.
      // Falls back to empty object when no project-tasks.ts exists (base template).
      let projectTasks: Record<string, (...args: any[]) => any> = {};
      try {
        const mod = require('./cypress/support/project-tasks') as {
          getProjectTasks?: () => Record<string, (...args: any[]) => any>;
        };
        if (typeof mod.getProjectTasks === 'function') {
          projectTasks = mod.getProjectTasks();
        }
      } catch {
        // No project-specific tasks file — base generator default
      }

      // Task to reset and seed database before tests
      on('task', {
        async 'db:reset'() {
          const { resetTestDatabase, prisma } = require('./cypress/support/db-helpers');
          await resetTestDatabase();
          // Ensure search extensions exist after reset. Tagged `$executeRaw`
          // (not `$executeRawUnsafe`): the statement is a fixed literal with
          // no runtime-supplied value at all (issue #737 raw SQL audit).
          await prisma.$executeRaw`CREATE EXTENSION IF NOT EXISTS pg_trgm`;
          // Phase 1.2: re-seat the bootstrap tenant after the wipe so the
          // NOT NULL user.tenant_id constraint is satisfiable in subsequent
          // seeding. Removed when ticket 3.5 folds this into the generated
          // db-helpers.
          const { ensureDefaultTenant } = require('./cypress/support/_tenant');
          await ensureDefaultTenant();
          return null;
        },
        async 'db:seed'() {
          const { seedTestDatabase } = require('./cypress/support/db-helpers');
          await seedTestDatabase();
          return null;
        },
        async 'db:seedDashboardWithWidget'(params: { entityName: string; groupByField: string; widgetName: string }) {
          const { seedDashboardWithWidget } = require('./cypress/support/dashboard-widget-seed');
          return await seedDashboardWithWidget(params);
        },
        async 'db:runDashboardFilterMigration'(rows: Array<{ id: string; filter_field: string | null; filter_value: string | null }>) {
          const { runDashboardFilterMigration } = require('./cypress/support/dashboard-filter-migration');
          return await runDashboardFilterMigration(rows);
        },
        async 'db:grantAllPermissions'() {
          const { grantAllEntityPermissions } = require('./cypress/support/db-helpers');
          await grantAllEntityPermissions();
          return null;
        },
        // Creator-role grant for one entity (the role is created when the seed has not
        // already). Item-level specs use it to prove a Creator/Assignee grant applies only
        // to the caller's own records, not to every record of the model.
        async 'db:grantCreatorRolePermission'(params: {
          entityName: string;
          flags: { create?: boolean; read?: boolean; update?: boolean; delete?: boolean; import?: boolean };
        }) {
          const { prisma } = require('./cypress/support/db-helpers');
          const { TEST_CREDENTIALS } = require('./cypress/support/test-credentials');
          const admin = await prisma.user.findUnique({ where: { email: TEST_CREDENTIALS.email } });
          if (!admin) throw new Error('Test user not found. Run db:seed first.');
          let role = await prisma.role.findFirst({ where: { name: 'Creator' } });
          if (!role) {
            role = await prisma.role.create({ data: { name: 'Creator', creator_id: admin.id, updater_id: admin.id } });
          }
          const flags = { create: false, read: false, update: false, delete: false, import: false, ...params.flags };
          await prisma.permission.upsert({
            where: { name_role_id: { name: params.entityName, role_id: role.id } },
            update: flags,
            create: { name: params.entityName, role_id: role.id, creator_id: admin.id, updater_id: admin.id, ...flags },
          });
          return null;
        },
        // Security test helpers (cypress/support/security_helpers.ts): check the claimed matrix cell and
        // status against .security-manifest.json, and re-read rows from the database.
        async 'security:checkCell'(params: { cell: Record<string, string>; status: number }) {
          const { assertCellAndStatus } = require('./test/helpers/security_core');
          const { loadManifest } = require('./test/helpers/security_manifest');
          assertCellAndStatus(params.cell, params.status, loadManifest());
          return null;
        },
        async 'security:snapshot'(params: { model: string; where?: Record<string, unknown>; include?: Record<string, unknown> }) {
          const { prisma } = require('./cypress/support/db-helpers');
          const rows = await (prisma as Record<string, any>)[params.model].findMany({
            where: params.where ?? {},
            orderBy: { id: 'asc' },
            ...(params.include ? { include: params.include } : {}),
          });
          return JSON.parse(JSON.stringify(rows));
        },
        // Reference-shape security tests (security_helpers.ts: seedRow / updateRow / seedScopedActor):
        // rows of any model written straight to the database, to place a referenced row in another
        // organization or outside the actor's Creator / Assignee scope.
        async 'security:seedRow'(params: { model: string; data: Record<string, unknown> }) {
          const { seedRow } = require('./cypress/support/security_seed');
          return await seedRow(params.model, params.data);
        },
        async 'security:updateRow'(params: { model: string; id: string; data: Record<string, unknown> }) {
          const { updateRow } = require('./cypress/support/security_seed');
          return await updateRow(params.model, params.id, params.data);
        },
        async 'security:seedScopedActor'(params: {
          label: string;
          organizationIds: string[];
          grants: Array<{ entity: string; scope: 'general' | 'Creator' | 'Assignee'; flags: Record<string, boolean> }>;
        }) {
          const { seedScopedActor } = require('./cypress/support/security_seed');
          return await seedScopedActor(params.label, params.organizationIds, params.grants);
        },
        async 'db:createLimitedApiUser'(modelName: string) {
          const { createLimitedApiUser } = require('./cypress/support/db-helpers');
          return await createLimitedApiUser(modelName);
        },
        // cmd_328 batch2: session-loginable actor with a custom permission set, for
        // testing session-based routes (CSV import/export) that createLimitedApiUser
        // (X-API-Key only, unusable password) cannot reach.
        async 'db:createSessionUserWithPermission'(params: {
          entityName: string;
          flags: { create?: boolean; read?: boolean; update?: boolean; delete?: boolean; import?: boolean };
          label?: string;
        }) {
          const { createSessionUserWithPermission } = require('./cypress/support/db-helpers');
          return await createSessionUserWithPermission(params.entityName, params.flags, params.label);
        },
        // cmd_695: mutate an already-granted session user's permission flags
        // mid-test (e.g. read:true,delete:true at page-load, then delete:false
        // before submit) — the error-message-delivery specs use this to
        // simulate a permission revoked between page load and Server Action
        // submit, which is the only reliable way to reach the
        // requirePermission()-denied branch of a Server Action without the
        // page's own assertPermission() gate blocking navigation first (both
        // read the same DB row, so a static permission set can't disagree
        // with itself). Assumes the user has exactly one role with exactly
        // one permission row for entityName, which is how
        // createSessionUserWithPermission above constructs it.
        async 'db:setEntityPermission'(params: {
          email: string;
          entityName: string;
          flags: { create?: boolean; read?: boolean; update?: boolean; delete?: boolean; import?: boolean };
        }) {
          const { prisma } = require('./cypress/support/db-helpers');
          const user = await prisma.user.findUnique({ where: { email: params.email }, include: { roles: true } });
          if (!user) throw new Error(`db:setEntityPermission: user not found: ${params.email}`);
          const roleId = user.roles[0]?.id;
          if (!roleId) throw new Error(`db:setEntityPermission: user ${params.email} has no role`);
          await prisma.permission.updateMany({
            where: { role_id: roleId, name: params.entityName },
            data: params.flags,
          });
          return null;
        },
        // cmd_452: X-API-Key-bearing actor with a custom permission set for the
        // org-isolation IDOR fixture (API-route tests: detail GET/PUT/DELETE,
        // list, export). cmd_799: optional organizationId enrolls the actor in
        // that one organization, when a test needs "belongs to the row's org
        // but lacks organization-entity read permission" rather than "belongs
        // to zero organizations".
        async 'db:createApiUserWithPermission'(params: {
          entityName: string;
          flags: { create?: boolean; read?: boolean; update?: boolean; delete?: boolean; import?: boolean };
          label?: string;
          organizationId?: string;
        }) {
          const { createApiUserWithPermission } = require('./cypress/support/db-helpers');
          return await createApiUserWithPermission(params.entityName, params.flags, params.label, params.organizationId);
        },
        // G3: cross-org isolation fixture — orgA (test user is a
        // member), orgB (test user is not), optionally reassigning an
        // existing entity row into orgB.
        async 'db:createCrossOrgScenario'(params: { entityName: string; entityId?: string }) {
          const { createCrossOrgScenario } = require('./cypress/support/db-helpers');
          return await createCrossOrgScenario(params.entityName, params.entityId);
        },
        async 'db:seedMfaUser'() {
          const { seedMfaTestUser } = require('./cypress/support/mfa-helpers');
          return await seedMfaTestUser();
        },
        async 'db:seedSsoMfaUser'() {
          const { seedSsoMfaTestUser } = require('./cypress/support/mfa-helpers');
          return await seedSsoMfaTestUser();
        },
        // app-generator#576 regression coverage (cypress/e2e/auth/settings_avatar_save.cy.ts)
        async 'db:seedSettingsSaveUser'() {
          const { seedSettingsSaveTestUser } = require('./cypress/support/settings-save-helpers');
          return await seedSettingsSaveTestUser();
        },
        async 'db:seedSsoSettingsSaveUser'() {
          const { seedSsoSettingsSaveTestUser } = require('./cypress/support/settings-save-helpers');
          return await seedSsoSettingsSaveTestUser();
        },
        async 'db:getCredentialState'(email: string) {
          const { getCredentialState } = require('./cypress/support/settings-save-helpers');
          return await getCredentialState(email);
        },
        // API key storage coverage (cypress/e2e/api/api_key_storage.cy.ts)
        async 'db:getApiKeyStorage'(email: string) {
          const { getApiKeyStorage } = require('./cypress/support/settings-save-helpers');
          return await getApiKeyStorage(email);
        },
        async 'db:setApiKeyExpiry'({ email, expiresAt }: { email: string; expiresAt: string | null }) {
          const { setApiKeyExpiryInDb } = require('./cypress/support/settings-save-helpers');
          return await setApiKeyExpiryInDb(email, expiresAt);
        },
        async 'db:sqlSha256'(value: string) {
          const { sqlSha256 } = require('./cypress/support/settings-save-helpers');
          return await sqlSha256(value);
        },
        // API key scope coverage (cypress/e2e/api/api_key_scope.cy.ts, Issue #1124)
        async 'apiKeyScope:seed'() {
          const { seedApiKeyScopeScenario } = require('./cypress/support/api-key-scope-helpers');
          return await seedApiKeyScopeScenario();
        },
        async 'apiKeyScope:addKey'(params: { email: string; apiKey: string; roleNames?: string[] }) {
          const { addApiKey } = require('./cypress/support/api-key-scope-helpers');
          return await addApiKey(params);
        },
        async 'apiKeyScope:keyRoleIds'(apiKey: string) {
          const { apiKeyRoleIds } = require('./cypress/support/api-key-scope-helpers');
          return await apiKeyRoleIds(apiKey);
        },
        async 'apiKeyScope:keyId'(apiKey: string) {
          const { apiKeyId } = require('./cypress/support/api-key-scope-helpers');
          return await apiKeyId(apiKey);
        },
        async 'apiKeyScope:auditApiKeyIds'(targetId: string) {
          const { auditApiKeyIds } = require('./cypress/support/api-key-scope-helpers');
          return await auditApiKeyIds(targetId);
        },
        async 'apiKey:hash'(value: string) {
          const { hashForSpec } = require('./cypress/support/settings-save-helpers');
          return hashForSpec(value);
        },
        async 'db:countAuditLogRowsMentioning'(needle: string) {
          const { countAuditLogRowsMentioning } = require('./cypress/support/settings-save-helpers');
          return await countAuditLogRowsMentioning(needle);
        },
        async 'generateTotp'(secret: string) {
          const otplib = require('otplib');
          return otplib.generateSync({ secret });
        },
        // Code for the following 30 s step. A TOTP code is single-use, so a
        // test that signs in and then confirms a second action in the same
        // window must use the next step (accepted via the verify tolerance).
        async 'generateNextTotp'(secret: string) {
          const otplib = require('otplib');
          return otplib.generateSync({ secret, epoch: Math.floor(Date.now() / 1000) + 30 });
        },
        // Hand-written fixtures for the mobile token-auth tests (not part of
        // the generated entity-driven task set above).
        async 'db:createPasswordlessUser'() {
          // SSO-provisioned user (password === null) — must be rejected by
          // POST /api/mobile/auth/token identically to an unknown email.
          const { prisma } = require('./cypress/support/db-helpers');
          const { createId } = require('@paralleldrive/cuid2');
          const userId = createId();
          const user = await prisma.user.create({
            data: {
              id: userId,
              creator_id: userId,
              updater_id: userId,
              email: `sso-${userId}@example.com`,
              name: 'SSO Only User',
              password: null,
            },
          });
          return JSON.parse(JSON.stringify({ email: user.email }));
        },
        async 'db:createSecondMobileUser'() {
          // A second, distinct password-loginable user (unlike
          // db:createSecondUser, which sets an unusable placeholder password)
          // — for cross-user ownership checks on the mobile session endpoints.
          const { prisma } = require('./cypress/support/db-helpers');
          const { createId } = require('@paralleldrive/cuid2');
          const bcrypt = require('bcryptjs');
          const password = 'password123';
          const userId = createId();
          const user = await prisma.user.create({
            data: {
              id: userId,
              creator_id: userId,
              updater_id: userId,
              email: `mobile-second-${userId}@example.com`,
              name: 'Second Mobile User',
              password: await bcrypt.hash(password, 10),
            },
          });
          return JSON.parse(JSON.stringify({ id: user.id, email: user.email, password }));
        },
        async 'db:createAnonymizedMobileUser'() {
          // GDPR-anonymized user that still carries a valid password hash, so
          // the login flow reaches the explicit anonymized_at guard
          // rather than being rejected earlier by the
          // password-null guard.
          const { prisma } = require('./cypress/support/db-helpers');
          const { createId } = require('@paralleldrive/cuid2');
          const bcrypt = require('bcryptjs');
          const password = 'password123';
          const userId = createId();
          const user = await prisma.user.create({
            data: {
              id: userId,
              creator_id: userId,
              updater_id: userId,
              email: `anon-${userId}@example.com`,
              name: 'Anonymized User',
              password: await bcrypt.hash(password, 10),
              anonymized_at: new Date(),
            },
          });
          return JSON.parse(JSON.stringify({ email: user.email, password }));
        },
        // Signs an arbitrary-payload HS256 JWT with the real AUTH_SECRET —
        // used to construct a token that is well-formed and correctly signed
        // but deliberately missing (or wrong on) the `type: "mobile_access"`
        // claim, simulating what a NextAuth-style HS256 JWT would look like
        // if it reached authenticate()/requireMobileAuth(). This is the
        // precise code path that needs a test: the type
        // claim is the ONLY discriminator, and every verification path must
        // check it.
        // Fires two POST /api/mobile/auth/refresh calls with the SAME
        // refresh_token via Promise.all — genuine HTTP-level concurrency,
        // which a sequential cy.request() chain cannot express. This is the
        // only way to deterministically exercise the refresh compare-and-swap
        // race branch (both requests read the same pre-rotation hash before
        // either commits): a simple sequential reuse of an already-rotated
        // token never reaches that branch.
        async 'raceRefresh'(params: { baseUrl: string; refreshToken: string }) {
          // Open several server-side database connections first, so the two
          // racing requests are more likely to run at the same time. Unknown
          // tokens only trigger a read and are answered with 401.
          await Promise.all(
            [1, 2, 3, 4].map(() =>
              fetch(`${params.baseUrl}/api/mobile/auth/refresh`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ refresh_token: 'warm-up' }),
              }).then((res) => res.text()),
            ),
          );
          const [a, b] = await Promise.all(
            [1, 2].map(async () => {
              const res = await fetch(`${params.baseUrl}/api/mobile/auth/refresh`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ refresh_token: params.refreshToken }),
              });
              return { status: res.status, body: await res.json().catch(() => null) };
            }),
          );
          return [a, b];
        },
        async 'signRawJwtWithAuthSecret'(payload: Record<string, unknown>) {
          const { SignJWT } = require('jose');
          const secret = process.env.AUTH_SECRET;
          if (!secret) throw new Error('AUTH_SECRET not set in test env');
          const jwt = await new SignJWT(payload)
            .setProtectedHeader({ alg: 'HS256', typ: 'JWT' })
            .setIssuedAt()
            .setExpirationTime('15m')
            .sign(new TextEncoder().encode(secret));
          return jwt;
        },
        async 'db:createTestComment'() {
          const { prisma } = require('./cypress/support/db-helpers');
          const { TEST_CREDENTIALS } = require('./cypress/support/test-credentials');
          const testUser = await prisma.user.findUnique({
            where: { email: TEST_CREDENTIALS.email },
          });
          if (!testUser) throw new Error('Test user not found. Run db:seed first.');
          const commentable = await prisma.commentable.create({ data: {} });
          const comment = await prisma.comment.create({
            data: {
              message: 'Test comment for reaction e2e',
              commentable_id: commentable.id,
              creator_id: testUser.id,
            },
          });
          return JSON.parse(JSON.stringify({ commentId: comment.id, userId: testUser.id }));
        },
        async 'db:createUserWithName'(params: { name: string }) {
          // Creates a user row with a caller-chosen (possibly duplicate) name,
          // owned by the session test user. Used by CSV import tests to set up
          // natural-key match scenarios (cmd_328).
          const { prisma } = require('./cypress/support/db-helpers');
          const { TEST_CREDENTIALS } = require('./cypress/support/test-credentials');
          const { createId } = require('@paralleldrive/cuid2');
          const testUser = await prisma.user.findUnique({ where: { email: TEST_CREDENTIALS.email } });
          if (!testUser) throw new Error('Test user not found. Run db:seed first.');
          const newUserId = createId();
          const record = await prisma.user.create({
            data: {
              id: newUserId,
              creator_id: testUser.id,
              updater_id: testUser.id,
              email: `${newUserId}@example.com`,
              name: params.name,
              password: 'not_needed',
            },
          });
          return JSON.parse(JSON.stringify(record));
        },
        async 'db:createOrganizationWithName'(params: { name: string; description?: string | null }) {
          // Creates an organization row with a caller-chosen name/description,
          // owned by the session test user. `organization` is the CSV
          // import/export test vehicle for a plain, freely-settable string
          // column (cmd_793: `user.image` moved to a direct-attachment FK and
          // is no longer such a column — see cypress/e2e/api/user_import.cy.ts
          // and cypress/e2e/api/round_trip.cy.ts).
          const { prisma } = require('./cypress/support/db-helpers');
          const { TEST_CREDENTIALS } = require('./cypress/support/test-credentials');
          const { createId } = require('@paralleldrive/cuid2');
          const testUser = await prisma.user.findUnique({ where: { email: TEST_CREDENTIALS.email } });
          if (!testUser) throw new Error('Test user not found. Run db:seed first.');
          const newOrgId = createId();
          const record = await prisma.organization.create({
            data: {
              id: newOrgId,
              creator_id: testUser.id,
              updater_id: testUser.id,
              name: params.name,
              description: params.description ?? null,
            },
          });
          return JSON.parse(JSON.stringify(record));
        },
        // cmd_421 Batch4: resource/product attachment
        // view/edit-boundary + permission + org-scope regression spec.
        async 'db:addUserToOrganizationByEmail'(params: { email: string; organizationId: string }) {
          const { addUserToOrganizationByEmail } = require('./cypress/support/attachment/helper');
          await addUserToOrganizationByEmail(params.email, params.organizationId);
          return null;
        },
        async 'db:getAttachableAttachments'(params: { attachableId: string }) {
          const { getAttachableAttachments } = require('./cypress/support/attachment/helper');
          return await getAttachableAttachments(params.attachableId);
        },
        async 'db:seedAttachment'(params: { attachableId: string; type: number; name: string; path: string; order?: number }) {
          const { seedAttachment } = require('./cypress/support/attachment/helper');
          return await seedAttachment(params);
        },
        async 'db:grantAdditionalEntityPermission'(params: { email: string; entityName: string; flags: { create?: boolean; read?: boolean; update?: boolean; delete?: boolean; import?: boolean } }) {
          const { grantAdditionalEntityPermission } = require('./cypress/support/attachment/helper');
          await grantAdditionalEntityPermission(params.email, params.entityName, params.flags);
          return null;
        },
        async 'db:createSecondUser'() {
          const { prisma } = require('./cypress/support/db-helpers');
          const { createId } = require('@paralleldrive/cuid2');
          const user2Id = createId();
          const { hashApiKey } = require('./lib/api-key');
          const user2ApiKey = 'test_mk_user2_00000000000000000000000000000000000000000000000000000000000';
          await prisma.user.create({
            data: {
              id: user2Id,
              creator_id: user2Id,
              updater_id: user2Id,
              email: 'testuser2_reaction@example.com',
              name: 'Test User 2',
              password: 'not_needed',
              api_keys: { create: { name: 'test', key_hash: hashApiKey(user2ApiKey), key_hint: 'test_mk_user' } },
            },
          });
          return user2ApiKey;
        },
        async 'db:deleteTestComment'(commentId: string) {
          const { prisma } = require('./cypress/support/db-helpers');
          await prisma.comment.delete({ where: { id: commentId } });
          return null;
        },
        async 'db:populateOrganizationWithUser'(length: number) {
          // Creates organizations and enrolls the test user as a member.
          // Required for searchAssociatedOrganizationOptions which filters by user membership.
          const { prisma } = require('./cypress/support/db-helpers');
          const { TEST_CREDENTIALS } = require('./cypress/support/test-credentials');
          const testUser = await prisma.user.findUnique({ where: { email: TEST_CREDENTIALS.email } });
          if (!testUser) throw new Error('Test user not found. Make sure db:seed has run first.');
          const records = [];
          for (let i = 1; i <= length; i++) {
            const record = await prisma.organization.create({
              data: {
                name: `Organization ${i}`,
                creator_id: testUser.id,
                updater_id: testUser.id,
                users: { connect: [{ id: testUser.id }] },
              },
            });
            records.push(record);
          }
          return JSON.parse(JSON.stringify(records));
        },
        async 'db:createOrganizationJa'(params: { name: string }) {
          // Creates a Japanese-named organization enrolled by the test user (for Japanese text search tests).
          const { prisma } = require('./cypress/support/db-helpers');
          const { TEST_CREDENTIALS } = require('./cypress/support/test-credentials');
          const testUser = await prisma.user.findUnique({ where: { email: TEST_CREDENTIALS.email } });
          if (!testUser) throw new Error('Test user not found. Make sure db:seed has run first.');
          const record = await prisma.organization.create({
            data: {
              name: params.name,
              creator_id: testUser.id,
              updater_id: testUser.id,
              users: { connect: [{ id: testUser.id }] },
            },
          });
          return JSON.parse(JSON.stringify(record));
        },
        async 'db:createCreatorOnlyRoleUser'() {
          // Creates a user with only a 'Creator' special role for 'role' model (no general read).
          // Also creates one role owned by this user for search isolation testing.
          const { prisma } = require('./cypress/support/db-helpers');
          const { TEST_CREDENTIALS } = require('./cypress/support/test-credentials');
          const { createId } = require('@paralleldrive/cuid2');
          const testUser = await prisma.user.findUnique({ where: { email: TEST_CREDENTIALS.email } });
          if (!testUser) throw new Error('Test user not found. Make sure db:seed has run first.');
          const creatorUserId = createId();
          const { hashApiKey } = require('./lib/api-key');
          const creatorApiKey = 'test_mk_creator_only_role_000000000000000000000000000000000000000';
          // Create the 'Creator' special role (role name must be exactly 'Creator')
          const creatorRole = await prisma.role.create({
            data: {
              name: 'Creator',
              creator_id: testUser.id,
              updater_id: testUser.id,
            },
          });
          // Grant creator.read for 'role' model via the Creator role
          await prisma.permission.create({
            data: {
              name: 'role',
              role_id: creatorRole.id,
              create: true,
              read: true,
              update: true,
              delete: true,
              creator_id: testUser.id,
              updater_id: testUser.id,
            },
          });
          // Create the creator-only user
          await prisma.user.create({
            data: {
              id: creatorUserId,
              creator_id: creatorUserId,
              updater_id: creatorUserId,
              email: 'creator_only_role_search@example.com',
              name: 'Creator Only User (Search Test)',
              password: 'not_needed',
              api_keys: { create: { name: 'test', key_hash: hashApiKey(creatorApiKey), key_hint: 'test_mk_crea' } },
              roles: { connect: [{ id: creatorRole.id }] },
            },
          });
          // Create a role owned by this creator-only user (name contains 'Role' for search match)
          const ownedRole = await prisma.role.create({
            data: {
              name: 'RoleOwnedByCreatorUser',
              description: 'Role for creator-only search isolation test',
              creator_id: creatorUserId,
              updater_id: creatorUserId,
            },
          });
          return JSON.parse(JSON.stringify({ apiKey: creatorApiKey, ownedRoleId: ownedRole.id }));
        },
        ...getGeneratedTasks(),
        async 'db:getApprovableById'(params: { approvable_id: string }) {
          const { getApprovableById } = require('./cypress/support/approval_test_helpers');
          return await getApprovableById(params.approvable_id);
        },
        async 'db:getPendingApprovalRequest'(params: { approvable_id: string }) {
          const { getPendingApprovalRequest } = require('./cypress/support/approval_test_helpers');
          return await getPendingApprovalRequest(params.approvable_id);
        },
        async 'db:setupMultiStageApprovalFixture'() {
          const { setupMultiStageApprovalFixture } = require('./cypress/support/approval_test_helpers');
          return await setupMultiStageApprovalFixture();
        },
        async 'db:populateAuditLog'(length: number) {
          const { populateAuditLogData } = require('./cypress/support/audit_log/helper');
          return await populateAuditLogData(length);
        },
        async 'db:populateAuditLogFull'(length: number) {
          const { populateAuditLogFullData } = require('./cypress/support/audit_log/helper');
          return await populateAuditLogFullData(length);
        },
        async 'db:createAuditLogWithMetadata'(params: { actorUserId: string; metadata: Record<string, unknown> }) {
          const { prisma } = require('./cypress/support/db-helpers');
          const row = await prisma.audit_log.create({
            data: { action: 'test_action', actor_user_id: params.actorUserId, metadata: params.metadata },
          });
          return JSON.parse(JSON.stringify(row));
        },
        async 'db:getAuditLogByActor'(actorUserId: string) {
          const { prisma } = require('./cypress/support/db-helpers');
          const rows = await prisma.audit_log.findMany({ where: { actor_user_id: actorUserId } });
          return JSON.parse(JSON.stringify(rows));
        },
        async 'db:getAuditLogById'(rowId: string) {
          const { prisma } = require('./cypress/support/db-helpers');
          const row = await prisma.audit_log.findFirst({ where: { id: rowId } });
          return JSON.parse(JSON.stringify(row));
        },
        async 'compliance:anonymizeUser'(userId: string) {
          // Calls anonymizeUser directly in the Node.js task process (bypasses HTTP server),
          // ensuring tests run against the current source file, not the compiled bundle.
          const { anonymizeUser } = require('./lib/compliance/anonymize_user');
          const result = await anonymizeUser(userId);
          return JSON.parse(JSON.stringify(result));
        },
        // cmd_941 gate 2: write-once side-effect round-trip probe. See
        // docs/knowledge/write-once-side-effect-roundtrip-test.md.
        async 'db:snapshotOtherModels'(excludeModel: string) {
          const { snapshotOtherModels } = require('./cypress/support/db-helpers');
          return await snapshotOtherModels(excludeModel);
        },
        ...projectTasks,
      });

      return config;
    },
    retries: { runMode: 1, openMode: 0 },
    scrollBehavior: 'center',
    video: false,
  },
});
