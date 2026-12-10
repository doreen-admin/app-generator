import { TEST_API_KEY } from '../../../support/test-credentials';

// The save rule behind ac_run's narrowed pickers (custom_validation/ac_run.ts, Issue #1493): the
// REST routes refuse a version of another plan and a parameter set not linked to the version
// with 422, and write nothing. Data: db:seedAcChain (cypress/support/project-tasks.ts).
type Ids = Record<string, string>;
type Run = { id: string; name: string; ac_plan_id: string; ac_version_id: string; ac_param_id: string | null };

const headers = { 'X-API-Key': TEST_API_KEY };

function post(body: object) {
  return cy.request({ method: 'POST', url: '/api/ac_run', headers, body, failOnStatusCode: false });
}

function expectRefused(res: Cypress.Response<any>, field: string) {
  expect(res.status).to.eq(422);
  expect(res.body.code).to.eq('VALIDATION');
  expect(res.body.field).to.eq(field);
}

describe('API: ac_run refuses values outside the picker context', () => {
  let ids: Ids;

  beforeEach(() => {
    cy.task('db:reset');
    cy.task('db:seed');
    cy.task('db:grantAllPermissions');
    cy.task<Ids>('db:seedAcChain').then((v) => (ids = v));
  });

  it('create: a version of another plan is refused and nothing is written', () => {
    post({ name: 'Wrong Plan', ac_plan_id: ids['Plan One'], ac_version_id: ids['Shared Two'], ac_param_id: null }).then((res) => {
      expectRefused(res, 'ac_version_id');
    });
    cy.task<Run[]>('db:getAcRuns').should('have.length', 0);
  });

  it('create: a parameter set not linked to the version is refused and nothing is written', () => {
    post({ name: 'Wrong Param', ac_plan_id: ids['Plan One'], ac_version_id: ids['Shared One'], ac_param_id: ids['Param Two'] }).then((res) => {
      expectRefused(res, 'ac_param_id');
    });
    cy.task<Run[]>('db:getAcRuns').should('have.length', 0);
  });

  it('update: moving to a version of another plan is refused and the row is unchanged', () => {
    const valid = { name: 'Good Run', ac_plan_id: ids['Plan One'], ac_version_id: ids['Shared One'], ac_param_id: ids['Param One'] };
    post(valid).then((created) => {
      expect(created.status).to.eq(201);
      const id = created.body.id as string;
      cy.request({
        method: 'PUT',
        url: `/api/ac_run/${id}`,
        headers,
        failOnStatusCode: false,
        body: { ...valid, ac_version_id: ids['Beta Version'], ac_param_id: null },
      }).then((res) => expectRefused(res, 'ac_version_id'));
      cy.task<Run[]>('db:getAcRuns').then((rows) => {
        expect(rows).to.have.length(1);
        expect(rows[0].ac_version_id).to.eq(ids['Shared One']);
        expect(rows[0].ac_param_id).to.eq(ids['Param One']);
      });
    });
  });
});
