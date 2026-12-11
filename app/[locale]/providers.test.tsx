import React from 'react';
import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useSession } from 'next-auth/react';
import type { Session } from 'next-auth';

vi.mock('next-intl', () => ({ useLocale: () => 'en' }));

import Providers from './providers';

// The real next-auth/react SessionProvider: these tests check that the
// server-resolved session from the root layout spares the browser the
// /api/auth/session request (each one runs the jwt() callback's DB lookup).

function Probe() {
  const { data, status } = useSession();
  return <div data-testid="probe">{`${status}:${data?.user?.name ?? '-'}`}</div>;
}

const session: Session = {
  user: { id: 'u1', name: 'Alice', email: 'alice@example.com' },
  expires: '2999-01-01T00:00:00.000Z',
};

let fetchSpy: ReturnType<typeof vi.fn>;

beforeEach(() => {
  fetchSpy = vi.fn(async () => new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } }));
  vi.stubGlobal('fetch', fetchSpy);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function sessionRequests(): unknown[] {
  return fetchSpy.mock.calls.filter(([url]) => String(url).includes('/api/auth/session'));
}

describe('Providers session', () => {
  it('starts authenticated from the server session without fetching /api/auth/session', async () => {
    render(<Providers session={session}><Probe /></Providers>);
    await act(async () => {});
    expect(screen.getByTestId('probe').textContent).toBe('authenticated:Alice');
    expect(sessionRequests()).toHaveLength(0);
  });

  it('starts unauthenticated from a null server session without fetching', async () => {
    render(<Providers session={null}><Probe /></Providers>);
    await act(async () => {});
    expect(screen.getByTestId('probe').textContent).toBe('unauthenticated:-');
    expect(sessionRequests()).toHaveLength(0);
  });

  it('does not refetch the session when the window regains focus', async () => {
    // jsdom reports "prerender" by default; SessionProvider only refetches on "visible".
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
    render(<Providers session={session}><Probe /></Providers>);
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    expect(sessionRequests()).toHaveLength(0);
    expect(screen.getByTestId('probe').textContent).toBe('authenticated:Alice');
  });
});
