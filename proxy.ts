import createIntlMiddleware from 'next-intl/middleware';
import { NextResponse, NextRequest, type NextFetchEvent } from 'next/server';
import { auth } from '@/auth';
import { routing } from './i18n/routing';
import { getRateLimiter } from '@/lib/rate-limit';
import { clientIp } from '@/lib/rate-limit/client-ip';
import { safeRedirectPath } from '@/lib/auth/safe-redirect';
import { resolveExternalUrl } from '@/lib/auth/external-url';
import { cspReportOnlyFromEnv, generateNonce, setCspRequestHeaders } from '@/lib/csp';
import { MFA_SETUP_PATH, isPathAllowedWhileEnrollmentRequired } from '@/lib/auth/mfa-required';
import { FORWARDED_SESSION_HEADER, encodeForwardedSession, forwardingSecret } from '@/lib/auth/forwarded-session';

const intlMiddleware = createIntlMiddleware(routing);

const NO_STORE = 'no-store';
// Report-only: the browser reports what the policy would block and blocks nothing.
const CSP_REPORT_ONLY_HEADER = 'Content-Security-Policy-Report-Only';
const CLEAR_SITE_DATA_ON_SIGN_OUT = '"cache", "cookies", "storage"';

// Paths that do not require authentication (matched after stripping locale prefix)
const PUBLIC_PATHS = ['/login', '/register', '/forgot-password', '/reset-password', '/confirm-email', '/cancel-email-change', '/docs', '/legal'];

// Map a request to the rate-limit bucket name. Returns null when the request
// shouldn't be rate-limited (e.g. `/api/auth/session` is hit on every page
// load and rate-limiting it would only hurt legitimate users).
function bucketForAuthRequest(pathname: string, method: string): string | null {
  if (!pathname.startsWith('/api/auth/')) return null;
  // Credentials submit goes through `/api/auth/callback/credentials` as a POST
  // (Auth.js v5 routes the form post through the callback endpoint), so we
  // catch it under the credentials bucket too.
  if (pathname === '/api/auth/callback/credentials' && method === 'POST') {
    return 'auth:signin:credentials';
  }
  if (pathname.startsWith('/api/auth/callback/')) return 'auth:callback';
  if (pathname.startsWith('/api/auth/signin/credentials')) return 'auth:signin:credentials';
  if (pathname.startsWith('/api/auth/signin/')) return 'auth:signin:provider';
  // Anything else under /api/auth — session reads, csrf, providers list — is
  // not abuse-prone, so it's not rate-limited.
  return null;
}

/**
 * Reconstruct an external URL when running behind a reverse proxy (e.g. Cloud
 * Run). Without this, req.nextUrl reflects the internal :8080 address, leaking
 * it into Location headers on redirect. The forwarded and Host headers are
 * client-sendable, so resolveExternalUrl() only believes a host the deployment
 * is configured to serve (see lib/auth/external-url.ts).
 */
function externalOrigin(req: NextRequest) {
  return resolveExternalUrl({
    forwardedHost: req.headers.get('x-forwarded-host'),
    forwardedProto: req.headers.get('x-forwarded-proto'),
    hostHeader: req.headers.get('host'),
    nextUrl: req.nextUrl,
  });
}

function buildExternalUrl(req: NextRequest, targetPath: string): URL {
  const { protocol, host } = externalOrigin(req);
  const url = new URL(req.nextUrl.href);
  url.protocol = protocol + ':';
  url.host = host;
  url.pathname = targetPath;
  return url;
}

/**
 * Normalize Location header in redirect responses from intlMiddleware when
 * the internal port (:8080) has leaked into the URL.
 */
function normalizeIntlRedirect(req: NextRequest, response: NextResponse): NextResponse {
  if (!req.headers.get('x-forwarded-host')) return response;
  const { status } = response;
  if (status < 300 || status >= 400) return response;
  const location = response.headers.get('location');
  if (!location) return response;
  try {
    const { protocol, host } = externalOrigin(req);
    const loc = new URL(location);
    loc.protocol = protocol + ':';
    loc.host = host;
    return NextResponse.redirect(loc.toString(), { status });
  } catch {
    return response;
  }
}

/** Locale prefix, path without it, and whether the path is public (no sign-in needed). */
function classifyPath(pathname: string) {
  // Strip any locale prefix to normalise the path for public-path checks
  const localePrefix = routing.locales.find(
    (l) => pathname === `/${l}` || pathname.startsWith(`/${l}/`)
  );
  const pathnameWithoutLocale = localePrefix
    ? pathname.slice(`/${localePrefix}`.length) || '/'
    : pathname;
  const isPublicPath = PUBLIC_PATHS.some(
    (p) => pathnameWithoutLocale === p || pathnameWithoutLocale.startsWith(`${p}/`)
  );
  return { localePrefix, pathnameWithoutLocale, isPublicPath };
}

/**
 * Per-request nonce for the report-only Content Security Policy. Setting it on the request
 * headers before next-intl runs makes next-intl copy it into the forwarded request headers,
 * where the root layout reads it (and Next.js reads the nonce out of the policy header to
 * stamp its own inline scripts; on Vercel only the `Content-Security-Policy` request header reaches
 * the render, so the policy goes under both names). See docs/knowledge/content-security-policy.md.
 */
function applyCsp(req: NextRequest): string {
  const nonce = generateNonce();
  const csp = cspReportOnlyFromEnv(nonce);
  setCspRequestHeaders(req.headers, nonce, csp);
  return csp;
}

/**
 * The proxy. Only protected pages resolve the session (`authProxy` below): resolving it runs
 * auth.ts's jwt() callback, whose user + web_session lookup is a DB round trip, and nothing
 * here reads it for /api/auth/* (Auth.js resolves it itself where it needs it) or for a
 * public page. See docs/knowledge/authentication.md "One session lookup per request".
 */
export async function proxy(req: NextRequest, event: NextFetchEvent) {
  // Only this proxy may set the forwarded session (lib/auth/forwarded-session.ts): drop any
  // copy the client sent, on every path, before anything can read it.
  req.headers.delete(FORWARDED_SESSION_HEADER);
  const { pathname } = req.nextUrl;

  // Rate-limit auth endpoints before doing anything else. `bucketForAuthRequest`
  // returns null for paths we don't care about (session reads, csrf, providers
  // list) — those fall through with no overhead.
  const bucket = bucketForAuthRequest(pathname, req.method);
  if (bucket) {
    const decision = await getRateLimiter().check(bucket, clientIp(req.headers));
    if (!decision.allowed) {
      return new NextResponse(
        JSON.stringify({ error: 'rate_limited', retryAfter: decision.retryAfterSeconds }),
        {
          status: 429,
          headers: {
            'Content-Type': 'application/json',
            'Retry-After': String(decision.retryAfterSeconds),
            'X-RateLimit-Bucket': bucket,
          },
        },
      );
    }
    // Allowed — let the request continue to the Auth.js handler. No further
    // middleware logic applies to /api/auth paths.
    return NextResponse.next();
  }

  // Non-rate-limited Auth.js endpoints (csrf, session, providers, signout)
  // still flow through this proxy because of the `/api/auth/:path*` matcher,
  // but they must NOT be touched by the i18n middleware below — that path
  // rewrites /api/auth/session to /en/api/auth/session, which 404s, and the
  // next-auth/react client (useSession, signIn) then can't read the session
  // or fetch a CSRF token. Auth.js owns the entire /api/auth/* surface, so
  // hand the request straight to the underlying handler.
  if (pathname.startsWith('/api/auth/')) {
    const response = NextResponse.next();
    // Sign-out: tell the browser to drop what it cached or stored for this
    // origin (ASVS V14.3.1). Auth.js clears the session cookie itself.
    if (pathname === '/api/auth/signout' && req.method === 'POST') {
      response.headers.set('Clear-Site-Data', CLEAR_SITE_DATA_ON_SIGN_OUT);
    }
    return response;
  }

  const { pathnameWithoutLocale, isPublicPath } = classifyPath(pathname);

  // Swagger UI (Issue #768) 404s here in middleware, before Next.js's page
  // router ever matches app/[locale]/swagger/page.tsx, rather than in that
  // page component via next/navigation's notFound(). app/[locale]/loading.tsx
  // gives every [locale] segment a Suspense boundary that starts streaming a
  // 200 response as soon as it's ready — by the time the page component
  // itself runs and calls notFound(), the status line is already committed,
  // so the response body reads "not found" but the actual HTTP status stays
  // 200 (confirmed live: a page-level notFound() here served 200, while a
  // path matching no route at all correctly 404s, because that case is
  // resolved during routing itself, before any rendering starts). Deciding
  // this in middleware puts SWAGGER_UI_ENABLED on the same footing as "no
  // route matched" — a real 404 regardless of auth state, matching
  // TEST_RESET_TOKEN's fail-closed treatment of app/api/test-utils/reset-caches.
  if (
    (pathnameWithoutLocale === '/swagger' || pathnameWithoutLocale.startsWith('/swagger/')) &&
    process.env.SWAGGER_UI_ENABLED !== 'true'
  ) {
    return new NextResponse('Not Found', { status: 404 });
  }

  // Public paths — no auth check needed, so no session lookup either.
  if (isPublicPath) {
    const csp = applyCsp(req);
    // Always run the next-intl middleware (handles locale prefix redirects/rewrites)
    const publicResponse = normalizeIntlRedirect(req, intlMiddleware(req));
    publicResponse.headers.set(CSP_REPORT_ONLY_HEADER, csp);
    return publicResponse;
  }

  // The auth() wrapper passes its second argument through to the handler (next-auth's
  // handleAuth); in a proxy that is the fetch event, which its route-handler typing does not name.
  return authProxy(req, event as unknown as Parameters<typeof authProxy>[1]);
}

// Protected pages. Auth.js v5's `auth()` wraps the handler and exposes `req.auth` (the resolved
// Session, or null). `session.strategy` is pinned to "jwt" for every provider (auth.ts — see
// docs/knowledge/authentication.md "Session strategy"), but resolving it still runs auth.ts's
// jwt() callback, which reads the user and web_session rows (revocation, MFA drift) — one DB
// round trip, made here once per request and handed on to the render.
const authProxy = auth(async (req) => {
  const { pathname } = req.nextUrl;
  const { localePrefix, pathnameWithoutLocale } = classifyPath(pathname);
  const csp = applyCsp(req);

  // Hand this request's session to the render (lib/auth/forwarded-session.ts) so getCookieSession()
  // does not run the same lookup again. Set before next-intl runs, which copies the request headers
  // into the ones the render receives (as for the CSP nonce above).
  const secret = forwardingSecret();
  if (req.auth && secret) {
    req.headers.set(FORWARDED_SESSION_HEADER, encodeForwardedSession(req.auth, secret));
  }

  // Always run the next-intl middleware (handles locale prefix redirects/rewrites)
  const intlResponse = intlMiddleware(req);

  // Protected paths — require a valid session (DB-backed for OAuth, JWT
  // for credentials, both resolved by the auth() wrapper).
  if (!req.auth) {
    const locale = localePrefix ?? routing.defaultLocale;
    const loginUrl = buildExternalUrl(req, `/${locale}/login`);
    // buildExternalUrl clones req.nextUrl.href wholesale and only overrides
    // pathname, so it carries over the *original* page's query string (e.g.
    // "?tab=2") onto the /login URL. Clear it before adding our own param —
    // that string belongs on the redirect target, not on /login itself.
    loginUrl.search = '';
    // Carry the originally-requested path so the login page can send the
    // user back where they were headed. This value always originates from
    // our own req.nextUrl (never attacker input) so it's inherently safe to
    // write here — safeRedirectPath is still run for defense in depth and
    // because it's the single source of truth the login page also uses to
    // validate this same query param when reading it back.
    const returnTo = safeRedirectPath(pathname + req.nextUrl.search);
    if (returnTo && returnTo !== `/${locale}/login`) {
      loginUrl.searchParams.set('redirect', returnTo);
    }
    return NextResponse.redirect(loginUrl);
  }

  // MFA challenge gate (cmd_527). auth.ts's jwt() callback sets
  // `mfa_pending` when the first factor succeeded (OAuth sign-in for an
  // mfa_enabled user, or a version-bump detected on an existing session)
  // but the second factor hasn't been verified yet. Every protected route
  // redirects to /mfa-challenge until that flag clears — except
  // /mfa-challenge itself, to avoid a redirect loop. Unlike PUBLIC_PATHS,
  // this still requires `req.auth` above: an unauthenticated visitor can't
  // reach /mfa-challenge at all, only a user with a pending session can.
  const isMfaChallengePath =
    pathnameWithoutLocale === '/mfa-challenge' || pathnameWithoutLocale.startsWith('/mfa-challenge/');
  if (req.auth.mfa_pending && !isMfaChallengePath) {
    const locale = localePrefix ?? routing.defaultLocale;
    const url = buildExternalUrl(req, `/${locale}/mfa-challenge`);
    url.searchParams.set('callbackUrl', pathname);
    return NextResponse.redirect(url);
  }

  // Required MFA enrolment (Issue #1281, MFA_REQUIRED_ROLES). A user whose
  // role requires MFA and who has not enrolled may only use the MFA settings
  // page (its Server Actions post to the same path). getSessionUserId() also
  // answers null for this session, so a Server Action invoked from elsewhere or
  // a cookie-authenticated API route does not act for the user either.
  if (req.auth.mfa_enrollment_required && !isPathAllowedWhileEnrollmentRequired(pathnameWithoutLocale)) {
    const locale = localePrefix ?? routing.defaultLocale;
    return NextResponse.redirect(buildExternalUrl(req, `/${locale}${MFA_SETUP_PATH}`));
  }

  // Everything past this point is for a signed-in user: keep it out of
  // browser and shared caches (ASVS V14.3.2).
  const response = normalizeIntlRedirect(req, intlResponse);
  response.headers.set('Cache-Control', NO_STORE);
  response.headers.set(CSP_REPORT_ONLY_HEADER, csp);
  return response;
});

export const config = {
  // Match all pathnames except Next.js internals and static files, plus
  // /api/auth/* explicitly (we exclude the rest of /api). Two matchers are
  // used: the first covers app routes, the second pulls auth API routes
  // through the proxy so they can be rate-limited.
  matcher: [
    '/((?!api|_next|_vercel|.*\\..*).*)',
    '/api/auth/:path*',
  ],
};
// Next.js 16 proxies always run on the Node.js runtime, so Prisma (needed
// for database-strategy session resolution via auth()) works here without
// extra config.
