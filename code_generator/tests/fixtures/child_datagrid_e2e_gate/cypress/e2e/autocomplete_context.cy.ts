import { TEST_CREDENTIALS } from '../../support/test-credentials';

// x-autocomplete-context on ac_run (Issue #1493): ac_version_id names ac_plan_id, ac_param_id
// names ac_version_id. The hand-written filters (custom_autocomplete_filter/) offer the versions
// of the chosen plan and the parameter sets linked to the chosen version, and nothing while the
// context field is empty. The save rule (custom_validation/ac_run.ts) refuses a value the picker
// would not offer. Data: db:seedAcChain (cypress/support/project-tasks.ts).
//
// Not covered here: an x-splittable per-part picker (SplitActionSection), which has no fixture.
type Ids = Record<string, string>;

const OPTION = '[role="listbox"] [role="option"]';

function pickerInput(label: string) {
  return cy
    .get('form label')
    .filter((_, el) => (el.textContent ?? '').replace(/\*/g, '').trim() === label)
    .first()
    .invoke('attr', 'for')
    .then((id) => cy.get(`[id="${id}"]`));
}

function openPicker(label: string) {
  pickerInput(label).click({ force: true });
}

function typeInPicker(label: string, text: string) {
  pickerInput(label).type(`{selectall}${text}`, { force: true });
}

function closePicker(label: string) {
  pickerInput(label).type('{esc}', { force: true });
}

// The options the open picker shows, in order; retried until they match.
function expectOptions(expected: string[]) {
  cy.get(OPTION).should(($options) => {
    expect($options.toArray().map((el) => (el.textContent ?? '').trim())).to.deep.eq(expected);
  });
}

function expectNoOptions() {
  cy.get('.MuiAutocomplete-noOptions').should('be.visible');
  cy.get(OPTION).should('not.exist');
}

function choose(label: string, option: string) {
  openPicker(label);
  typeInPicker(label, option);
  cy.contains(OPTION, new RegExp(`^${option}$`)).click();
}

describe('x-autocomplete-context: the picker offers only what the context allows', () => {
  let ids: Ids;

  beforeEach(() => {
    cy.task('db:reset');
    cy.task('db:seed');
    cy.task('db:grantAllPermissions');
    cy.task<Ids>('db:seedAcChain').then((v) => (ids = v));
    Cypress.session.clearAllSavedSessions();
    cy.clearCookies();
    cy.visit('/en/');
    cy.login(TEST_CREDENTIALS.email, TEST_CREDENTIALS.password);
    cy.visit('/en/ac_run/new');
    cy.get('form').should('be.visible');
  });

  it('offers nothing before a plan is chosen, then every version of the chosen plan and no other', () => {
    openPicker('Ac Version');
    expectNoOptions();
    closePicker('Ac Version');

    choose('Ac Plan', 'Plan One');
    openPicker('Ac Version');
    // Two records share the label "Twin Version": both are offered.
    expectOptions(['Alpha Version', 'Shared One', 'Twin Version', 'Twin Version']);
  });

  it('replaces the list when the plan changes and empties it when the plan is cleared', () => {
    choose('Ac Plan', 'Plan One');
    openPicker('Ac Version');
    expectOptions(['Alpha Version', 'Shared One', 'Twin Version', 'Twin Version']);
    closePicker('Ac Version');

    choose('Ac Plan', 'Plan Two');
    openPicker('Ac Version');
    expectOptions(['Beta Version', 'Shared Two']);
    closePicker('Ac Version');

    cy.clearAutocomplete('Ac Plan');
    openPicker('Ac Version');
    expectNoOptions();
  });

  it('narrows the parameter sets by the chosen version (the second link of the chain)', () => {
    choose('Ac Plan', 'Plan One');
    openPicker('Ac Param');
    expectNoOptions();
    closePicker('Ac Param');

    choose('Ac Version', 'Shared One');
    openPicker('Ac Param');
    expectOptions(['Param One']);
    closePicker('Ac Param');

    choose('Ac Plan', 'Plan Two');
    choose('Ac Version', 'Shared Two');
    openPicker('Ac Param');
    expectOptions(['Param Two']);
  });

  it('narrows the kept versions by text and never brings back an excluded one', () => {
    choose('Ac Plan', 'Plan One');
    openPicker('Ac Version');
    // "Shared Two" matches the text but belongs to Plan Two.
    typeInPicker('Ac Version', 'Shared');
    expectOptions(['Shared One']);
    typeInPicker('Ac Version', 'Beta');
    expectNoOptions();
    // Still nothing once any search has had time to answer.
    cy.wait(1000);
    expectNoOptions();
  });

  it('shows the first 50 versions and reaches the others by text', () => {
    choose('Ac Plan', 'Plan Many');
    openPicker('Ac Version');
    expectOptions(Array.from({ length: 50 }, (_, i) => `Many Version ${String(i + 1).padStart(2, '0')}`));
    typeInPicker('Ac Version', 'Zeta');
    expectOptions(['Zeta Version']);
    typeInPicker('Ac Version', '55');
    expectOptions(['Many Version 55']);
  });

  it('offers the chosen version once, with and without text', () => {
    choose('Ac Plan', 'Plan One');
    choose('Ac Version', 'Shared One');
    // The picker keeps the typed text as its query: the search result and the chosen value
    // (sent as includeIds and merged in) are the same record, listed once.
    openPicker('Ac Version');
    expectOptions(['Shared One']);
    typeInPicker('Ac Version', 'Shared');
    expectOptions(['Shared One']);
    // Empty query: the narrowed initial list, with the chosen value merged in once.
    pickerInput('Ac Version').type('{selectall}{backspace}', { force: true });
    expectOptions(['Alpha Version', 'Shared One', 'Twin Version', 'Twin Version']);
  });

  it('sends one search with the chosen plan after typing stops (debounce)', () => {
    const searches: string[] = [];
    let recording = false;
    cy.intercept({ method: 'POST', pathname: '/en/ac_run/new' }, (req) => {
      const body = typeof req.body === 'string' ? req.body : JSON.stringify(req.body);
      if (recording && req.headers['next-action'] && body.includes('"callerEntity":"ac_run"')) {
        searches.push(body);
      }
    });
    choose('Ac Plan', 'Plan One');
    openPicker('Ac Version');
    expectOptions(['Alpha Version', 'Shared One', 'Twin Version', 'Twin Version']);
    cy.then(() => {
      recording = true;
    });
    typeInPicker('Ac Version', 'Shared');
    expectOptions(['Shared One']);
    cy.wait(1000);
    cy.then(() => {
      expect(searches, 'search requests after typing "Shared"').to.have.length(1);
      expect(searches[0]).to.include('"Shared"');
      expect(searches[0]).to.include('"ac_plan_id"');
      expect(searches[0]).to.include(ids['Plan One']);
    });
  });

  it('refuses on save a version left over from the previous plan, and writes nothing', () => {
    cy.fillField('Name', 'Stale Version Run');
    choose('Ac Plan', 'Plan One');
    choose('Ac Version', 'Shared One');
    // The version picker keeps its value when the plan changes; the save rule refuses it.
    choose('Ac Plan', 'Plan Two');
    cy.clickButton('Save');
    cy.url().should('include', '/ac_run/new');
    cy.contains(/ac[ _]version(_id)? has an invalid or disallowed value\./i).should('be.visible');
    cy.task<unknown[]>('db:getAcRuns').should('have.length', 0);
  });

  it('saves a record whose values the pickers offered', () => {
    cy.fillField('Name', 'Consistent Run');
    choose('Ac Plan', 'Plan One');
    choose('Ac Version', 'Shared One');
    choose('Ac Param', 'Param One');
    cy.clickButton('Save');
    cy.url().should('not.include', '/ac_run/new');
    cy.task<{ ac_plan_id: string; ac_version_id: string; ac_param_id: string }[]>('db:getAcRuns').then((rows) => {
      expect(rows).to.have.length(1);
      expect(rows[0].ac_plan_id).to.eq(ids['Plan One']);
      expect(rows[0].ac_version_id).to.eq(ids['Shared One']);
      expect(rows[0].ac_param_id).to.eq(ids['Param One']);
    });
  });
});
