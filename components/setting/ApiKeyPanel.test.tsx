import React from 'react';
import { render, screen, waitFor, fireEvent, within } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';

const m = vi.hoisted(() => ({
  listApiKeys: vi.fn(),
  issueApiKey: vi.fn(),
  updateApiKeyScope: vi.fn(),
  setApiKeyExpiry: vi.fn(),
  revokeApiKey: vi.fn(),
}));

// One function for every call, as next-intl returns a stable `t`; the panel loads its keys in an effect keyed on it.
const translate = (key: string, values?: Record<string, string>) =>
  values ? `${key} ${Object.values(values).join(' ')}` : key;
vi.mock('next-intl', () => ({ useTranslations: () => translate }));
vi.mock('@/lib/setting/api-key-actions', () => m);

import ApiKeyPanel from './ApiKeyPanel';

// The panel sits in a collapsed section, as the password section does.
const expand = () => fireEvent.click(screen.getByRole('button', { name: 'title' }));

const ROLES = [
  { id: 'role-sales', name: 'Sales' },
  { id: 'role-creator', name: 'Creator' },
];

const summary = (over: Record<string, unknown> = {}) => ({
  id: 'key-1',
  name: 'CI',
  hint: 'mk_abcdef',
  issuedAt: '2026-10-31T00:00:00.000Z',
  expiresAt: null,
  expired: false,
  restricted: false,
  roles: [],
  noPermission: false,
  ...over,
});

const overview = (over: Record<string, unknown> = {}) => ({
  keys: [],
  roleOptions: ROLES,
  defaultExpiryDays: 90,
  maxKeys: 10,
  ...over,
});

// The new key is the only text input with a readonly flag; expiry inputs are datetime-local.
const keyInput = (c: HTMLElement) => c.querySelector('input[readonly]') as HTMLInputElement | null;
const NEW_KEY = 'mk_' + 'b'.repeat(64);

const issueForm = () => within(screen.getByTestId('api-key-issue-form'));
const row = (name: string) => within(screen.getByText(new RegExp(`^keyHeading ${name} `)).closest('[data-testid="api-key-row"]') as HTMLElement);
const typeName = (value: string) =>
  fireEvent.change(screen.getByTestId('api-key-name').querySelector('input') ?? screen.getByTestId('api-key-name'), {
    target: { value },
  });

async function open(o = overview()) {
  m.listApiKeys.mockResolvedValue(o);
  const view = render(<ApiKeyPanel />);
  expand();
  await waitFor(() => expect(screen.getByTestId('api-key-issue-form')).toBeInTheDocument());
  return view;
}

beforeEach(() => {
  for (const fn of Object.values(m)) fn.mockReset();
});

describe('ApiKeyPanel', () => {
  it('lists each key by name and hint with what it may do, never by value', async () => {
    const { container } = await open(overview({
      keys: [
        summary(),
        summary({ id: 'key-2', name: 'Limited', restricted: true, roles: [ROLES[0]] }),
        summary({ id: 'key-3', name: 'Orphan', restricted: true, roles: [], noPermission: true }),
      ],
    }));

    expect(row('CI').getByText('scopeAll')).toBeInTheDocument();
    expect(row('Limited').getByText('scopeRoles Sales')).toBeInTheDocument();
    expect(row('Orphan').getByText('scopeNone')).toBeInTheDocument();
    expect(screen.getByText('keyHeading CI mk_abcdef')).toBeInTheDocument();
    expect(keyInput(container)).toBeNull();
  });

  it('says there is no key yet', async () => {
    await open();
    expect(screen.getByText('noKeys')).toBeInTheDocument();
  });

  it('issues a named key with the default expiry, shows it once and adds it to the list', async () => {
    m.issueApiKey.mockResolvedValue({ ok: true, apiKey: NEW_KEY, key: summary({ id: 'new', name: 'Deploy' }) });
    const { container, unmount } = await open();

    const expiry = issueForm().getByTestId('api-key-issue-expiry') as HTMLInputElement;
    const days = (new Date(expiry.value).getTime() - Date.now()) / 86_400_000;
    expect(days).toBeGreaterThan(89);
    expect(days).toBeLessThan(91);

    typeName('Deploy');
    fireEvent.click(issueForm().getByRole('button', { name: 'issue' }));

    await waitFor(() => expect(screen.getByText('shownOnce')).toBeInTheDocument());
    expect(keyInput(container)!.value).toBe(NEW_KEY);
    expect(m.issueApiKey).toHaveBeenCalledWith({
      name: 'Deploy',
      expiresAt: expect.any(String),
      restricted: false,
      roleIds: [],
    });
    expect(screen.getByText('keyHeading Deploy mk_abcdef')).toBeInTheDocument();

    unmount();
    const again = await open(overview({ keys: [summary({ id: 'new', name: 'Deploy' })] }));
    expect(keyInput(again.container)).toBeNull();
    expect(again.container.textContent).not.toContain(NEW_KEY);
  });

  it('issues a key limited to the ticked roles', async () => {
    m.issueApiKey.mockResolvedValue({ ok: true, apiKey: NEW_KEY, key: summary({ id: 'new', restricted: true, roles: [ROLES[1]] }) });
    await open();

    typeName('Mine');
    fireEvent.click(issueForm().getByLabelText('restrictOption'));
    fireEvent.click(issueForm().getByLabelText('Creator'));
    fireEvent.click(issueForm().getByRole('button', { name: 'issue' }));

    await waitFor(() => expect(m.issueApiKey).toHaveBeenCalled());
    expect(m.issueApiKey.mock.calls[0][0]).toMatchObject({ restricted: true, roleIds: ['role-creator'] });
  });

  it('refuses on the client: no name, no role for a limited key, a past expiry', async () => {
    await open();

    fireEvent.click(issueForm().getByRole('button', { name: 'issue' }));
    expect(await screen.findByText('refused.nameInvalid')).toBeInTheDocument();

    typeName('x');
    fireEvent.click(issueForm().getByLabelText('restrictOption'));
    fireEvent.click(issueForm().getByRole('button', { name: 'issue' }));
    expect(await screen.findByText('refused.rolesRequired')).toBeInTheDocument();

    fireEvent.click(issueForm().getByLabelText('restrictOption'));
    fireEvent.change(issueForm().getByTestId('api-key-issue-expiry'), { target: { value: '2001-01-01T00:00' } });
    fireEvent.click(issueForm().getByRole('button', { name: 'issue' }));
    expect(await screen.findByText('refused.expiryInvalid')).toBeInTheDocument();

    expect(m.issueApiKey).not.toHaveBeenCalled();
  });

  it('shows the reason the server refused, and an error when issuing fails, without a key on screen', async () => {
    m.issueApiKey.mockResolvedValueOnce({ ok: false, reason: 'limitReached' }).mockRejectedValueOnce(new Error('boom'));
    const { container } = await open();
    typeName('x');

    fireEvent.click(issueForm().getByRole('button', { name: 'issue' }));
    expect(await screen.findByText('refused.limitReached')).toBeInTheDocument();
    fireEvent.click(issueForm().getByRole('button', { name: 'issue' }));
    expect(await screen.findByText('issueFailed')).toBeInTheDocument();
    expect(keyInput(container)).toBeNull();
  });

  it('starts at "never expires" when the site default is none', async () => {
    m.issueApiKey.mockResolvedValue({ ok: true, apiKey: NEW_KEY, key: summary({ id: 'new' }) });
    await open(overview({ defaultExpiryDays: null }));
    expect(issueForm().queryByTestId('api-key-issue-expiry')).toBeNull();

    typeName('x');
    fireEvent.click(issueForm().getByRole('button', { name: 'issue' }));
    await waitFor(() => expect(m.issueApiKey).toHaveBeenCalledWith(expect.objectContaining({ expiresAt: null })));
  });

  it('disables issuing at the per-user limit', async () => {
    await open(overview({ keys: [summary()], maxKeys: 1 }));
    expect(issueForm().getByRole('button', { name: 'issue' })).toBeDisabled();
    expect(screen.getByText('limitReached 1')).toBeInTheDocument();
  });

  it('shows the expiry of each key: a date, elapsed, or none', async () => {
    await open(overview({
      keys: [
        summary({ id: 'a', name: 'A', expiresAt: '2030-01-01T00:00:00.000Z' }),
        summary({ id: 'b', name: 'B', expiresAt: '2020-01-01T00:00:00.000Z', expired: true }),
        summary({ id: 'c', name: 'C' }),
      ],
    }));
    expect(row('A').getByText(/expires /)).toBeInTheDocument();
    expect(row('B').getByText(/expired /)).toBeInTheDocument();
    expect(row('C').getByText(/neverExpires/)).toBeInTheDocument();
  });

  it("changes a key's roles and its expiry through the server", async () => {
    m.updateApiKeyScope.mockResolvedValue({ ok: true, key: summary({ restricted: true, roles: [ROLES[0]] }) });
    m.setApiKeyExpiry.mockResolvedValue({ ok: true, key: summary({ restricted: true, roles: [ROLES[0]], expiresAt: '2031-02-03T04:05:00.000Z' }) });
    await open(overview({ keys: [summary()] }));

    fireEvent.click(row('CI').getByRole('button', { name: 'changeScope' }));
    fireEvent.click(row('CI').getByLabelText('restrictOption'));
    fireEvent.click(row('CI').getByLabelText('Sales'));
    fireEvent.click(row('CI').getByRole('button', { name: 'saveScope' }));
    await waitFor(() => expect(m.updateApiKeyScope).toHaveBeenCalledWith('key-1', { restricted: true, roleIds: ['role-sales'] }));
    await waitFor(() => expect(row('CI').getByText('scopeRoles Sales')).toBeInTheDocument());

    fireEvent.click(row('CI').getByRole('button', { name: 'changeExpiry' }));
    fireEvent.click(row('CI').getByLabelText('neverExpiresOption'));
    fireEvent.change(row('CI').getByTestId('api-key-change-expiry'), { target: { value: '2031-02-03T04:05' } });
    fireEvent.click(row('CI').getByRole('button', { name: 'saveExpiry' }));
    await waitFor(() => expect(m.setApiKeyExpiry).toHaveBeenCalledWith('key-1', new Date('2031-02-03T04:05').toISOString()));
  });

  it('revokes a key only after confirmation, and removes it from the list', async () => {
    m.revokeApiKey.mockResolvedValue({ ok: true });
    await open(overview({ keys: [summary(), summary({ id: 'key-2', name: 'Other' })] }));

    fireEvent.click(row('CI').getByRole('button', { name: 'revoke' }));
    const dialog = await screen.findByRole('dialog');
    expect(m.revokeApiKey).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'revokeConfirm' }));

    await waitFor(() => expect(m.revokeApiKey).toHaveBeenCalledWith('key-1'));
    await waitFor(() => expect(screen.queryByText('keyHeading CI mk_abcdef')).toBeNull());
    expect(screen.getByText('keyHeading Other mk_abcdef')).toBeInTheDocument();
  });
});
