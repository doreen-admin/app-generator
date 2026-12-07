import { TEST_CREDENTIALS } from '../../support/test-credentials';

// Issue #1487: a required date / datetime / time field left empty must show the browser's
// own "Please fill out this field" bubble on that field, and the submit stays blocked.
// DateTimeWrapper blocks the submit through a transparent stand-in input; the bubble is
// anchored to the first invalid control, so that input has to be the one the browser
// reports and has to cover the visible field (a zero-height box shows no bubble).
// parent1.due_date is a required date-time column on a form with create and edit pages.
const PROXY = '[data-testid="datetime-required-proxy"]';

function dueDateField() {
  return cy.contains('label', 'Due Date').parent();
}

function dueDateForm() {
  return cy.contains('label', 'Due Date').closest('form');
}

// Wait until React has attached its handlers to the date field: it marks a node it hydrated
// with a `__reactProps$` key, and a click on the picker's Clear button before that is lost
// (the field kept its date and the proxy stayed 'set').
function waitForDueDateHydrated() {
  dueDateField().parent().find(PROXY).should(($input) => {
    expect(Object.keys($input[0]).some((key) => key.startsWith('__reactProps$')), 'hydrated').to.eq(true);
  });
  dueDateField().find('button[title="Clear"]').should(($button) => {
    expect(Object.keys($button[0]).some((key) => key.startsWith('__reactProps$')), 'hydrated').to.eq(true);
  });
}

function expectBlockedOnDueDate() {
  dueDateForm().then(($form) => {
    const form = $form[0] as HTMLFormElement;
    expect(form.checkValidity(), 'form valid').to.eq(false);
    // The browser reports the first invalid control: the stand-in of the due date.
    const firstInvalid = form.querySelector(':invalid:not(form):not(fieldset)') as HTMLInputElement | null;
    expect(firstInvalid?.getAttribute('data-testid')).to.eq('datetime-required-proxy');
  });
  dueDateField().parent().find(PROXY).should(($input) => {
    const input = $input[0] as HTMLInputElement;
    expect(input.validationMessage, 'validationMessage').not.to.eq('');
    // Anchored to the visible field: the stand-in has a real box.
    const box = input.getBoundingClientRect();
    expect(box.height, 'stand-in height').to.be.greaterThan(20);
    expect(box.width, 'stand-in width').to.be.greaterThan(20);
  });
  // The picker turns red together with the bubble.
  cy.contains('label', 'Due Date').should('have.class', 'Mui-error');
}

describe('required date field left empty (Issue #1487)', () => {
  beforeEach(() => {
    cy.task('db:reset');
    cy.task('db:seed');
    cy.task('db:grantAllPermissions');
    Cypress.session.clearAllSavedSessions();
    cy.clearCookies();
    cy.visit('/en/');
    cy.login(TEST_CREDENTIALS.email, TEST_CREDENTIALS.password);
  });

  it('create: Save shows the validation message on the date field and sends nothing', () => {
    let posts = 0;
    cy.intercept('POST', '**/parent1/new*', () => { posts += 1; });
    cy.visit('/en/parent1/new');
    cy.get('button[aria-label="Save"]').should('be.visible');
    cy.fillField('Name', 'Required Date Probe');
    cy.fillField('Price', '10');
    cy.clickButton('Save');
    cy.url().should('include', '/parent1/new');
    expectBlockedOnDueDate();
    cy.wrap(null).then(() => expect(posts, 'save requests').to.eq(0));
  });

  it('edit: clearing the date and saving is refused the same way', () => {
    cy.task<any[]>('db:populateParent1', 1).then(([parent]) => {
      cy.visit(`/en/parent1/edit/${parent.id}`);
      cy.get('button[aria-label="Save"]').should('be.visible');
      waitForDueDateHydrated();
      cy.clearDateTime('Due Date');
      dueDateField().parent().find(PROXY).should('have.value', '');
      cy.clickButton('Save');
      cy.url().should('include', `/parent1/edit/${parent.id}`);
      expectBlockedOnDueDate();
    });
  });

  it('a filled-in required date does not block the submit', () => {
    cy.task<any[]>('db:populateParent1', 1).then(([parent]) => {
      cy.visit(`/en/parent1/edit/${parent.id}`);
      cy.get('button[aria-label="Save"]').should('be.visible');
      dueDateField().parent().find(PROXY).should('have.value', 'set');
      dueDateForm().then(($form) => {
        const proxy = ($form[0] as HTMLFormElement).querySelector(PROXY) as HTMLInputElement;
        expect(proxy.checkValidity()).to.eq(true);
      });
    });
  });
});
