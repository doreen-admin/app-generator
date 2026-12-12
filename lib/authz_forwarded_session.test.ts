// getCookieSession() takes the session proxy.ts already resolved (lib/auth/forwarded-session.ts)
// instead of running auth() -- and the jwt() callback's DB lookup -- a second time, but only a
// value it can verify.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { FORWARDED_SESSION_HEADER, encodeForwardedSession } from '@/lib/auth/forwarded-session';

const { auth, headerValues } = vi.hoisted(() => ({ auth: vi.fn(), headerValues: new Map<string, string>() }));

vi.mock('@/lib/prisma', () => ({ default: {} }));
vi.mock('@/auth', () => ({ auth }));
vi.mock('next/headers', () => ({
  headers: async () => ({ get: (name: string) => headerValues.get(name) ?? null }),
}));

import { getSessionForClientProvider, getSessionUserId } from './authz';

const SECRET = 'authz-forwarded-session-test-secret';
const forwardedFor = (id: string, extra: Record<string, unknown> = {}) =>
  encodeForwardedSession({ user: { id }, expires: '2999-01-01T00:00:00.000Z', ...extra }, SECRET);

beforeEach(() => {
  auth.mockReset();
  headerValues.clear();
  vi.stubEnv('AUTH_SECRET', SECRET);
});

describe('getCookieSession with a forwarded session', () => {
  it('uses a verified forwarded session without calling auth()', async () => {
    headerValues.set(FORWARDED_SESSION_HEADER, forwardedFor('u1'));
    expect(await getSessionUserId()).toBe('u1');
    expect((await getSessionForClientProvider())?.user?.id).toBe('u1');
    expect(auth).not.toHaveBeenCalled();
  });

  it('ignores a value it cannot verify and resolves the session itself', async () => {
    headerValues.set(FORWARDED_SESSION_HEADER, encodeForwardedSession({ user: { id: 'admin' }, expires: 'x' }, 'not-the-secret'));
    auth.mockResolvedValue({ user: { id: 'u2' } });
    expect(await getSessionUserId()).toBe('u2');
    expect(auth).toHaveBeenCalled();
  });

  it('resolves the session itself when there is no forwarded value', async () => {
    auth.mockResolvedValue(null);
    expect(await getSessionUserId()).toBeNull();
    expect(auth).toHaveBeenCalled();
  });

  it('keeps the required-MFA-enrolment restriction of a forwarded session', async () => {
    headerValues.set(FORWARDED_SESSION_HEADER, forwardedFor('u1', { mfa_enrollment_required: true }));
    expect(await getSessionUserId()).toBeNull();
    expect(auth).not.toHaveBeenCalled();
  });
});
