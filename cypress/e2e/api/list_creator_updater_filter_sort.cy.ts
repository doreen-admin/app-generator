// Hand-written -- not part of the generated entity test set.
// GET /api/<entity>?f.creator=...&sort=updater:desc: every list filters and sorts by the creator / updater
// relations (by the user's name), as the dashboard widget filters do. role carries both audit relations.
import { TEST_API_KEY } from '../../support/test-credentials';

type Row = { id: string; name?: string };
type Page = { rows: Row[]; total: number };

const list = (query: string) =>
  cy.request({ url: `/api/role?f.name=Owned&${query}`, headers: { 'X-API-Key': TEST_API_KEY } });

const names = (res: Cypress.Response<unknown>) => ((res.body as Page).rows ?? []).map((r) => r.name);

describe('API: list filter and sort by creator / updater', () => {
  beforeEach(() => {
    cy.task('db:reset');
    cy.task('db:seed');
    cy.task('db:grantAllPermissions');
    // "Alpha Owned": created by Test User, last updated by "API User (zed/role)".
    // "Zed Owned":   created and last updated by "API User (zed/role)".
    cy.task<string>('db:createApiUserWithPermission', {
      entityName: 'role', flags: { create: true, read: true, update: true }, label: 'zed',
    }).then((otherKey) => {
      cy.request({ method: 'POST', url: '/api/role', headers: { 'X-API-Key': TEST_API_KEY }, body: { name: 'Alpha Owned' } })
        .then((res) => {
          expect(res.status).to.eq(201);
          cy.request({
            method: 'PUT', url: `/api/role/${res.body.id}`, headers: { 'X-API-Key': otherKey },
            body: { name: 'Alpha Owned', description: 'touched' },
          }).its('status').should('eq', 200);
        });
      cy.request({ method: 'POST', url: '/api/role', headers: { 'X-API-Key': otherKey }, body: { name: 'Zed Owned' } })
        .its('status').should('eq', 201);
    });
  });

  it('filters by the creator name (case-insensitive contains)', () => {
    list('f.creator=API%20USER').then((res) => {
      expect(res.status).to.eq(200);
      expect(names(res)).to.deep.equal(['Zed Owned']);
    });
    list('f.creator=test%20user').then((res) => {
      expect(names(res)).to.deep.equal(['Alpha Owned']);
    });
    list('f.creator=nobody').then((res) => {
      expect(names(res)).to.deep.equal([]);
    });
  });

  it('filters by the updater name', () => {
    list('f.updater=zed&sort=name:asc').then((res) => {
      expect(names(res)).to.deep.equal(['Alpha Owned', 'Zed Owned']);
    });
    list('f.updater=test%20user').then((res) => {
      expect(names(res)).to.deep.equal([]);
    });
  });

  it('sorts by the creator name', () => {
    list('sort=creator:asc').then((res) => {
      expect(names(res)).to.deep.equal(['Zed Owned', 'Alpha Owned']);
    });
    list('sort=creator:desc').then((res) => {
      expect(names(res)).to.deep.equal(['Alpha Owned', 'Zed Owned']);
    });
  });

  it('sorts by the updater name, then by a second column', () => {
    list('sort=updater:asc,name:desc').then((res) => {
      expect(names(res)).to.deep.equal(['Zed Owned', 'Alpha Owned']);
    });
  });
});
