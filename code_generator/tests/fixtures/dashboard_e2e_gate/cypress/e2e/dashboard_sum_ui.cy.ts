// Hand-written -- not part of the generated entity test set.
// A dashboard widget that sums a numeric field (Issue #1473) in the browser: the editor offers the value field for a
// sum only, listing the data source's numeric columns (dg_ticket.points, Int, and dg_ticket.amount, Decimal); the
// saved widget names the summed field on its card; a pie chart refuses to draw a negative sum and says why, while a
// column chart draws it.
import { TEST_API_KEY, TEST_CREDENTIALS } from '../../support/test-credentials';

const asKey = { 'X-API-Key': TEST_API_KEY };

// Two tickets of project Apollo: 10.10 and -30.25 (a refund), so the sum of amount is negative.
function seedTickets() {
  return cy.task<Array<{ organization_id: string }>>('db:populateDgProject', 1).then(([seed]) => {
    const org = seed.organization_id;
    const post = (path: string, body: Record<string, unknown>) =>
      cy.request({ method: 'POST', url: `/api/${path}`, headers: asKey, body }).then((res) => res.body.id as string);
    return post('dg_project', { name: 'Apollo', organization_id: org }).then((apollo) => {
      const ticket = { status: 'open', points: 3, is_urgent: false, project_id: apollo, organization_id: org };
      post('dg_ticket', { ...ticket, title: 'Login bug', amount: '10.10' });
      post('dg_ticket', { ...ticket, title: 'Refund', amount: '-30.25' });
    });
  });
}

function createDashboard(widget: Record<string, unknown>) {
  return cy.request({
    method: 'POST',
    url: '/api/dashboard',
    headers: asKey,
    body: {
      name: 'Amount board',
      widgets: [{ name: 'Amount', entity_name: 'dg_ticket', group_by_field: 'project_id', timezone: 'utc', order: 0, ...widget }],
    },
  }).then((res) => res.body.id as string);
}

/** Picks an option of one of the widget row's dropdowns, found by its label. */
function pick(label: string, option: RegExp) {
  cy.contains('label', label).parent().find('input[role="combobox"]').click();
  cy.document().its('body').find('[role="listbox"]').contains('[role="option"]', option).click();
}

describe('Dashboard widget sum (editor and chart)', () => {
  beforeEach(() => {
    cy.task('db:reset');
    cy.task('db:seed');
    cy.task('db:grantAllPermissions');
    Cypress.session.clearAllSavedSessions();
    cy.clearCookies();
    cy.clearLocalStorage();
    cy.visit('/en/');
    cy.login(TEST_CREDENTIALS.email, TEST_CREDENTIALS.password);
    seedTickets();
  });

  it('builds a widget that sums a Decimal field and names the field on its card', () => {
    cy.visit('/en/dashboard/new');
    cy.fillField('Name', 'Amount board');
    cy.contains('button', 'Add widget').click();
    cy.get('[data-testid="widget-row-0"]').within(() => {
      cy.get('input').first().type('Amount per project');
      pick('Entity Name', /^Dg Ticket$/);
      pick('Group By Field', /^Project/);
      cy.contains('label', 'Value Field').should('not.exist');
      pick('Aggregate', /^Sum$/);
      cy.contains('Sum needs a Value field').should('be.visible');
      // Only the numeric columns are offered, each with its kind.
      cy.contains('label', 'Value Field').parent().find('input[role="combobox"]').click();
    });
    cy.document().its('body').find('[role="listbox"]').within(() => {
      cy.contains('[role="option"]', /^Points \(number\)$/).should('exist');
      cy.contains('[role="option"]', /^Title/).should('not.exist');
      cy.contains('[role="option"]', /^Amount \(decimal\)$/).click();
    });
    cy.contains('Sum needs a Value field').should('not.exist');
    cy.clickButton('Save');
    cy.url().should('not.include', '/dashboard/new');
    cy.request({ url: '/api/dashboard', headers: asKey }).then((list) => {
      const rows = (list.body.rows ?? list.body.data ?? list.body) as Array<{ id: string; name: string }>;
      const id = rows.find((r) => r.name === 'Amount board')!.id;
      cy.request({ url: `/api/dashboard/${id}`, headers: asKey }).its('body.widgets.0')
        .should('deep.include', { aggregate: 'sum', value_field: 'amount' });
      cy.visit(`/en/dashboard/view/${id}`);
      cy.contains('sum of Amount, grouped by').should('be.visible');
      cy.contains('Apollo').should('be.visible');
      cy.contains('The chart could not be loaded').should('not.exist');
    });
  });

  it('refuses to draw a negative sum in a pie chart, and draws it in a column chart', () => {
    createDashboard({ chart_type: 'pie', aggregate: 'sum', value_field: 'amount' }).then((id) => {
      cy.visit(`/en/dashboard/view/${id}`);
      cy.contains('A pie chart cannot show a negative value (-20.15)').should('be.visible');
    });
    createDashboard({ chart_type: 'column', aggregate: 'sum', value_field: 'amount' }).then((id) => {
      cy.visit(`/en/dashboard/view/${id}`);
      cy.contains('Apollo').should('be.visible');
      cy.contains('cannot show a negative value').should('not.exist');
    });
  });
});
