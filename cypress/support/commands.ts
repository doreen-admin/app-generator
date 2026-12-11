/// <reference types="cypress" />

/**
 * Custom Cypress commands
 */

function getFieldContainer(label: string) {
  return getFormLabel(label).then(($label) => {
    const inputId = $label.attr('for');
    if (inputId) {
      const input = $label[0].ownerDocument.getElementById(inputId);
      if (input) {
        return cy.wrap(input).closest('.MuiFormControl-root, .MuiAutocomplete-root');
      }
    }
    return cy.wrap($label).closest('.MuiFormControl-root, .MuiAutocomplete-root');
  });
}

function getAutocompleteInput(label: string) {
  // Filter to labels whose target input is inside a `.MuiAutocomplete-root`.
  // The base form may render two TextFields with the same label — e.g. an
  // outer `<NumberField>` and an Autocomplete inside a flatten Accordion.
  // Without this filter, getFormLabel picks the first match (often the
  // non-autocomplete one) and selectAutocomplete fails to find a dropdown.
  //
  // Selector is `'label'` filtered by `closest('form')` (not `'form label'`).
  // When this helper runs inside `cy.within(.MuiAccordionDetails-root)`,
  // the within-subject restricts cy.get's search root — but the accordion
  // body has no `<form>` descendant of its own (the form wraps the accordion).
  // So `'form label'` returns nothing inside the within-scope. `closest('form')`
  // walks up the actual DOM tree, independent of within-subject, so it still
  // finds the outer FormUpsert form correctly in both contexts.
  const normalizedTarget = normalizeLabelText(label);
  return cy.get('label').filter((_, el) => {
    if (!el.closest('form')) return false;
    if (normalizeLabelText(el.textContent ?? '') !== normalizedTarget) return false;
    const forAttr = el.getAttribute('for');
    if (!forAttr) return false;
    const input = el.ownerDocument.getElementById(forAttr);
    return !!input?.closest('.MuiAutocomplete-root');
  }).first().then(($label) => {
    const inputId = $label.attr('for');
    if (inputId) {
      const input = $label[0].ownerDocument.getElementById(inputId);
      if (input) {
        return cy.wrap(input);
      }
    }
    return cy
      .wrap($label)
      .closest('.MuiFormControl-root, .MuiAutocomplete-root')
      .find('input[role="combobox"], input')
      .first();
  });
}

function normalizeLabelText(text: string) {
  // Lowercase so the test's `to_title_case` form (e.g. "Date Of Birth") matches
  // a hand-edited i18n string like "Date of Birth". The generator emits
  // labels via `to_title_case(prop_name)`, but i18n strings are user-editable
  // and frequently lowercase short connectors ("of", "in", "and", …).
  return text.replace(/\*/g, '').replace(/\s+/g, ' ').trim().toLowerCase();
}

function getLabelByText(selector: string, label: string) {
  const normalizedTarget = normalizeLabelText(label);
  return cy.get(selector).filter((_, el) => {
    return normalizeLabelText(el.textContent ?? '') === normalizedTarget;
  }).first();
}

function getFormLabel(label: string) {
  // Use cy.get(...).filter(...).first() so the chain re-queries the DOM on
  // every retry. The previous implementation used .then(() => cy.wrap(matches))
  // which captured a static jQuery reference — when MUI X / hydration
  // detached the wrapped <label>, downstream .parent() / .find() would fail
  // with "page updated as a result of this command, ... no longer attached
  // to the DOM" instead of retrying.
  //
  // Selector is `'label'` filtered by `closest('form')` (not `'form label'`).
  // Reason: when this helper runs inside `cy.within(.MuiAccordionDetails-root)`
  // the within-subject restricts cy.get's search root, and the accordion body
  // has no `<form>` descendant of its own — so `'form label'` returns nothing.
  // `closest('form')` walks up the actual DOM tree (ignoring the within-subject)
  // and still finds the outer FormUpsert form ancestor in both contexts.
  const normalizedTarget = normalizeLabelText(label);
  return cy.get('label').filter((_, el) =>
    !!el.closest('form') &&
    normalizeLabelText(el.textContent ?? '') === normalizedTarget
  ).first();
}

function getAnyLabel(label: string) {
  return getLabelByText('label', label);
}

// Login command
Cypress.Commands.add('login', (email, password) => {
    cy.session([email, password], () => {
        cy.visit('/login');
        cy.get('input[name="email"]').type(email);
        cy.get('input[name="password"]').type(password);
        cy.get('button[type="submit"]').click();
        cy.url().should('not.include', '/login');
        cy.get('[data-testid="auth-indicator"]').should('be.visible');
    },
    { cacheAcrossSpecs: true }
    );
});

/**
 * Fill a labeled form field
 * Handles both associated labels (using 'for' attribute) and wrapped labels
 */
Cypress.Commands.add('fillField', (label: string, value: string) => {
  // Scope to <form> to avoid matching labels on the previous page during client-side
  // navigation (FormView renders real <input> elements with identical labels).
  // Use DOM traversal — not forAttr ID lookup — because MUI auto-generates input IDs
  // that can differ between SSR and hydration, making a cached ID stale.
  // Type with `{selectall}` so the new value REPLACES whatever the field already
  // holds. Without this, `cy.fillField('Comment', 'Test Comment')` on an edit
  // form whose Comment is pre-populated with 'Test Comment' produces
  // 'Test CommentTest Comment' — caught by 9.x.2 post-save verification.
  getFormLabel(label).parent().find('input, textarea').first().type('{selectall}' + value);
});

/**
 * Click a button or link by aria-label
 */
Cypress.Commands.add('clickButton', (text: string) => {
  cy.get(`button[aria-label="${text}"]`).first().click();
});

/**
 * Check a labeled form field value
 * Handles both associated labels (using 'for' attribute) and wrapped labels
 */
Cypress.Commands.add('checkField', (label: string, expectedValue: string) => {
  // Whitespace is collapsed on both sides: a label with an empty segment (an owner
  // column an x-exclusive-parents row leaves empty) is shown with a doubled space.
  const collapse = (text: string) => text.replace(/\s+/g, ' ').trim();
  getAnyLabel(label).parent().find('input, textarea').first().should(($input) => {
    expect(collapse(String($input.val() ?? ''))).to.equal(collapse(expectedValue));
  });
});

/**
 * Read a labeled form field's current value (for round-trip assertions that
 * compare a value across two points in a test instead of asserting a
 * hardcoded literal — needed for any field whose seeded value is generated
 * non-deterministically, e.g. a callIndex-suffixed test-data FK label).
 */
Cypress.Commands.add('getFieldValue', (label: string) => {
  return getAnyLabel(label).parent().find('input, textarea').first().invoke('val');
});

/**
 * Clear and re-fill a labeled form field (for editing existing values)
 */
Cypress.Commands.add('clearAndFillField', (label: string, value: string) => {
  getFormLabel(label).parent().find('input, textarea').first().type('{selectall}' + value);
});

/**
 * Clear a labeled form field value entirely
 */
Cypress.Commands.add('clearField', (label: string) => {
  getFormLabel(label).parent().find('input, textarea').first().type('{selectall}{backspace}');
});

/**
 * Select an option from MUI Autocomplete by label.
 *
 * @param searchText  Text typed into the autocomplete input to trigger search.
 * @param optionText  The dropdown option to click (exact match). When omitted,
 *                    defaults to `searchText` (backward-compatible).
 *
 * Separating searchText from optionText enables the RC6 fix (cmd_323): for
 * entities whose labelField includes non-string segments (e.g. inventory with
 * expiration_date), the generator types only string-type tokens so the server
 * finds results, but clicks the full composed label that appears in the
 * dropdown.
 *
 * Uses an EXACT-MATCH regex on the option text so that picking
 * "Test Patient No" doesn't accidentally hit "Test Patient No 2"
 * (which substring-contains the former). Default `cy.contains` is
 * substring-based, and the dropdown order isn't predictable.
 */
Cypress.Commands.add('selectAutocomplete', (label: string, searchText: string, optionText?: string) => {
  const clickText = optionText ?? searchText;
  getAutocompleteInput(label).then(($input) => {
    cy.wrap($input).click({ force: true });
  });
  getAutocompleteInput(label).then(($input) => {
    cy.wrap($input).type('{selectall}' + searchText, { force: true });
  });
  // The option text is compared with whitespace collapsed (below), so collapse the expected
  // label too: a label ending in empty segments (e.g. a blank lot number) keeps trailing spaces.
  const escaped = clickText.replace(/\s+/g, ' ').trim().replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const exactRe = new RegExp(`^${escaped}$`);
  // A label with an empty segment (an owner column an x-exclusive-parents row leaves
  // empty) renders with a doubled space; compare with whitespace collapsed.
  const normalizedOptionText = (el: HTMLElement) => (el.textContent ?? '').replace(/\s+/g, ' ').trim();
  // The MUI Autocomplete popper portals to document.body — it is NOT a
  // descendant of the input's accordion. When this command runs inside
  // `cy.within(.MuiAccordionDetails-root)` (e.g. via cy.withinAccordion),
  // cy.get('body') fails because cy.get respects the within-subject.
  // Use cy.document() + cy.wrap(doc.body).find(...).should(...) to:
  //   1. Bypass the within-scope (cy.document() always targets the real document)
  //   2. Enable Cypress retry — .should() causes Cypress to re-run .find() until
  //      options appear or the default timeout is reached, eliminating the race
  //      condition where Cypress.$(doc.body).find() ran synchronously once and
  //      returned an empty set before MUI rendered the dropdown.
  cy.document().then((doc) => {
    const optionSelector = '[role="listbox"] [role="option"], .MuiAutocomplete-popper li';
    cy.wrap(doc.body)
      .find(optionSelector)
      .should(($opts) => {
        const $matched = $opts.filter((_, el) => exactRe.test(normalizedOptionText(el)));
        expect($matched.length).to.be.greaterThan(0);
      })
      .then(($opts) => {
        const $matched = $opts.filter((_, el) => exactRe.test(normalizedOptionText(el))).first();
        cy.wrap($matched).click();
      });
  });
});

// ---------------------------------------------------------------------------
// Relation pickers: choose from what the picker shows (Issue #1494)
// ---------------------------------------------------------------------------

/**
 * Labels chosen by cy.pickRelation in the current test, keyed by the field's
 * normalized label. cy.checkRelationField reads it, so a view-page check
 * expects the option that was actually chosen. Cleared before every test
 * (beforeEach below), so a test that checks a field it never picked expects
 * the value its populate helper wrote.
 */
const pickedRelationLabels = new Map<string, string>();

beforeEach(() => {
  pickedRelationLabels.clear();
});

const RELATION_OPTION_SELECTOR = '[role="listbox"] [role="option"], .MuiAutocomplete-popper li';
const collapseOptionText = (text: string) => text.replace(/\s+/g, ' ').trim();

function shownRelationOptions(doc: Document): string[] {
  return Cypress.$(doc.body)
    .find(RELATION_OPTION_SELECTOR)
    .toArray()
    .map((el) => collapseOptionText(el.textContent ?? ''))
    .filter((text) => text !== '');
}

function relationPickerLoading(label: string, doc: Document): boolean {
  // EntityAutocomplete draws a CircularProgress in the input while a search runs.
  const normalizedTarget = normalizeLabelText(label);
  return Cypress.$(doc.body)
    .find('label')
    .toArray()
    .filter((el) => !!el.closest('form') && normalizeLabelText(el.textContent ?? '') === normalizedTarget)
    .some((el) => {
      const root = el.closest('.MuiAutocomplete-root');
      return !!root && root.querySelector('.MuiCircularProgress-root') !== null;
    });
}

/**
 * Wait until the open picker shows `wanted` (resolves true) or its list has
 * settled without it (resolves false): at least `settleMs` since typing, no
 * search running, and the same options on two polls in a row. Never waits
 * longer than the command timeout, so a picker that offers the option behaves
 * as cy.selectAutocomplete did.
 */
function waitForRelationOption(
  label: string,
  wanted: string | null,
  settleMs: number,
): Cypress.Chainable<boolean> {
  // The clock starts at the first poll, which runs after the commands queued before it.
  let started: number | null = null;
  const timeout = Cypress.config('defaultCommandTimeout');
  let previous: string | null = null;
  const poll = (): Cypress.Chainable<boolean> =>
    cy.document({ log: false }).then((doc) => {
      if (started === null) started = Date.now();
      const shown = shownRelationOptions(doc);
      if (wanted !== null && shown.includes(wanted)) return cy.wrap(true, { log: false });
      const elapsed = Date.now() - started;
      const snapshot = JSON.stringify(shown);
      const settled = elapsed >= settleMs && !relationPickerLoading(label, doc) && snapshot === previous;
      if (settled || elapsed >= timeout) return cy.wrap(false, { log: false });
      previous = snapshot;
      return cy.wait(250, { log: false }).then(poll);
    });
  return poll();
}

function clickRelationOption(text: string) {
  cy.document({ log: false }).then((doc) => {
    cy.wrap(doc.body)
      .find(RELATION_OPTION_SELECTOR)
      .filter((_, el) => collapseOptionText(el.textContent ?? '') === text)
      .first()
      .click();
  });
}

/**
 * Choose a foreign-key value from the options the picker shows.
 *
 * Types `searchText` and chooses `optionText` (default `searchText`) when the
 * picker offers it, exactly like cy.selectAutocomplete: this is the record the
 * generated test prepared for this field. When the picker does not offer it,
 * because the target's autocomplete_filter.ts narrowed it away (for example by
 * an x-autocomplete-context field), the command clears the text and chooses the
 * first option the picker shows for an empty query. It fails with a message
 * naming the field when the picker offers nothing.
 *
 * The chosen label is remembered for the rest of the test; cy.checkRelationField
 * expects it.
 */
Cypress.Commands.add('pickRelation', (label: string, searchText: string, optionText?: string) => {
  const preferred = collapseOptionText(optionText ?? searchText);
  getAutocompleteInput(label).then(($input) => {
    cy.wrap($input).click({ force: true });
  });
  getAutocompleteInput(label).then(($input) => {
    cy.wrap($input).type('{selectall}' + searchText, { force: true });
  });
  // EntityAutocomplete searches 250 ms after the last keystroke; give the search time to start.
  waitForRelationOption(label, preferred, 1500).then((found) => {
    if (found) {
      clickRelationOption(preferred);
      pickedRelationLabels.set(normalizeLabelText(label), preferred);
      return;
    }
    Cypress.log({
      name: 'pickRelation',
      message: `"${preferred}" is not offered for ${label}; choosing from the options shown`,
    });
    getAutocompleteInput(label).then(($input) => {
      cy.wrap($input).type('{selectall}{backspace}', { force: true });
    });
    waitForRelationOption(label, null, 750).then(() => {
      cy.document({ log: false }).then((doc) => {
        const shown = shownRelationOptions(doc);
        if (shown.length === 0) {
          throw new Error(
            `pickRelation: no option offered for "${label}" (wanted "${preferred}"). ` +
              "Check the target's autocomplete_filter.ts, the x-autocomplete-context fields filled before it, " +
              "and the rows the populate helper (helper_custom.ts) creates.",
          );
        }
        clickRelationOption(shown[0]);
        pickedRelationLabels.set(normalizeLabelText(label), shown[0]);
      });
    });
  });
});

/**
 * Like cy.checkField, for a foreign-key field: expects the label cy.pickRelation
 * chose for this field in the current test, or `expectedValue` when the test did
 * not pick it.
 */
Cypress.Commands.add('checkRelationField', (label: string, expectedValue: string) => {
  const expected = pickedRelationLabels.get(normalizeLabelText(label)) ?? expectedValue;
  cy.checkField(label, expected);
});

/**
 * The label cy.pickRelation chose for `label` in the current test, or `fallback`
 * when the test did not pick it.
 */
Cypress.Commands.add('pickedRelationLabel', (label: string, fallback: string) => {
  return cy.wrap(pickedRelationLabels.get(normalizeLabelText(label)) ?? fallback, { log: false });
});

/**
 * Clear MUI Autocomplete selection
 */
Cypress.Commands.add('clearAutocomplete', (label: string) => {
  getFieldContainer(label).then(($container) => {
    cy.wrap($container).find('input[role="combobox"], input').first().click({ force: true });
  });
  getFieldContainer(label).then(($container) => {
    cy.wrap($container).find('button[aria-label="Clear"]').click({ force: true });
  });
  getAutocompleteInput(label).then(($input) => {
    cy.wrap($input).type('{esc}', { force: true });
  });
});

/**
 * Set checkbox state by label
 */
Cypress.Commands.add('setCheckbox', (label: string, checked: boolean) => {
  getFormLabel(label).parent().find('input[type="checkbox"]')
    .should('be.enabled')
    .then(($cb) => {
      if (checked && !$cb.is(':checked')) {
        cy.wrap($cb).check();
      } else if (!checked && $cb.is(':checked')) {
        cy.wrap($cb).uncheck();
      }
    });
});

/**
 * Type into each per-section contentEditable span of a MUI X date/time field,
 * in DOM order (month/day/year/hours/minutes/meridiem, as applicable).
 *
 * MUI X v9's accessible field DOM structure puts `contentEditable` and the
 * `onInput` handler on each individual section span
 * (`[role="spinbutton"]`, one per MM/DD/YYYY/HH/MM/AM-PM segment) — NOT on
 * the outer `[role="group"]` wrapper. Only the first section has
 * `tabIndex=0`; the rest are `tabIndex=-1` (focusable via click, not via
 * Tab). Typing on the group itself sends keyboard events to the wrong DOM
 * node: the browser's contentEditable input handling — and therefore MUI's
 * `onInput`-driven `applyCharacterEditing` — only fires for the section that
 * is actually focused, so the group never receives it and the Dayjs value
 * stays null. Clicking + typing each section individually targets the
 * correct focused node every time.
 *
 * Re-queries by index on every step (rather than caching a jQuery
 * reference): MUI X re-renders each section span as its value changes, so a
 * stale reference from an earlier step can point at a detached node.
 *
 * Uses Cypress's default per-keystroke delay (do NOT pass `{ delay: 0 }`).
 * Each keystroke's `input` event handler synchronously overwrites the
 * section's `innerHTML` and re-syncs the DOM selection to match React's
 * state (see MUI X's `revertDOMSectionChange`/`syncSelectionToDOM`), so the
 * *next* keystroke's native "replace selected text" behavior depends on
 * that sync having actually settled first. `delay: 0` fires keystrokes
 * faster than that cycle completes, which was observed to corrupt input
 * (e.g. typing day "15" landed as "05", year "2025" as "0005", and the
 * very first field of a page ended up completely untouched).
 */
function typeDateSections(label: string, values: string[]) {
  values.forEach((value, i) => {
    getFormLabel(label).parent().find('[role="group"] [role="spinbutton"]').eq(i).click();
    getFormLabel(label).parent().find('[role="group"] [role="spinbutton"]').eq(i).type(value);
  });
}

/**
 * Assert every section of a MUI X date/time field actually holds a value
 * before the caller proceeds (e.g. to `cy.clickButton('Save')`). Each
 * section reports its parsed value via `aria-valuenow`, which MUI leaves
 * unset while the section is still empty/placeholder — so this catches a
 * silently-failed fill immediately, instead of surfacing later as a stuck
 * `/new` URL (required field) or a null value saved to the DB (optional
 * field), both harder to diagnose from a downstream assertion failure.
 * `.should()` retries the callback, tolerating the section span re-render
 * after the last keystroke.
 */
function assertDateSectionsFilled(label: string) {
  getFormLabel(label).parent().find('[role="group"] [role="spinbutton"]').should(($sections) => {
    $sections.each((_, el) => {
      expect(el.getAttribute('aria-valuenow'), `date/time section value for "${label}"`).to.not.equal(null);
    });
  });
}

/**
 * Fill MUI DateTimePicker by label using direct keyboard input.
 * Accepts dateString in "MM/DD/YYYY HH:MM AM|PM" format.
 */
Cypress.Commands.add('fillDateTime', (label: string, dateString: string) => {
  const parts = dateString.match(/^(\d{2})\/(\d{2})\/(\d{4})\s+(\d{2}):(\d{2})\s+(AM|PM)$/i);
  if (!parts) throw new Error(`fillDateTime: Expected "MM/DD/YYYY HH:MM AM/PM", got "${dateString}"`);
  const [, month, day, year, hour, minute, ampm] = parts;
  const ampmChar = ampm.toUpperCase() === 'AM' ? 'a' : 'p';

  typeDateSections(label, [month, day, year, hour, minute, ampmChar]);
  assertDateSectionsFilled(label);
});

Cypress.Commands.add('fillDate', (label: string, dateString: string) => {
  const parts = dateString.match(/^(\d{2})\/(\d{2})\/(\d{4})$/i);
  if (!parts) throw new Error(`fillDate: Expected "MM/DD/YYYY", got "${dateString}"`);
  const [, month, day, year] = parts;

  typeDateSections(label, [month, day, year]);
  assertDateSectionsFilled(label);
});

Cypress.Commands.add('fillTime', (label: string, dateString: string) => {
  const parts = dateString.match(/^(\d{2}):(\d{2})\s+(AM|PM)$/i);
  if (!parts) throw new Error(`fillTime: Expected "HH:MM AM/PM", got "${dateString}"`);
  const [, hour, minute, ampm] = parts;
  const ampmChar = ampm.toUpperCase() === 'AM' ? 'a' : 'p';

  typeDateSections(label, [hour, minute, ampmChar]);
  assertDateSectionsFilled(label);
});

/**
 * Clear MUI DateTimePicker by clicking its clear button.
 * Requires DateTimeWrapper to have clearable={true} on the field slot.
 */
Cypress.Commands.add('clearDateTime', (label: string) => {
  getFormLabel(label).parent().find('button[title="Clear"]').click();
});

/**
 * Select DataGrid rows by checkbox (0-based indices)
 * @param indices - 0-based row indices to check
 * @param childTitle - Optional (cmd_632): scope to the embedded child DataGrid
 *   whose <h2> heading matches this title. A parent form can render more than
 *   one embedded DataGrid at once, so an unscoped `data-rowindex` selector
 *   matches every grid on the page and `.check()` throws on >1 match.
 *   Omit for the top-level list page, which only ever has one grid.
 */
Cypress.Commands.add('selectDataGridRows', (indices: number[], childTitle?: string) => {
  indices.forEach((i) => {
    const selector = `div[role="row"][data-rowindex="${i}"]`;
    const row = childTitle ? cy.contains('h2', childTitle).parent().find(selector) : cy.get(selector);
    row.find('input[type="checkbox"]').check();
  });
});

/**
 * Expand a MUI Accordion section by its header label.
 *
 * The generated forms render flatten-rel sections as `<Accordion>` blocks; e2e
 * tests need to open them before filling fields. Idempotent — clicking an
 * already-open accordion would close it, so we only click when collapsed.
 */
Cypress.Commands.add('openAccordion', (label: string) => {
  // Re-query inside the conditional click instead of `cy.wrap($el).click()`.
  // Capturing $el and clicking the wrap fails with "page updated while this
  // command was executing" when MUI / Next hydration re-renders the summary
  // mid-test (especially on the view page right after navigation).
  cy.contains('.MuiAccordionSummary-root', label).then(($el) => {
    if ($el.attr('aria-expanded') !== 'true') {
      cy.contains('.MuiAccordionSummary-root', label).click();
    }
  });
});

/**
 * Open an Accordion by header label and run the callback scoped to its body.
 *
 * Cypress' `cy.within` restricts subsequent `cy.get` calls to descendants of
 * the subject. The flatten section may render fields whose labels collide
 * with fields on the outer parent form (e.g. `checkup.total_testosterone` is
 * a NumberField on the parent and `checkup_judgment.total_testosterone` is
 * an enum Autocomplete inside the Checkup Judgment accordion). Without
 * scoping, `cy.checkField('Total Testosterone', …)` would match the first
 * label on the page — almost always the wrong one.
 */
Cypress.Commands.add('withinAccordion', (label: string, fn: () => void) => {
  // Same detached-element guard as openAccordion.
  cy.contains('.MuiAccordionSummary-root', label).then(($el) => {
    if ($el.attr('aria-expanded') !== 'true') {
      cy.contains('.MuiAccordionSummary-root', label).click();
    }
  });
  cy.contains('.MuiAccordionSummary-root', label)
    .parents('.MuiAccordion-root')
    .find('.MuiAccordionDetails-root')
    .within(fn);
});

// TypeScript definitions
declare global {
  namespace Cypress {
    interface Chainable {
      login(email: string, password: string): Chainable<void>;
      fillField(label: string, value: string): Chainable<void>;
      clickButton(text: string): Chainable<void>;
      checkField(label: string, expectedValue: string): Chainable<void>;
      getFieldValue(label: string): Chainable<string>;
      clearAndFillField(label: string, value: string): Chainable<void>;
      clearField(label: string): Chainable<void>;
      selectAutocomplete(label: string, searchText: string, optionText?: string): Chainable<void>;
      pickRelation(label: string, searchText: string, optionText?: string): Chainable<void>;
      checkRelationField(label: string, expectedValue: string): Chainable<void>;
      pickedRelationLabel(label: string, fallback: string): Chainable<string>;
      clearAutocomplete(label: string): Chainable<void>;
      setCheckbox(label: string, checked: boolean): Chainable<void>;
      fillDateTime(label: string, dateString: string): Chainable<void>;
      fillDate(label: string, dateString: string): Chainable<void>;
      fillTime(label: string, dateString: string): Chainable<void>;
      clearDateTime(label: string): Chainable<void>;
      selectDataGridRows(indices: number[], childTitle?: string): Chainable<void>;
      openAccordion(label: string): Chainable<void>;
      withinAccordion(label: string, fn: () => void): Chainable<void>;
    }
  }
}

export {};
// -- This is a dual command --
// Cypress.Commands.add('dismiss', { prevSubject: 'optional'}, (subject, options) => { ... })
//
//
// -- This will overwrite an existing command --
// Cypress.Commands.overwrite('visit', (originalFn, url, options) => { ... })
//
// declare global {
//   namespace Cypress {
//     interface Chainable {
//       login(email: string, password: string): Chainable<void>
//       drag(subject: string, options?: Partial<TypeOptions>): Chainable<Element>
//       dismiss(subject: string, options?: Partial<TypeOptions>): Chainable<Element>
//       visit(originalFn: CommandOriginalFn, url: string, options: Partial<VisitOptions>): Chainable<Element>
//     }
//   }
// }
