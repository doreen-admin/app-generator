import { expect, test, type Page } from '@playwright/test';
import { login } from './helpers';

// Runs only against the app built by scripts/run_mobile_entity_playwright.sh, whose schema adds
// mobile_task (a required foreign key to mobile_group, a many-to-many to mobile_tag and a one-to-one
// selector to mobile_profile) and mobile_org_item (a foreign key to organization). The script seeds
// two groups, three tags, two profiles, and two organizations: only "Mobile Own Org" has the test
// user as a member.

async function openNew(page: Page, entity: string) {
  await login(page);
  await page.getByTestId(`footer-tab-${entity}`).click();
  await expect(page.getByTestId(`list-${entity}`)).toBeVisible();
  await page.getByTestId('list-new').click();
  await expect(page.getByTestId(`form-new-${entity}`)).toBeVisible();
}

/** Opens a field's picker, optionally searches, and taps one candidate. */
async function pick(page: Page, field: string, optionId: string, search?: string) {
  await page.getByTestId(`picker-open-${field}`).click();
  await expect(page.getByTestId(`picker-modal-${field}`)).toBeVisible();
  if (search !== undefined) await page.getByTestId('picker-search').fill(search);
  await page.getByTestId(`picker-option-${optionId}`).click();
}

/** Records the JSON body of the next write to an entity's REST route. */
function captureWrite(page: Page, entity: string, method: 'POST' | 'PUT') {
  const bodies: Record<string, unknown>[] = [];
  void page.route(`**/api/${entity}**`, (route) => {
    const request = route.request();
    if (request.method() === method && /\/api\/[a-z_]+(\/[^/?]+)?$/.test(new URL(request.url()).pathname)) {
      bodies.push(request.postDataJSON() as Record<string, unknown>);
    }
    return route.continue();
  });
  return bodies;
}

test.describe('Relation pickers: many-to-one foreign key', () => {
  test('selecting a candidate fills the field and the record shows its label', async ({ page }) => {
    const bodies = captureWrite(page, 'mobile_task', 'POST');
    await openNew(page, 'mobile_task');
    await page.getByTestId('field-title').fill('Pick a group');
    await expect(page.getByTestId('picker-selected-mobile_group_id')).toHaveText('-');
    await pick(page, 'mobile_group_id', 'group-seed-2');
    await expect(page.getByTestId('picker-modal-mobile_group_id')).toHaveCount(0);
    await expect(page.getByTestId('picker-selected-mobile_group_id')).toHaveText('Beta Group');
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-mobile_task')).toBeVisible();
    await expect(page.getByTestId('view-field-mobile_group_id')).toHaveText('Beta Group');
    expect(bodies).toHaveLength(1);
    expect(bodies[0].mobile_group_id).toBe('group-seed-2');
  });

  test('searching narrows the candidates, and the current selection is still offered', async ({ page }) => {
    await openNew(page, 'mobile_task');
    await pick(page, 'mobile_group_id', 'group-seed-2');
    await page.getByTestId('picker-open-mobile_group_id').click();
    await expect(page.getByTestId('picker-option-group-seed-1')).toBeVisible();
    await page.getByTestId('picker-search').fill('Alpha');
    await expect(page.getByTestId('picker-option-group-seed-1')).toBeVisible();
    // The selected record is returned although it does not match the text.
    await expect(page.getByTestId('picker-option-group-seed-2')).toBeVisible();
    await page.getByTestId('picker-search').fill('Nothing matches this');
    await expect(page.getByTestId('picker-option-group-seed-1')).toHaveCount(0);
    await page.getByTestId('picker-done').click();
    await expect(page.getByTestId('picker-modal-mobile_group_id')).toHaveCount(0);
  });

  test('the search carries the hosting entity and the form values the field names', async ({ page }) => {
    const urls: string[] = [];
    page.on('request', (request) => {
      if (request.url().includes('/api/mobile_tag/options')) urls.push(request.url());
    });
    await openNew(page, 'mobile_task');
    await pick(page, 'mobile_group_id', 'group-seed-1');
    await page.getByTestId('picker-open-mobile_label_id').click();
    await expect(page.getByTestId('picker-option-tag-seed-1')).toBeVisible();
    const last = new URL(urls[urls.length - 1]);
    expect(last.searchParams.get('caller')).toBe('mobile_task');
    // The label field names the group field in its x-autocomplete-context.
    expect(JSON.parse(last.searchParams.get('context') as string)).toEqual({ mobile_group_id: 'group-seed-1' });
  });

  test('a required foreign key left empty is rejected by the shared validation before any request', async ({ page }) => {
    const bodies = captureWrite(page, 'mobile_task', 'POST');
    await openNew(page, 'mobile_task');
    await page.getByTestId('field-title').fill('No group');
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('form-validation-error')).toHaveText('Mobile Group is required');
    expect(bodies).toHaveLength(0);
  });

  test('editing shows the saved selection and changing it updates the record', async ({ page }) => {
    await openNew(page, 'mobile_task');
    await page.getByTestId('field-title').fill('Move me');
    await pick(page, 'mobile_group_id', 'group-seed-1');
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-field-mobile_group_id')).toHaveText('Alpha Group');
    await page.getByTestId('view-edit').click();
    await expect(page.getByTestId('picker-selected-mobile_group_id')).toHaveText('Alpha Group');
    await pick(page, 'mobile_group_id', 'group-seed-2');
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-field-mobile_group_id')).toHaveText('Beta Group');
  });

  test('a target the caller cannot read shows the field disabled with the shared message', async ({ page }) => {
    await page.route('**/api/mobile_group/options**', (route) =>
      route.fulfill({ status: 403, json: { error: 'Access denied' } }),
    );
    await openNew(page, 'mobile_task');
    await expect(page.getByTestId('picker-denied-mobile_group_id')).toBeVisible();
    await expect(page.getByTestId('picker-denied-mobile_group_id')).toContainText('You do not have permission to view mobile_group options.');
    await expect(page.getByTestId('picker-open-mobile_group_id')).toHaveCount(0);
  });
});

test.describe('Relation pickers: one-to-one selector', () => {
  test('an optional selector can be selected, then cleared, and is sent as null', async ({ page }) => {
    const bodies = captureWrite(page, 'mobile_task', 'POST');
    await openNew(page, 'mobile_task');
    await page.getByTestId('field-title').fill('Optional profile');
    await pick(page, 'mobile_group_id', 'group-seed-1');
    await pick(page, 'mobile_profile_id', 'profile-seed-1');
    await expect(page.getByTestId('picker-selected-mobile_profile_id')).toHaveText('Profile One');
    await page.getByTestId('picker-clear-mobile_profile_id').click();
    await expect(page.getByTestId('picker-selected-mobile_profile_id')).toHaveText('-');
    await expect(page.getByTestId('picker-clear-mobile_profile_id')).toHaveCount(0);
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-mobile_task')).toBeVisible();
    await expect(page.getByTestId('view-field-mobile_profile_id')).toHaveText('-');
    expect(bodies[0].mobile_profile_id).toBeNull();
  });

  test('a selected profile is saved and shown by its label', async ({ page }) => {
    await openNew(page, 'mobile_task');
    await page.getByTestId('field-title').fill('With profile');
    await pick(page, 'mobile_group_id', 'group-seed-1');
    await pick(page, 'mobile_profile_id', 'profile-seed-2');
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-field-mobile_profile_id')).toHaveText('Profile Two');
  });

  test('a profile already linked to another record is rejected with the shared message', async ({ page }) => {
    await openNew(page, 'mobile_task');
    for (const title of ['Takes the profile', 'Wants the same profile']) {
      await page.getByTestId('field-title').fill(title);
      await pick(page, 'mobile_group_id', 'group-seed-1');
      await pick(page, 'mobile_profile_id', 'profile-seed-3');
      await page.getByTestId('form-save').click();
      if (title === 'Takes the profile') {
        await expect(page.getByTestId('view-mobile_task')).toBeVisible();
        await page.getByTestId('view-back').click();
        await page.getByTestId('list-new').click();
        await expect(page.getByTestId('form-new-mobile_task')).toBeVisible();
      }
    }
    await expect(page.getByTestId('form-error')).toContainText('is already linked to another record');
  });
});

test.describe('Relation pickers: many-to-many', () => {
  test('several records can be added and one removed before saving', async ({ page }) => {
    const bodies = captureWrite(page, 'mobile_task', 'POST');
    await openNew(page, 'mobile_task');
    await page.getByTestId('field-title').fill('Tagged');
    await pick(page, 'mobile_group_id', 'group-seed-1');
    await page.getByTestId('picker-open-tags').click();
    await page.getByTestId('picker-option-tag-seed-1').click();
    await page.getByTestId('picker-option-tag-seed-2').click();
    // The modal stays open while a set is chosen.
    await expect(page.getByTestId('picker-modal-tags')).toBeVisible();
    await page.getByTestId('picker-done').click();
    await expect(page.getByTestId('picker-chip-tags-tag-seed-1')).toContainText('Red');
    await expect(page.getByTestId('picker-chip-tags-tag-seed-2')).toContainText('Green');
    await page.getByTestId('picker-remove-tags-tag-seed-2').click();
    await expect(page.getByTestId('picker-chip-tags-tag-seed-2')).toHaveCount(0);
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-field-tags')).toHaveText('Red');
    expect(bodies[0].tags_ids).toEqual(['tag-seed-1']);
  });

  test('editing keeps the saved set, adds to it, and an emptied set is sent as an empty list', async ({ page }) => {
    await openNew(page, 'mobile_task');
    await page.getByTestId('field-title').fill('Edit tags');
    await pick(page, 'mobile_group_id', 'group-seed-1');
    await page.getByTestId('picker-open-tags').click();
    await page.getByTestId('picker-option-tag-seed-1').click();
    await page.getByTestId('picker-done').click();
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-field-tags')).toHaveText('Red');

    await page.getByTestId('view-edit').click();
    await expect(page.getByTestId('picker-chip-tags-tag-seed-1')).toContainText('Red');
    await page.getByTestId('picker-open-tags').click();
    await page.getByTestId('picker-option-tag-seed-3').click();
    await page.getByTestId('picker-done').click();
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-field-tags')).toContainText('Red');
    await expect(page.getByTestId('view-field-tags')).toContainText('Blue');

    const bodies = captureWrite(page, 'mobile_task', 'PUT');
    await page.getByTestId('view-edit').click();
    await page.getByTestId('picker-remove-tags-tag-seed-1').click();
    await page.getByTestId('picker-remove-tags-tag-seed-3').click();
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-field-tags')).toHaveText('-');
    expect(bodies[0].tags_ids).toEqual([]);
  });
});

test.describe('Relation pickers: organization isolation', () => {
  test('only organizations the user belongs to are offered, by browsing and by searching', async ({ page }) => {
    await openNew(page, 'mobile_org_item');
    await page.getByTestId('field-name').fill('Scoped item');
    await page.getByTestId('picker-open-organization_id').click();
    await expect(page.getByTestId('picker-option-org-own')).toBeVisible();
    await expect(page.getByTestId('picker-option-org-foreign')).toHaveCount(0);
    await page.getByTestId('picker-search').fill('Foreign');
    await expect(page.getByTestId('picker-empty')).toBeVisible();
    await expect(page.getByTestId('picker-option-org-foreign')).toHaveCount(0);
    await page.getByTestId('picker-search').fill('Own');
    await page.getByTestId('picker-option-org-own').click();
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-field-organization_id')).toHaveText('Mobile Own Org');
  });
});

test.describe('List: sort and filter by a relation column', () => {
  async function createTask(page: Page, title: string, groupId: string) {
    await page.getByTestId('list-new').click();
    await page.getByTestId('field-title').fill(title);
    await pick(page, 'mobile_group_id', groupId);
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-mobile_task')).toBeVisible();
    await page.getByTestId('view-back').click();
    await expect(page.getByTestId('list-mobile_task')).toBeVisible();
  }

  test('the list sorts and filters by the related record label', async ({ page }) => {
    await login(page);
    await page.getByTestId('footer-tab-mobile_task').click();
    await expect(page.getByTestId('list-mobile_task')).toBeVisible();
    await createTask(page, 'Rel zeta', 'group-seed-1');
    await createTask(page, 'Rel eta', 'group-seed-2');
    await page.getByTestId('list-search').fill('Rel ');
    const titles = page.locator('[data-testid^="list-cell-"][data-testid$="-title"]');
    await expect(titles).toHaveCount(2);
    const sorts: string[] = [];
    const filters: string[] = [];
    page.on('request', (request) => {
      if (!request.url().includes('/api/mobile_task?')) return;
      const params = new URL(request.url()).searchParams;
      sorts.push(params.get('sort') ?? '');
      filters.push(params.get('f.mobile_group') ?? '');
    });
    await page.getByTestId('list-sort-toggle').click();
    await page.getByTestId('list-sort-mobile_group').click();
    // The list refetches after a debounce, so wait for the ascending request before the next click.
    await expect.poll(() => sorts).toContain('mobile_group:asc');
    await expect(titles.first()).toHaveText('Rel zeta'); // Alpha Group first
    await page.getByTestId('list-sort-mobile_group').click();
    await expect(titles.first()).toHaveText('Rel eta'); // Beta Group first
    expect(sorts).toContain('mobile_group:asc');
    expect(sorts).toContain('mobile_group:desc');
    await page.getByTestId('list-filter-toggle').click();
    await page.getByTestId('list-filter-mobile_group').fill('Beta');
    await expect(titles).toHaveCount(1);
    await expect(titles.first()).toHaveText('Rel eta');
    expect(filters).toContain('Beta');
  });

  test('a list row shows the relation columns of x-display.table by their label (Issue #1447)', async ({ page }) => {
    // mobile_task's table lists title, mobile_group (required) and mobile_profile (a nullable one-to-one selector).
    let listBody: { rows: Record<string, unknown>[] } | null = null;
    page.on('response', async (response) => {
      if (response.url().includes('/api/mobile_task?') && response.request().method() === 'GET') {
        listBody = (await response.json()) as { rows: Record<string, unknown>[] };
      }
    });
    await login(page);
    await page.getByTestId('footer-tab-mobile_task').click();
    await expect(page.getByTestId('list-mobile_task')).toBeVisible();
    await page.getByTestId('list-new').click();
    await page.getByTestId('field-title').fill('Row with labels');
    await pick(page, 'mobile_group_id', 'group-seed-2');
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-mobile_task')).toBeVisible();
    const id = new URL(page.url()).pathname.split('/').pop()!;
    await page.getByTestId('view-back').click();
    await page.getByTestId('list-search').fill('Row with labels');
    await expect(page.getByTestId(`list-cell-${id}-title`)).toHaveText('Row with labels');
    await expect(page.getByTestId(`list-cell-${id}-mobile_group_id`)).toHaveText('Mobile Group: Beta Group');
    // No profile linked: the cell reads `-`, never an id.
    await expect(page.getByTestId(`list-cell-${id}-mobile_profile_id`)).toHaveText('Mobile Profile: -');
    // The REST list already embeds the related record under the relation name; the row reads its label from it.
    await expect.poll(() => listBody?.rows.find((row) => row.id === id)?.mobile_group).toMatchObject({ id: 'group-seed-2', name: 'Beta Group' });
  });
});

test.describe('Relation pickers: one-to-many list of the entity\'s own kind', () => {
  // mobile_step.children: the picker offers records that have no parent yet, and never the record itself or one of its ancestors (the options route applies this from the record id the form sends). The script seeds step-holder (parent of step-owned), the free records step-a1,
  // step-a2 and step-e2, step-edit (parent of step-e1) and step-top (parent of step-mid) and step-free. Each test acts on its own records.

  async function openStep(page: Page, id: string) {
    await login(page);
    await page.getByTestId('footer-tab-mobile_step').click();
    await expect(page.getByTestId('list-mobile_step')).toBeVisible();
    await page.getByTestId(`list-row-${id}`).click();
    await expect(page.getByTestId('view-mobile_step')).toBeVisible();
  }

  test('a new record takes free records as children and is not offered a record that has another parent', async ({ page }) => {
    const bodies = captureWrite(page, 'mobile_step', 'POST');
    await openNew(page, 'mobile_step');
    await page.getByTestId('field-name').fill('Assembly');
    await page.getByTestId('picker-open-children').click();
    await expect(page.getByTestId('picker-option-step-a1')).toBeVisible();
    await expect(page.getByTestId('picker-option-step-a2')).toBeVisible();
    await expect(page.getByTestId('picker-option-step-owned')).toHaveCount(0);
    await page.getByTestId('picker-option-step-a1').click();
    await page.getByTestId('picker-option-step-a2').click();
    await page.getByTestId('picker-done').click();
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-mobile_step')).toBeVisible();
    await expect(page.getByTestId('view-field-children')).toContainText('Free A1');
    await expect(page.getByTestId('view-field-children')).toContainText('Free A2');
    expect(bodies[0].children_ids).toEqual(['step-a1', 'step-a2']);
  });

  test('editing never offers the record itself, keeps its children, and sends the changed set', async ({ page }) => {
    await openStep(page, 'step-edit');
    await expect(page.getByTestId('view-field-children')).toHaveText('Child E1');
    const bodies = captureWrite(page, 'mobile_step', 'PUT');
    await page.getByTestId('view-edit').click();
    await expect(page.getByTestId('picker-chip-children-step-e1')).toContainText('Child E1');
    await page.getByTestId('picker-open-children').click();
    await expect(page.getByTestId('picker-option-step-e2')).toBeVisible();
    await expect(page.getByTestId('picker-option-step-edit')).toHaveCount(0);
    await expect(page.getByTestId('picker-option-step-owned')).toHaveCount(0);
    await page.getByTestId('picker-option-step-e2').click();
    await page.getByTestId('picker-done').click();
    await page.getByTestId('picker-remove-children-step-e1').click();
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-field-children')).toHaveText('Free E2');
    expect(bodies[0].children_ids).toEqual(['step-e2']);
  });

  test('an ancestor is not offered, so a cycle cannot be built from the form', async ({ page }) => {
    await openStep(page, 'step-mid');
    await page.getByTestId('view-edit').click();
    await page.getByTestId('picker-open-children').click();
    await expect(page.getByTestId('picker-option-step-free')).toBeVisible();
    await expect(page.getByTestId('picker-option-step-top')).toHaveCount(0);
    await expect(page.getByTestId('picker-option-step-mid')).toHaveCount(0);
  });
});

test.describe('Detail screen: related records link to their own screens', () => {
  test('a many-to-one reference and a many-to-many list each open the related record', async ({ page }) => {
    await openNew(page, 'mobile_task');
    await page.getByTestId('field-title').fill('Link to related records');
    await pick(page, 'mobile_group_id', 'group-seed-2');
    await page.getByTestId('picker-open-tags').click();
    await page.getByTestId('picker-option-tag-seed-1').click();
    await page.getByTestId('picker-option-tag-seed-3').click();
    await page.getByTestId('picker-done').click();
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-mobile_task')).toBeVisible();

    await expect(page.getByTestId('view-field-mobile_group_id-link-group-seed-2')).toHaveText('Beta Group');
    await expect(page.getByTestId('view-field-tags-link-tag-seed-1')).toHaveText('Red');
    await expect(page.getByTestId('view-field-tags-link-tag-seed-3')).toHaveText('Blue');

    await page.getByTestId('view-field-mobile_group_id-link-group-seed-2').click();
    await expect(page.getByTestId('view-mobile_group')).toBeVisible();
    await expect(page.getByTestId('view-field-name')).toHaveText('Beta Group');
    await page.goBack();
    await expect(page.getByTestId('view-mobile_task')).toBeVisible();

    await page.getByTestId('view-field-tags-link-tag-seed-3').click();
    await expect(page.getByTestId('view-mobile_tag')).toBeVisible();
  });

  test('an empty relation reads as a dash and has no link', async ({ page }) => {
    await openNew(page, 'mobile_task');
    await page.getByTestId('field-title').fill('No related records');
    await pick(page, 'mobile_group_id', 'group-seed-1');
    await page.getByTestId('form-save').click();
    await expect(page.getByTestId('view-field-tags')).toHaveText('-');
    await expect(page.getByTestId('view-field-tags').locator('[role=link]')).toHaveCount(0);
  });
});
