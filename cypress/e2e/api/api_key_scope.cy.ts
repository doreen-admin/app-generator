// Hand-written -- not part of the generated entity test set.
// API keys limited to roles (Issue #1124, docs/knowledge/api-key-scope.md). A user may hold several keys. A key either
// uses every permission of its user, following the user's role changes, or only the roles associated with it that the
// user still holds (Creator / Assignee included). Taking a role from the user or deleting the role removes it from the
// key; a limited key left with no role has no permission -- never every permission. Role checks that no permission
// row expresses (the Administrator's audit log and x-self-only bypass) follow the key too. Erasing the user stops
// every key. Audit rows written through a key carry its id. Verified by: api_key_scope.cy.ts.
import { TEST_API_KEY, TEST_CREDENTIALS } from '../../support/test-credentials';

type Scenario = {
  userId: string;
  adminId: string;
  roles: { org: string; role: string; audit: string; permission: string; creator: string };
  keys: { full: string; onlyOrg: string; onlyRole: string; onlyCreator: string; none: string };
};

const asAdmin = { 'X-API-Key': TEST_API_KEY };

/** Status of a GET with `apiKey`. */
const status = (url: string, apiKey: string) =>
  cy.request({ url, headers: { 'X-API-Key': apiKey }, failOnStatusCode: false }).its('status');

const expectStatus = (url: string, apiKey: string, expected: number) => status(url, apiKey).should('eq', expected);

/** Sets the user's roles through the REST route, as an administrator would. */
const setUserRoles = (s: Scenario, roleIds: string[]) =>
  cy.request({
    method: 'PUT',
    url: `/api/user/${s.userId}`,
    headers: asAdmin,
    body: { name: 'Scoped Key User', roles_ids: roleIds },
  }).its('status').should('eq', 200);

describe('API: API keys limited to roles', () => {
  let s: Scenario;

  beforeEach(() => {
    cy.task('db:reset');
    cy.task('db:seed');
    cy.task('db:grantAllPermissions');
    cy.task<Scenario>('apiKeyScope:seed').then((scenario) => {
      s = scenario;
    });
  });

  it('a key uses every permission of its user, a limited key only its roles, a key with no role none', () => {
    expectStatus('/api/organization', s.keys.full, 200);
    expectStatus('/api/role', s.keys.full, 200);
    expectStatus('/api/audit_log', s.keys.full, 200);

    expectStatus('/api/organization', s.keys.onlyOrg, 200);
    expectStatus('/api/role', s.keys.onlyOrg, 403);
    expectStatus('/api/audit_log', s.keys.onlyOrg, 403);

    expectStatus('/api/organization', s.keys.onlyRole, 403);
    expectStatus('/api/role', s.keys.onlyRole, 200);

    // Creator only: the user's own settings, nothing their roles grant.
    expectStatus(`/api/setting/${s.userId}`, s.keys.onlyCreator, 200);
    expectStatus('/api/organization', s.keys.onlyCreator, 403);

    // A limited key with no role is refused everything, though its user holds three roles.
    expectStatus('/api/organization', s.keys.none, 403);
    expectStatus('/api/role', s.keys.none, 403);
    expectStatus(`/api/setting/${s.userId}`, s.keys.none, 403);
  });

  it('a key with every permission follows a role given to the user later; a limited key does not', () => {
    expectStatus('/api/permission', s.keys.full, 403);
    setUserRoles(s, [s.roles.org, s.roles.role, s.roles.audit, s.roles.permission]);
    expectStatus('/api/permission', s.keys.full, 200);
    expectStatus('/api/permission', s.keys.onlyOrg, 403);
  });

  it('taking a role from the user removes it from the key, and giving it back does not restore it', () => {
    setUserRoles(s, [s.roles.role, s.roles.audit]);
    cy.task<string[]>('apiKeyScope:keyRoleIds', s.keys.onlyOrg).should('deep.eq', []);
    expectStatus('/api/organization', s.keys.onlyOrg, 403);
    expectStatus('/api/organization', s.keys.full, 403);
    // The other keys keep their roles.
    cy.task<string[]>('apiKeyScope:keyRoleIds', s.keys.onlyRole).should('deep.eq', [s.roles.role]);
    cy.task<string[]>('apiKeyScope:keyRoleIds', s.keys.onlyCreator).should('deep.eq', [s.roles.creator]);

    setUserRoles(s, [s.roles.org, s.roles.role, s.roles.audit]);
    expectStatus('/api/organization', s.keys.full, 200);
    expectStatus('/api/organization', s.keys.onlyOrg, 403);
    cy.task<string[]>('apiKeyScope:keyRoleIds', s.keys.onlyOrg).should('deep.eq', []);
  });

  it('taking the user out of a role on the role screen removes it from the key, and audits through the key', () => {
    cy.request({
      method: 'PUT',
      url: `/api/role/${s.roles.role}`,
      headers: asAdmin,
      body: { name: 'ScopeRoleReader', description: null, users_ids: [] },
    }).its('status').should('eq', 200);
    cy.task<string[]>('apiKeyScope:keyRoleIds', s.keys.onlyRole).should('deep.eq', []);
    expectStatus('/api/role', s.keys.onlyRole, 403);
    expectStatus('/api/organization', s.keys.onlyRole, 403);

    // The role update is audited with the id of the key that made it.
    cy.task<string | null>('apiKeyScope:keyId', TEST_API_KEY).then((adminKeyId) => {
      expect(adminKeyId).to.be.a('string');
      cy.task<(string | null)[]>('apiKeyScope:auditApiKeyIds', s.roles.role).should('include', adminKeyId);
    });
  });

  it('deleting a role removes it from the key, which then has no permission rather than every permission', () => {
    cy.request({ method: 'DELETE', url: `/api/role/${s.roles.role}`, headers: asAdmin }).its('status').should('be.oneOf', [200, 204]);
    cy.task<string[]>('apiKeyScope:keyRoleIds', s.keys.onlyRole).should('deep.eq', []);
    expectStatus('/api/role', s.keys.onlyRole, 403);
    expectStatus('/api/organization', s.keys.onlyRole, 403);
    expectStatus('/api/audit_log', s.keys.onlyRole, 403);
    // The key with every permission keeps what the user still holds.
    expectStatus('/api/organization', s.keys.full, 200);
  });

  it("an administrator's key without the Administrator role reads no audit log and gets no x-self-only bypass", () => {
    const limitedAdminKey = `mk_scope_admin_creator_${'0'.repeat(40)}`;
    cy.task('apiKeyScope:addKey', { email: TEST_CREDENTIALS.email, apiKey: limitedAdminKey, roleNames: ['Creator'] });

    expectStatus('/api/audit_log', TEST_API_KEY, 200);
    expectStatus('/api/audit_log', limitedAdminKey, 403);

    // Another user's settings: the Administrator bypass with the key that carries the role, the owner-only view
    // (not found) without it.
    expectStatus(`/api/setting/${s.userId}`, TEST_API_KEY, 200);
    expectStatus(`/api/setting/${s.userId}`, limitedAdminKey, 404);
  });

  it("erasing the user stops every one of the user's keys", () => {
    expectStatus('/api/organization', s.keys.full, 200);
    cy.request({ method: 'POST', url: `/api/user/${s.userId}/actions/invalidate`, headers: asAdmin })
      .its('status').should('eq', 200);
    Object.values(s.keys).forEach((key) => {
      cy.request({ url: '/api/organization', headers: { 'X-API-Key': key }, failOnStatusCode: false }).then((res) => {
        expect(res.status, key).to.eq(401);
        expect(res.body.error).to.eq('Invalid API key.');
      });
      cy.task<string | null>('apiKeyScope:keyId', key).should('eq', null);
    });
    // The administrator's own key is unaffected.
    expectStatus('/api/organization', TEST_API_KEY, 200);
  });
});
