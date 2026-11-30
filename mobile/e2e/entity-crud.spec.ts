import { expect, test, type Page } from '@playwright/test';
import { login } from './helpers';

// Runs only against the app built by scripts/run_mobile_entity_playwright.sh,
// whose schema adds mobile_note (full create / edit / delete) and mobile_log
// (list and view only, one seeded row whose logged_at is 2026-11-29T03:15:00Z) to the default one.

async function openList(page: Page, entity: string) {
  await login(page);
  await page.getByTestId(`footer-tab-${entity}`).click();
  await expect(page.getByTestId(`list-${entity}`)).toBeVisible();
}

async function createNote(page: Page, title: string) {
  await page.getByTestId('list-new').click();
  await expect(page.getByTestId('form-new-mobile_note')).toBeVisible();
  await page.getByTestId('field-title').fill(title);
  await page.getByTestId('field-status-open').click();
  await page.getByTestId('field-priority').fill('3');
  await page.getByTestId('form-save').click();
  await expect(page.getByTestId('view-mobile_note')).toBeVisible();
}

test.describe('Native entity screens: create, edit, delete, list', () => {
  test('an entity with native screens opens its list from the footer', async ({ page }) => {
    await openList(page, 'mobile_note');
    await expect(page.getByTestId('list-title')).toHaveText('Mobile Note');
    await expect(page.getByTestId('list-new')).toBeVisible();
    await expect(page.getByTestId('list-page')).toHaveText('1 / 1');
  });

  test('the list pages through the zero-based REST pages', async ({ page }) => {
    const requested: string[] = [];
    await page.route('**/api/mobile_note?*', (route) => {
      const url = new URL(route.request().url());
      requested.push(url.searchParams.get('page') ?? '');
      const index = Number(url.searchParams.get('page'));
      const rows = Array.from({ length: 20 }, (_, i) => ({ id: `n${index}-${i}`, title: `Note ${index}-${i}`, status: 'open' }));
      return route.fulfill({ json: { rows, total: 45, page: index, pageSize: 20 } });
    });
    await openList(page, 'mobile_note');
    await expect(page.getByTestId('list-page')).toHaveText('1 / 3');
    await expect(page.getByTestId('list-prev')).toHaveAttribute('aria-disabled', 'true');
    await page.getByTestId('list-next').click();
    await expect(page.getByTestId('list-page')).toHaveText('2 / 3');
    await expect(page.getByTestId('list-row-n1-0')).toBeVisible();
    expect(requested).toEqual(['0', '1']);
  });

  test('creating a record shows it on the detail screen and in the list', async ({ page }) => {
    await openList(page, 'mobile_note');
    await createNote(page, 'Created from the phone');
    await expect(page.getByTestId('view-field-title')).toHaveText('Created from the phone');
    await expect(page.getByTestId('view-field-status')).toHaveText('open');
    await expect(page.getByTestId('view-field-priority')).toHaveText('3');
    await expect(page.getByTestId('view-field-is_done')).toHaveText('No');
    await page.getByTestId('view-back').click();
    await expect(page.getByText('Created from the phone')).toBeVisible();
  });

  test('the shared validation rejects a missing required field before any request', async ({ page }) => {
    await openList(page, 'mobile_note');
    let writes = 0;
    await page.route('**/api/mobile_note', (route) => {
      if (route.request().method() === 'POST') writes += 1;
      return route.continue();
    });
    await page.getByTestId('list-new').click();
    await page.getByTestId('field-status-open').click();
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('form-validation-error')).toHaveText('Title is required');
    expect(writes).toBe(0);
  });

  test('a date-time field rejects text that is not a date and sends no request', async ({ page }) => {
    await openList(page, 'mobile_note');
    let writes = 0;
    await page.route('**/api/mobile_note', (route) => {
      if (route.request().method() === 'POST') writes += 1;
      return route.continue();
    });
    await page.getByTestId('list-new').click();
    await page.getByTestId('field-title').fill('Bad time');
    await page.getByTestId('field-status-open').click();
    await expect(page.getByTestId('field-remind_at')).toHaveAttribute('placeholder', 'YYYY-MM-DD HH:mm:ss');
    await page.getByTestId('field-remind_at').fill('test');
    await page.getByTestId('field-remind_at').blur();
    await expect(page.getByTestId('field-remind_at-error')).toBeVisible();
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('form-validation-error')).toHaveText('Remind At must be a valid date and time');
    expect(writes).toBe(0);
  });

  test('date, date-time and time inputs normalize typed values and save them', async ({ page }) => {
    await openList(page, 'mobile_note');
    await page.getByTestId('list-new').click();
    await page.getByTestId('field-title').fill('With times');
    await page.getByTestId('field-status-open').click();
    // A date-time is typed in local time; a value without seconds is completed.
    await page.getByTestId('field-remind_at').fill('2026-10-09 21:30');
    await page.getByTestId('field-remind_at').blur();
    await expect(page.getByTestId('field-remind_at')).toHaveValue('2026-10-09 21:30:00');
    await page.getByTestId('field-remind_time').fill('08:30');
    await page.getByTestId('field-remind_time').blur();
    await expect(page.getByTestId('field-remind_time')).toHaveValue('08:30:00');
    await page.getByTestId('field-due_on').fill('2026-02-30');
    await page.getByTestId('field-due_on').blur();
    await expect(page.getByTestId('field-due_on-error')).toBeVisible();
    await page.getByTestId('field-due_on-now').click();
    await expect(page.getByTestId('field-due_on-error')).toHaveCount(0);
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-mobile_note')).toBeVisible();
    await expect(page.getByTestId('view-field-remind_time')).toHaveText('08:30:00');
  });

  test('editing a record updates the detail screen', async ({ page }) => {
    await openList(page, 'mobile_note');
    await createNote(page, 'Before edit');
    await page.getByTestId('view-edit').click();
    await expect(page.getByTestId('form-edit-mobile_note')).toBeVisible();
    await expect(page.getByTestId('field-title')).toHaveValue('Before edit');
    await page.getByTestId('field-title').fill('After edit');
    await page.getByTestId('field-is_done').click();
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-field-title')).toHaveText('After edit');
    await expect(page.getByTestId('view-field-is_done')).toHaveText('Yes');
  });

  test('deleting a record asks for confirmation, then removes it from the list', async ({ page }) => {
    await openList(page, 'mobile_note');
    await createNote(page, 'Delete me');
    await page.getByTestId('view-delete').click();
    await expect(page.getByTestId('view-delete-confirm')).toBeVisible();
    await page.getByTestId('view-delete-confirm-no').click();
    await expect(page.getByTestId('view-delete-confirm')).toHaveCount(0);
    await page.getByTestId('view-delete').click();
    await page.getByTestId('view-delete-confirm-yes').click();
    await expect(page.getByTestId('list-mobile_note')).toBeVisible();
    await expect(page.getByText('Delete me')).toHaveCount(0);
  });

  test('a server-side rejection is shown with the shared error mapping', async ({ page }) => {
    await openList(page, 'mobile_note');
    await page.route('**/api/mobile_note', (route) =>
      route.request().method() === 'POST'
        ? route.fulfill({ status: 403, json: { error: 'Access denied', code: 'PERMISSION_DENIED' } })
        : route.continue(),
    );
    await page.getByTestId('list-new').click();
    await page.getByTestId('field-title').fill('Rejected');
    await page.getByTestId('field-status-open').click();
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('form-error')).toHaveText('You do not have permission to perform this action.');
  });
});

test.describe('Native entity screens: permission-hidden actions', () => {
  test('the New action is hidden when the caller cannot create', async ({ page }) => {
    await page.route('**/api/mobile/permissions**', (route) =>
      route.fulfill({ json: { create: false, read: true, update: true, delete: true, import: false } }),
    );
    await openList(page, 'mobile_note');
    await expect(page.getByTestId('list-title')).toBeVisible();
    await expect(page.getByTestId('list-new')).toHaveCount(0);
  });

  test('a form opened without create permission shows no fields', async ({ page }) => {
    await page.route('**/api/mobile/permissions**', (route) =>
      route.fulfill({ json: { create: false, read: true, update: true, delete: true, import: false } }),
    );
    await login(page);
    await page.goto('/entity/mobile_note/new');
    await expect(page.getByTestId('form-forbidden')).toBeVisible();
    await expect(page.getByTestId('form-save')).toHaveCount(0);
  });

  test('Edit and Delete are hidden on a record the caller cannot change', async ({ page }) => {
    await openList(page, 'mobile_note');
    await createNote(page, 'Read only for me');
    const url = page.url();
    await page.route('**/capabilities', (route) =>
      route.fulfill({ json: { operations: { read: true, update: false, delete: false } } }),
    );
    await page.goto(url);
    await expect(page.getByTestId('view-mobile_note')).toBeVisible();
    await expect(page.getByTestId('view-edit')).toHaveCount(0);
    await expect(page.getByTestId('view-delete')).toHaveCount(0);
  });

  test('an entity that is list-and-view only never offers New, Edit or Delete', async ({ page }) => {
    await openList(page, 'mobile_log');
    await expect(page.getByTestId('list-new')).toHaveCount(0);
    await expect(page.getByTestId('list-row-log-seed-1')).toBeVisible();
    await page.getByTestId('list-row-log-seed-1').click();
    await expect(page.getByTestId('view-field-message')).toHaveText('Seeded log entry');
    await expect(page.getByTestId('view-edit')).toHaveCount(0);
    await expect(page.getByTestId('view-delete')).toHaveCount(0);
  });

  test('an entity without native screens still says so', async ({ page }) => {
    await login(page);
    // `setting` has no list screen, so it keeps the placeholder (`user` has native screens: its MfaToggle is a slot).
    await page.goto('/entity/setting');
    await expect(page.getByTestId('entity-setting')).toBeVisible();
  });
});

test.describe('A blank text column that is not nullable (Issue #1437)', () => {
  // mobile_note.reference is `String @default("")`: null is refused by the database, so a blank value
  // is sent as '' (what the Web form saves), not as null.
  function captureBodies(page: Page, method: 'POST' | 'PUT') {
    const bodies: Record<string, unknown>[] = [];
    void page.route('**/api/mobile_note**', (route) => {
      const request = route.request();
      if (request.method() === method && /\/api\/mobile_note(\/[^/?]+)?$/.test(new URL(request.url()).pathname)) {
        bodies.push(request.postDataJSON() as Record<string, unknown>);
      }
      return route.continue();
    });
    return bodies;
  }

  test('a record left blank in that column is saved', async ({ page }) => {
    const bodies = captureBodies(page, 'POST');
    await openList(page, 'mobile_note');
    await createNote(page, 'Blank reference');
    await expect(page.getByTestId('view-field-reference')).toHaveText('-');
    expect(bodies).toHaveLength(1);
    expect(bodies[0].reference).toBe('');
    // A nullable column left blank is still sent as null.
    expect(bodies[0].details).toBeNull();
  });

  test('clearing the column on the edit form saves the empty string', async ({ page }) => {
    await openList(page, 'mobile_note');
    await page.getByTestId('list-new').click();
    await page.getByTestId('field-title').fill('Cleared reference');
    await page.getByTestId('field-status-open').click();
    await page.getByTestId('field-reference').fill('REF-1');
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-field-reference')).toHaveText('REF-1');
    const bodies = captureBodies(page, 'PUT');
    await page.getByTestId('view-edit').click();
    await expect(page.getByTestId('field-reference')).toHaveValue('REF-1');
    await page.getByTestId('field-reference').fill('');
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-field-reference')).toHaveText('-');
    expect(bodies).toHaveLength(1);
    expect(bodies[0].reference).toBe('');
  });
});

test.describe('Date-time values are shown in local time (Issue #1448)', () => {
  // UTC+9 all year, so the expected text does not depend on the machine the suite runs on.
  test.use({ timezoneId: 'Asia/Tokyo' });

  test('the list row and the detail screen show the local date and time, not the UTC instant', async ({ page }) => {
    await openList(page, 'mobile_log');
    await expect(page.getByTestId('list-cell-log-seed-1-logged_at')).toHaveText('Logged At: 2026-11-29 12:15');
    await page.getByTestId('list-row-log-seed-1').click();
    await expect(page.getByTestId('view-field-logged_at')).toHaveText('2026-11-29 12:15');
  });

  test('a date-time is typed in local time and saved as the UTC instant', async ({ page }) => {
    const bodies: Record<string, unknown>[] = [];
    await page.route('**/api/mobile_note', (route) => {
      if (route.request().method() === 'POST') bodies.push(route.request().postDataJSON() as Record<string, unknown>);
      return route.continue();
    });
    await openList(page, 'mobile_note');
    await page.getByTestId('list-new').click();
    await page.getByTestId('field-title').fill('Local reminder');
    await page.getByTestId('field-status-open').click();
    await expect(page.getByTestId('field-remind_at')).toHaveAttribute('placeholder', 'YYYY-MM-DD HH:mm:ss');
    await page.getByTestId('field-remind_at').fill('2026-10-09 21:30:00');
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-field-remind_at')).toHaveText('2026-10-09 21:30');
    // Asia/Tokyo is UTC+9: the instant stored is nine hours earlier.
    expect(bodies[0].remind_at).toBe('2026-10-09T12:30:00Z');
    // The edit form shows the stored instant in local time again.
    await page.getByTestId('view-edit').click();
    await expect(page.getByTestId('field-remind_at')).toHaveValue('2026-10-09 21:30:00');
    // An instant typed with an offset is accepted and shown in local time.
    await page.getByTestId('field-remind_at').fill('2026-10-10T00:00:00Z');
    await page.getByTestId('field-remind_at').blur();
    await expect(page.getByTestId('field-remind_at')).toHaveValue('2026-10-10 09:00:00');
  });

  test('a date is the same calendar day, with no time zone conversion', async ({ page }) => {
    const bodies: Record<string, unknown>[] = [];
    await page.route('**/api/mobile_note', (route) => {
      if (route.request().method() === 'POST') bodies.push(route.request().postDataJSON() as Record<string, unknown>);
      return route.continue();
    });
    await openList(page, 'mobile_note');
    await page.getByTestId('list-new').click();
    await page.getByTestId('field-title').fill('Dated note');
    await page.getByTestId('field-status-open').click();
    await page.getByTestId('field-due_on').fill('2026-10-09');
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-field-due_on')).toHaveText('2026-10-09');
    expect(bodies[0].due_on).toBe('2026-10-09T00:00:00.000Z');
  });

  test('an empty date-time still shows -', async ({ page }) => {
    await openList(page, 'mobile_note');
    await createNote(page, 'No reminder');
    await expect(page.getByTestId('view-field-remind_at')).toHaveText('-');
  });
});

test.describe('Entity and field names follow the language (Issue #1436)', () => {
  // messages/ja.json translates the field words `title` and `status` and the entity word `organization`; a word
  // the dictionary does not translate (a fixture entity's name) stays the English title.
  test('the list, form and detail screens show the dictionary words', async ({ page }) => {
    await openList(page, 'mobile_note');
    await page.getByTestId('header-locale').click();
    await expect(page.getByTestId('footer-tab-search')).toContainText('検索');
    await page.getByTestId('list-sort-toggle').click();
    await expect(page.getByTestId('list-sort-title')).toHaveText('タイトル');
    await page.getByTestId('list-filter-toggle').click();
    await expect(page.getByTestId('list-filter-panel')).toContainText('ステータス');
    await page.getByTestId('list-new').click();
    await expect(page.getByTestId('form-new-mobile_note')).toContainText('タイトル');
    await expect(page.getByTestId('form-new-mobile_note')).not.toContainText('Title');
    await page.getByTestId('field-title').fill('Japanese labels');
    await page.getByTestId('field-status-open').click();
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-mobile_note')).toContainText('ステータス');
    await expect(page.getByTestId('view-mobile_note')).not.toContainText('Status');
    // An entity whose name the dictionary translates.
    await page.goto('/entity/organization');
    await expect(page.getByTestId('list-title')).toHaveText('組織');
    // Back to English.
    await page.getByTestId('header-locale').click();
    await expect(page.getByTestId('list-title')).toHaveText('Organization');
    await expect(page.getByTestId('footer-tab-search')).toContainText('Search');
  });
});
