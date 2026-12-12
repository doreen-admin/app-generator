import { createHmac, timingSafeEqual } from 'node:crypto';
import type { Session } from 'next-auth';

/**
 * The session `proxy.ts` already resolved for a request, handed to the render of that same
 * request so `getCookieSession()` (lib/authz.ts) need not resolve it again. Resolving a session
 * runs auth.ts's jwt() callback, whose user + web_session lookup is one DB round trip; without
 * this, every signed-in page and Server Action paid it twice (proxy, then render). See
 * docs/knowledge/authentication.md "One session lookup per request".
 *
 * Trust: the header is a request header the proxy sets, never one the client can supply.
 * - The proxy deletes any incoming copy on every path it matches, before anything reads it.
 * - Paths the proxy does not match (`/api/*` other than `/api/auth/*`) still receive whatever the
 *   client sent, so the value is signed with an HMAC keyed from AUTH_SECRET: a client cannot make
 *   one, and a value that fails verification is ignored (the caller resolves the session itself).
 * - A value is accepted for FORWARDED_SESSION_MAX_AGE_MS only, so one that leaked (it never reaches
 *   the client or a log) could not be used for longer than the request it was made for.
 * - It carries the proxy's answer for this request, which already reflects revocation and the MFA
 *   checks of the jwt() callback; it never extends what a session may do.
 */
export const FORWARDED_SESSION_HEADER = 'x-app-forwarded-session';
export const FORWARDED_SESSION_MAX_AGE_MS = 30_000;
const KEY_CONTEXT = 'app-generator forwarded-session v1';

function signingKey(secret: string): Buffer {
  // A key of its own, derived from AUTH_SECRET, so this MAC can never be confused with an Auth.js token.
  return createHmac('sha256', secret).update(KEY_CONTEXT).digest();
}

function mac(secret: string, payload: string): Buffer {
  return createHmac('sha256', signingKey(secret)).update(payload).digest();
}

/** The current AUTH_SECRET (the first secret while one is being rotated), or null when unset. */
export function forwardingSecret(env: Record<string, string | undefined> = process.env): string | null {
  return env.AUTH_SECRET || null;
}

/** `<base64url payload>.<base64url mac>` for `session`, stamped with `now`. */
export function encodeForwardedSession(session: Session, secret: string, now: number = Date.now()): string {
  const payload = Buffer.from(JSON.stringify({ s: session, t: now })).toString('base64url');
  return `${payload}.${mac(secret, payload).toString('base64url')}`;
}

/**
 * The session in a forwarded header value, or null when the value is missing, malformed, not
 * signed with `secret`, or older than FORWARDED_SESSION_MAX_AGE_MS. Null means "resolve the
 * session yourself", never "signed out".
 */
export function decodeForwardedSession(
  value: string | null | undefined,
  secret: string | null,
  now: number = Date.now(),
): Session | null {
  if (!value || !secret) return null;
  const dot = value.indexOf('.');
  if (dot <= 0 || dot !== value.lastIndexOf('.')) return null;
  const payload = value.slice(0, dot);
  const given = Buffer.from(value.slice(dot + 1), 'base64url');
  const expected = mac(secret, payload);
  if (given.length !== expected.length || !timingSafeEqual(given, expected)) return null;
  try {
    const parsed = JSON.parse(Buffer.from(payload, 'base64url').toString('utf8')) as { s?: unknown; t?: unknown };
    if (typeof parsed.t !== 'number' || !parsed.s || typeof parsed.s !== 'object') return null;
    const age = now - parsed.t;
    if (age < -5_000 || age > FORWARDED_SESSION_MAX_AGE_MS) return null;
    return parsed.s as Session;
  } catch {
    return null;
  }
}
