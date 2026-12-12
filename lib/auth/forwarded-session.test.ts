import { describe, expect, it } from 'vitest';
import type { Session } from 'next-auth';
import {
  FORWARDED_SESSION_MAX_AGE_MS,
  decodeForwardedSession,
  encodeForwardedSession,
  forwardingSecret,
} from './forwarded-session';

const SECRET = 'test-secret-0123456789abcdef0123456789abcdef';
const session: Session = {
  user: { id: 'u1', name: 'Alice', email: 'alice@example.com' },
  expires: '2999-01-01T00:00:00.000Z',
  mfa_pending: false,
  mfa_enrollment_required: false,
};

describe('forwarded session', () => {
  it('round-trips a session signed with the same secret', () => {
    const value = encodeForwardedSession(session, SECRET, 1_000);
    expect(decodeForwardedSession(value, SECRET, 1_500)).toEqual(session);
  });

  it('rejects a value signed with another secret', () => {
    const value = encodeForwardedSession(session, 'another-secret', 1_000);
    expect(decodeForwardedSession(value, SECRET, 1_000)).toBeNull();
  });

  it('rejects a tampered payload (a client cannot change the user)', () => {
    const [, sig] = encodeForwardedSession(session, SECRET, 1_000).split('.');
    const forged = Buffer.from(JSON.stringify({ s: { ...session, user: { id: 'admin' } }, t: 1_000 })).toString('base64url');
    expect(decodeForwardedSession(`${forged}.${sig}`, SECRET, 1_000)).toBeNull();
  });

  it('rejects a value older than the limit, or stamped in the future', () => {
    const value = encodeForwardedSession(session, SECRET, 1_000_000);
    expect(decodeForwardedSession(value, SECRET, 1_000_000 + FORWARDED_SESSION_MAX_AGE_MS + 1)).toBeNull();
    expect(decodeForwardedSession(value, SECRET, 1_000_000 - 10_000)).toBeNull();
  });

  it('rejects malformed values and a missing secret', () => {
    for (const bad of [null, undefined, '', 'abc', 'a.b.c', '.sig', `${'x'.repeat(10)}.`]) {
      expect(decodeForwardedSession(bad, SECRET, 0)).toBeNull();
    }
    expect(decodeForwardedSession(encodeForwardedSession(session, SECRET, 0), null, 0)).toBeNull();
  });

  it('keys from AUTH_SECRET and has none without it', () => {
    expect(forwardingSecret({ AUTH_SECRET: SECRET })).toBe(SECRET);
    expect(forwardingSecret({})).toBeNull();
  });
});
