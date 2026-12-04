// Hand-written -- not part of the generated entity test set.
// The widget editor's filter (Issue #907) in the browser: the entity list's own filter panel, scoped to the widget's
// data source (dg_ticket). What is chosen there is stored as filter conditions and the chart counts only the matching
// records. A stored condition the panel cannot show is listed beside it and can be removed. A widget grouped by a
// foreign key whose labelField runs through a relation (milestone_id -> project.name, Issue #1450) draws its labels.
import { TEST_API_KEY, TEST_CREDENTIALS } from '../../support/test-credentials';

const asKey = { 'X-API-Key': TEST_API_KEY };

// Three tickets: "Login bug" (Apollo, urgent, due 2026-01-10), "Logout crash" (Zephyr, due 2026-02-15) and
// "Signup form" (Apollo, due 2026-01-31, no milestone). Milestones M1 -> Apollo and M2 -> Zephyr.
function seedTickets() {
  return cy.task<Array<{ organization_id: string }>>('db:populateDgProject', 1).then(([seed]) => {
    const org = seed.organization_id;
    const post = (path: string, body: Record<string, unknown>) =>
      cy.request({ method: 'POST', url: `/api/${path}`, headers: asKey, body }).then((res) => res.body.id as string);
    return post('dg_project', { name: 'Apollo', organization_id: org }).then((apollo) =>
      post('dg_project', { name: 'Zephyr', organization_id: org }).then((zephyr) =>
        post('dg_milestone', { title: 'M1', project_id: apollo, organization_id: org }).then((m1) =>
          post('dg_milestone', { title: 'M2', project_id: zephyr, organization_id: org }).then((m2) => {
            const ticket = { status: 'open', points: 3, amount: '10.00', organization_id: org };
            post('dg_ticket', { ...ticket, title: 'Login bug', is_urgent: true, due_on: '2026-01-10T00:00:00.000Z', project_id: apollo, milestone_id: m1 });
            post('dg_ticket', { ...ticket, title: 'Logout crash', is_urgent: false, due_on: '2026-02-15T00:00:00.000Z', project_id: zephyr, milestone_id: m2 });
            post('dg_ticket', { ...ticket, title: 'Signup form', is_urgent: false, due_on: '2026-01-31T00:00:00.000Z', project_id: apollo });
          }),
        ),
      ),
    );
  });
}

function createDashboard(widget: Record<string, unknown>) {
  return cy.request({
    method: 'POST',
    url: '/api/dashboard',
    headers: asKey,
    body: { name: 'Ticket board', widgets: [{ name: 'Tickets', entity_name: 'dg_ticket', chart_type: 'column', timezone: 'utc', order: 0, ...widget }] },
  }).then((res) => res.body.id as string);
}

/** Picks an option of one of the widget row's dropdowns, found by its label. */
function pick(label: string, option: RegExp) {
  cy.contains('label', label).parent().find('input[role="combobox"]').click();
  cy.document().its('body').find('[role="listbox"]').contains('[role="option"]', option).click();
}

describe('Dashboard widget filter (editor and chart)', () => {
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

  it('filters a new widget with the list filter panel and charts only the matching records', () => {
    cy.visit('/en/dashboard/new');
    cy.fillField('Name', 'Ticket board');
    cy.contains('button', 'Add widget').click();
    cy.get('[data-testid="widget-row-0"]').within(() => {
      cy.get('input').first().type('Calm January tickets');
      pick('Entity Name', /^Dg Ticket$/);
      pick('Group By Field', /^Project/);
    });
    cy.get('[data-testid="widget-filter-0"]').within(() => {
      // The list's panel offers filters only: no search box, no sort.
      cy.get('[data-testid="list-search"]').should('not.exist');
      cy.get('[data-testid="list-sort-toggle"]').should('not.exist');
      cy.get('[data-testid="list-filter-toggle"]').click();
      cy.get('[data-testid="list-filter-is_urgent-false"]').click();
      cy.get('[data-testid="list-filter-due_on-from"]').type('2026-01-01');
      cy.get('[data-testid="list-filter-due_on-to"]').type('2026-01-31');
      cy.get('[data-testid="list-filter-project"]').type('apol');
      cy.get('[data-testid="list-filter-toggle"]').should('contain.text', '(3)');
    });
    // Typing waits for a pause before it is applied.
    cy.wait(500);
    cy.clickButton('Save');
    cy.url().should('not.include', '/dashboard/new');
    cy.request({ url: '/api/dashboard', headers: asKey }).then((list) => {
      const rows = (list.body.rows ?? list.body.data ?? list.body) as Array<{ id: string; name: string }>;
      const id = rows.find((r) => r.name === 'Ticket board')!.id;
      cy.request({ url: `/api/dashboard/${id}`, headers: asKey }).then((res) => {
        expect(res.body.widgets[0].filter_conditions).to.deep.equal([
          { field: 'is_urgent', value: 'false' },
          { field: 'due_on', operator: 'onOrAfter', value: '2026-01-01' },
          { field: 'due_on', operator: 'before', value: '2026-02-01' },
          { field: 'project', value: 'apol' },
        ]);
      });
      // Only "Signup form" matches: one Apollo category, no Zephyr.
      cy.visit(`/en/dashboard/view/${id}`);
      cy.contains('Apollo').should('be.visible');
      cy.contains('Zephyr').should('not.exist');
      cy.contains('No data matches this chart.').should('not.exist');
    });
  });

  it('says that nothing matches when no record fits the filter', () => {
    createDashboard({ group_by_field: 'project_id', filter_conditions: [{ field: 'title', value: 'no such ticket' }] }).then((id) => {
      cy.visit(`/en/dashboard/view/${id}`);
      cy.contains('No data matches this chart.').should('be.visible');
    });
  });

  it('shows stored conditions in the panel, lists the others and removes one on request', () => {
    createDashboard({
      group_by_field: 'project_id',
      filter_conditions: [{ field: 'status', value: 'open' }, { field: 'points', operator: '>', value: '4' }],
    }).then((id) => {
      cy.visit(`/en/dashboard/edit/${id}`);
      cy.get('[data-testid="widget-filter-0"]').within(() => {
        cy.get('[data-testid="list-filter-toggle"]').should('contain.text', '(1)').click();
        cy.get('[data-testid="list-filter-status-open"]').should('have.class', 'MuiChip-filled');
        cy.get('[data-testid="widget-filter-other-0-0"]').should('contain.text', '> 4').find('.MuiChip-deleteIcon').click();
        cy.get('[data-testid="widget-filter-other-0-0"]').should('not.exist');
      });
      cy.clickButton('Save');
      cy.url().should('not.include', '/dashboard/edit');
      cy.request({ url: `/api/dashboard/${id}`, headers: asKey }).its('body.widgets.0.filter_conditions')
        .should('deep.equal', [{ field: 'status', value: 'open' }]);
    });
  });

  it('refuses to save a widget whose filter value does not fit, naming the problem', () => {
    createDashboard({ group_by_field: 'project_id' }).then((id) => {
      cy.visit(`/en/dashboard/edit/${id}`);
      cy.get('[data-testid="widget-filter-0"]').within(() => {
        cy.get('[data-testid="list-filter-toggle"]').click();
        cy.get('[data-testid="list-filter-points"]').type('many');
      });
      cy.contains('“many” is not a valid Filter value for').should('be.visible');
    });
  });

  // Issue #1450: the label of milestone_id is its project's name.
  it('draws the labels of a foreign key whose labelField runs through a relation', () => {
    createDashboard({ group_by_field: 'milestone_id' }).then((id) => {
      cy.visit(`/en/dashboard/view/${id}`);
      cy.contains('Apollo').should('be.visible');
      cy.contains('Zephyr').should('be.visible');
      cy.contains('The chart could not be loaded').should('not.exist');
    });
  });
});
