# SSO Authentication

The generated app supports SSO sign-in alongside email/password credentials.
Today only Google is wired up; the layering is designed so adding GitHub /
Microsoft / generic OIDC is a small, contained change.

The auth stack is **Auth.js v5** (`next-auth@5.0.0-beta`) on top of
`@auth/prisma-adapter`. `session.strategy = "jwt"` is pinned globally
— Auth.js v5's mixed-strategy story doesn't survive runtime when both
Credentials and OAuth are configured (see "Session strategy" below).
The adapter still writes `User` / `Account` rows on OAuth sign-in for
identity stability, just not `Session` rows; server-side revocation uses the
app's own `web_session` rows instead (see "Server-side session revocation"). MFA / TOTP is shipped for
both the credentials provider and the OAuth path (opt-in per user, see
`lib/mfa/` and "MFA on the OAuth path" below); admin-mandated MFA is
not in scope for this iteration.

---

## Architecture at a glance

```
┌──────────────────────────────┐
│ lib/site-config.ts           │  siteConfig.auth.providers   — UI gate
│   auth.providers:            │  siteConfig.auth.allowedDomains
│     ['credentials','google'] │     (optional domain restriction for OAuth)
└──────────────┬───────────────┘
               │
               ▼
┌──────────────────────────────┐
│ auth.ts                      │  buildProviders()         — server gate
│   if siteConfig allows       │  buildAdapter() wraps
│   && env vars present        │     PrismaAdapter(prisma) — overrides
│     → register provider      │     createUser to fill domain-required
│                              │     fields (name, creator_id, updater_id,
│                              │     tenant_id); drops the OAuth `image`
│                              │  session.strategy: 'jwt' (pinned)
│                              │  exports { handlers, auth, signIn, signOut }
└──────────────┬───────────────┘
               │
               ▼
┌──────────────────────────────┐
│ Auth.js v5                   │  Adapter writes the `user` row directly
│   - OAuth via adapter        │     on first OAuth sign-in, plus an
│     (JWT cookie)             │     `Account` row recording (provider,
│   - Credentials direct       │     providerAccountId). `Session` table
│     (JWT cookie)             │     stays empty under JWT strategy.
│                              │  Credentials never touches the adapter
│                              │  — authorize() returns a user object,
│                              │  Auth.js mints the JWT.
└──────────────────────────────┘
```

PrismaAdapter expects to read/write `prisma.user`, `prisma.account`,
`prisma.session`, `prisma.verificationToken`. The schema's domain `user`
table satisfies the first one — Prisma derives the client name by
lower-casing the model name, so `model user` exposes `prisma.user` exactly
as the adapter requires. The other three are PascalCase NextAuth-only
tables at the bottom of `prisma/schema.prisma`, a deliberate exception to
the snake_case convention. `Account` is populated on every OAuth sign-in;
`Session` is **unused today** (we run on `session.strategy = "jwt"` —
see "Session strategy" below); `VerificationToken` holds the sign-up and
password-reset and email-change link tokens (hashed), see "Self-registration", "Password reset" and "Changing the email address".

Two gates have to agree before a provider button works:

1. **UI gate** — `siteConfig.auth.providers` in `lib/site-config.ts`.
   The login page only renders buttons for providers listed here.
2. **Server gate** — required env vars (e.g. `GOOGLE_CLIENT_ID` and
   `GOOGLE_CLIENT_SECRET` for Google). `auth.ts` skips registering the
   provider if either is missing, so the OAuth callback URL would 404
   even if a button somehow leaked through.

If a provider is listed in `siteConfig` but its env vars aren't set,
clicking the button reaches `/api/auth/signin/google` with no `google`
provider registered — Auth.js returns an error. Keep the two in sync, or
use a deployment check that asserts both are present together.

---

## Web session lifetime and concurrent sessions

`auth.ts` passes `maxAge` and `updateAge` from `lib/session-policy.ts` to Auth.js:

| Variable | Default | Meaning |
|----------|---------|---------|
| `SESSION_MAX_AGE_SECONDS` | `2592000` (30 days) | Inactivity lifetime. The cookie expires this long after its last refresh. |
| `SESSION_UPDATE_AGE_SECONDS` | `86400` (1 day) | An active session re-issues the cookie at most this often. Capped at the max age. |
| `SESSION_ABSOLUTE_MAX_AGE_SECONDS` | unset (no absolute limit) | Upper bound on a session, counted from sign-in however active the user is. |

An unset, empty, non-numeric or non-positive value falls back to the default, so a typo cannot switch the expiry off.
Because an active session keeps refreshing its cookie, `SESSION_MAX_AGE_SECONDS` acts as an inactivity timeout; a
session that is used daily does not end on its own unless the absolute lifetime is set. There is no variable named `JWT_MAX_AGE`.

**Absolute lifetime.** `jwt()` in `auth.ts` stamps `session_started_at` (Unix seconds) into the token at sign-in, and every
later session read compares it with `SESSION_ABSOLUTE_MAX_AGE_SECONDS`. Once the session is that old, `jwt()` returns `null`
and Auth.js clears the cookie, so the user signs in again. The setting is off by default, so existing deployments behave as
before. An empty, non-numeric or non-positive value also means off (unlike the other two variables, which fall back to a
default). With a limit set, a token that has no `session_started_at` (issued before the setting existed) is treated as
expired, so turning the limit on signs everyone out once; trusting such a token would let it outlive the limit. The limit
applies to the web (Auth.js) session only; mobile access and refresh tokens have their own lifetimes.

Not implemented today, and tracked in Issue #1284:

- **Concurrent-session policy.** Each web session has a `web_session` row (see "Server-side session revocation"
  below), so the simultaneous sessions of a user can be counted, but nothing caps their number yet.
- **Identity-provider session.** Signing out of the app ends the app cookie only. A Google session stays signed in at
  Google, and the app does not read or end it. The app session (relying party) and the provider session are independent.

## Session strategy — pinned to JWT (and why)

`auth.ts` sets `session: { strategy: "jwt" }` for the whole deployment.
That looks like a regression from the "mixed-strategy" claim earlier
v5-migration drafts made — it isn't. Here's the trap:

- Auth.js v5's config-time assert (`@auth/core/lib/utils/assert.js`)
  only rejects `strategy: "database"` when **only** the Credentials
  provider is configured. With Credentials + Google together, the
  config validates fine.
- At runtime, however, a credentials sign-in **always** sets a JWT
  cookie (`authjs.session-token`) regardless of the configured
  strategy. There is no Auth.js code path that creates a `Session`
  row from `authorize()`'s return value.
- The session resolver (`/api/auth/session`, `auth()`) running in
  database mode then tries to look up that cookie value in the
  `Session` table, finds nothing, and returns `null`.

Net result of `session.strategy = "database"` with Credentials +
Google: the user "logs in" (HTTP 302 to `/`, cookie set), but every
subsequent request resolves to an anonymous session — `useSession()`
sees `null`, the proxy redirects to `/login`, and the user appears
stuck on the login screen. Cypress UI tests catch this immediately:
`cy.contains('Sign Out').should('be.visible')` times out.

Pinning JWT for everyone is the trade-off. OAuth users no longer get
server-side revocation via row delete — both flows ride a signed
cookie. The adapter still writes `User` and `Account` rows on OAuth
sign-in (identity stability via `providerAccountId`, refresh tokens at
rest, headroom for a future Auth.js release that fixes the mixed-mode
gap). Only the **Session row stays empty**.

Two paths to recover server-side revocation when needed:

1. **Drop Credentials entirely.** SSO-only deployment, flip
   `session.strategy = "database"`, full revocation by
   `DELETE FROM Session`. Already correct config-wise — Auth.js v5
   only asserts when *only* Credentials is configured.
2. **Custom session shim.** In `authorize()` (or a follow-up
   callback), call `adapter.createSession(...)` to write a Session
   row keyed by a server-generated token, and bind that token to the
   cookie instead of the default JWT. Several open issues on the
   Auth.js repo trail this pattern; brittle and not officially
   supported.

Neither path is taken. Server-side revocation is delivered for both
providers by the `web_session` record described next, on top of the JWT.

### Server-side session revocation (`web_session`)

Issue #1127. The web session is still the signed JWT cookie, but every
sign-in (credentials, Google, any provider) also writes a `web_session` row
(`prisma/schema.prisma`; `id`, `user_id`, `expires_at`, `created_at`, no
device or address data) and `jwt()` stamps its id into the token as `sid`.
On every later session read `jwt()` loads the row **in the user lookup it
already makes** (`prisma.user.findUnique` with
`relationLoadStrategy: "join"` and `web_sessions: { where: { id: sid } }`;
the `relationJoins` preview feature turns this into one SQL statement with
a lateral join), so the check adds no database round trip. When the row is
missing, `jwt()` returns `null` and Auth.js clears the cookie: the request
is unauthenticated.

| To end | Call (`lib/auth/web-session.ts`) |
|--------|-----------------------------------|
| one session | `revokeWebSession(sessionId)` |
| every session of a user | `revokeUserWebSessions(userId)` |
| every session but the current one | `revokeUserWebSessions(userId, { exceptSessionId })` |

Wired in today: **sign-out** (`events.signOut` deletes the session's row, so
a copy of the cookie taken before sign-out stops working), **password
reset** (`/api/auth/password-reset/complete` deletes every row of the user in
its transaction) and **a changed password, email address or MFA state**,
which ends every other session of the user (see "Ending the other sessions on
a credential change" below). An erased user's sessions already end through
`anonymized_at`. Not wired in yet: an administrator "end this user's sessions"
action and a list of a user's own web sessions; they can call the functions
above.

### Ending the other sessions on a credential change

A session opened by someone who knew the old password, controlled the old
address or got past the old second factor must not outlive the change. So
when the **password**, the **email address** or the **MFA state** changes,
every web session (`web_session` rows) and every mobile session
(`mobile_session.revoked_at`) of the user ends, except the one that made the
change:

| Change | Where | Kept |
|--------|-------|------|
| Password (settings screen, `PUT /api/setting/:id`, `PUT /api/setting/bulk`) | `confirmCredentialChange()` once every check passed | the web session (settings screen) or the mobile session (mobile token) that sent it; none for an API key |
| Email address, verification off | `confirmCredentialChange()` | as above |
| Email address, verification on | `completeEmailChange()` when the link is used, in its transaction (not on the request: nothing changed yet) | the browser that used the link, when it is signed in as the user |
| MFA turned off (`PUT /api/setting/:id`, `PUT /api/setting/bulk`, `/setting/mfa`) or on (`/setting/mfa`) | `confirmCredentialChange()`, `disableMfaAction()`, `completeEnrollmentAction()` | the session that made the change |

`lib/auth/end-sessions.ts` `endSessionsAfterChange()` does it and audits
`auth:sessions.endOthers` with the number of web and mobile sessions ended
(no address or device data). `lib/auth/current-session.ts`
`currentSessionRef()` finds the session to keep: the `sid` of the Auth.js
session cookie, decoded on the server with the same secret(s)
(`lib/auth/session-secrets.ts`, also used by `auth.ts`) and cookie name
(`__Host-` when configured, else the Auth.js `__Secure-`/plain names), and
the `session_id` of a mobile access token. The session object given to the
browser does not carry `sid`. A cookie of another user, a forged or
unreadable cookie, or a call outside a request keeps nothing, so every
session ends: the safe direction. `endOtherSessions()` in
`lib/auth/web-session.ts` is the database step.

The settings `PUT` ends the sessions before the service writes the record (the
confirmation runs first, the write last): a save that the service then
refuses for another reason has already ended them. Ending sessions early is
the safe side of that trade. A mobile access token stays valid for the rest of
its ~15-minute lifetime after its session is revoked (see `lib/mobile-auth.ts`);
its refresh token stops working at once.

Row lifetime. `expires_at` only decides when an unused row may be deleted;
the cookie's expiry (`SESSION_MAX_AGE_SECONDS`) and the absolute lifetime
still end the session. A row is written to outlive the cookie by one refresh
interval (`maxAge + updateAge`) and pushed forward once less than `maxAge` is
left, which an active session reaches at most once per
`SESSION_UPDATE_AGE_SECONDS` (default once a day): that `UPDATE` and the
`INSERT` at sign-in are the only writes. A sign-in deletes that user's
expired rows; `purgeExpiredWebSessions()` deletes everyone's (`npm run db:purge-expired`
runs it; schedule that if many users stop signing in).

A token without `sid` (issued before this release) is treated as no session,
so every user signs in again once after the upgrade. The `trigger: "update"`
call that completes the MFA challenge goes through the same check, so it
cannot revive a revoked session.

Cost: the revocation check adds no query to a session read; the user lookup
`jwt()` already made carries it (`auth.web-session.test.ts` asserts the query
shape and that no other call is made when no extension is due).

`AUTH_SECRET` is required and must be distinct per environment — the
test env has a generated 64-char hex; production must set its own.
Auth.js v5 also reads `NEXTAUTH_SECRET` and `NEXTAUTH_URL` as aliases
for `AUTH_SECRET` / `AUTH_URL` for backward compat; we use `AUTH_SECRET`
plus `NEXTAUTH_URL` (the latter is retained for the Google redirect-URI
documentation since Google Cloud Console UIs and the `.env.example`
both spell it that way).

---

## Google — turning it on

1. Create credentials at the [Google Cloud Console](https://console.cloud.google.com/apis/credentials).
   Add `${NEXTAUTH_URL}/api/auth/callback/google` (e.g.
   `http://localhost:3000/api/auth/callback/google` in dev) to the
   authorized redirect URIs.
2. Set env vars (see `.env.example`):
   ```bash
   GOOGLE_CLIENT_ID="..."
   GOOGLE_CLIENT_SECRET="..."
   ```
3. Make sure `'google'` is in `siteConfig.auth.providers`. It is by default.
4. Restart the dev server.

To **disable** Google without unsetting the env vars (e.g. on a tenant
that shouldn't see the button), remove `'google'` from
`siteConfig.auth.providers`. Note that this also flips `session.strategy`
back to `"jwt"` if Google is the only OAuth provider — existing OAuth
`Session` rows become orphans and the cookie can't be used to recover a
session.

To **ship an SSO-only deployment**, remove `'credentials'` from
`siteConfig.auth.providers`. The email/password form, `Register` link, and
credentials `authorize()` are all gated on that entry. The `Register`
route still exists code-wise but is unreachable from the login UI.

---

## First-time SSO sign-in (auto-provisioning)

On the first Google sign-in for a given email:

1. `signIn()` callback runs **before** the adapter writes anything.
   It enforces:
   - `profile.email_verified !== false` (Google sets this for all
     completed accounts; an explicit `false` is rejected).
   - `siteConfig.auth.allowedDomains` — if non-empty, a Google sign-in
     must carry an `hd` (hosted domain) claim on the list
     (case-insensitive); a personal Google account has no `hd` and is
     rejected, whatever its email address looks like. Other providers
     are matched on the email's `@domain`. Empty list = allow all.
     Set it without editing `lib/site-config.ts` through
     `AUTH_ALLOWED_DOMAINS` (comma-separated, e.g. `example.com,example.co.jp`):
     a set variable replaces the list written in the file, unset or blank
     keeps it. It is read at server start, so a change needs a restart
     (a redeploy on Vercel), not a rebuild (`domainListFromEnv()` in
     `lib/site-config.ts`).
   - The **credentials↔OAuth collision rule**: if a `user` row already
     exists for this email with `password !== null`, that account was
     created via `/register`. SSO sign-in is rejected with reason
     `email_in_use_by_credentials`. Without this guard, the adapter
     would attempt to create a new `user` row and hit the
     `@unique(email)` constraint — same outcome, less explicit. Admin
     reconciliation step: pre-populate a matching `Account` row to link
     the existing user to the OAuth identity.
   - **Google is identified by `sub`, not by email.** The Google provider
     does not set `allowDangerousEmailAccountLinking`. A sign-in whose
     `sub` has no `Account` row yet, from a browser with no session, is
     refused with `OAuthAccountNotLinked` when a `user` row with the same
     email exists (for example a user created by an admin or an import
     who never signed in with Google), so a person who re-created a
     Google account under an old address cannot inherit that row's roles
     and data. The login page then tells the person to sign in with the
     existing account and connect Google from `/setting/accounts`.
     Linking from a signed-in session still works: @auth/core links the
     new `Account` row to the session's user, and the `signIn()` callback
     requires the Google email to equal that user's email
     (`lib/auth/google-account-linking.test.ts`).
2. If `signIn()` returns true, `buildAdapter().createUser()` (our
   wrapper around `PrismaAdapter`) inserts the `user` row with:
   pre-generated cuid, `email`, `name = profile.name ?? email`,
   `emailVerified`, self-referencing `creator_id` / `updater_id`
   matching the new id, and `tenant_id` bound to the default tenant.
   The OAuth provider's `image` (avatar URL) is deliberately **not**
   written — intake of an OAuth profile image is intentionally out of
   scope (`lib/auth/create-user.ts`). The wrapper exists because the
   default `PrismaAdapter` only writes the NextAuth-shape fields, but
   our `user` table requires non-null `name` plus the audit-bootstrap
   pattern shared with `/api/auth/register`. Note: v5 passes
   `createUser` a full `AdapterUser` with a pre-generated id; we
   replace it with `createId()` to keep the cuid2 convention. The
   returned id is what the adapter then uses for the subsequent
   `Account` and `Session` row inserts, so the FKs stay correct.
3. The adapter then writes the `Account` row recording
   `(provider, providerAccountId, refresh_token, access_token, …)` and
   the `Session` row that backs the user's session cookie.
4. `events.signIn` fires, emitting a structured `[auth:signIn]` JSON
   line with `isNewUser: true` (it's `null` for credentials sign-ins
   because credentials never goes through the adapter).

No role is assigned. An admin grants roles after the user appears in
the `user` table. This is intentional — auto-granting roles via SSO is
the kind of decision that should be explicit per deployment.

### Returning OAuth sign-in

The adapter finds the existing `Account` row by
`(provider, providerAccountId)`, reads its `userId`, and reuses the
same `user` row. A fresh `Session` row is written for the new
sign-in's cookie. `signIn()` runs but doesn't trip the collision rule
because the matching `user` row was created via SSO
(`password === null`). No `createUser` is called on the adapter.

This is the **identity-stability win** of the adapter: if a Google
user changes their primary email, the `providerAccountId` is the same
so they stay the same `user` row. (The previous, pre-adapter
implementation matched by email, so the same event would have created
a brand-new domain user.)

---

## MFA on the OAuth path

MFA applies to **every interactive login provider**, not just
Credentials. This wasn't always true: through S7, `mfa_enabled` was
only checked inside `CredentialsProvider.authorize()` (auth.ts). An
SSO-provisioned user (`password === null`, so the credentials↔OAuth
collision guard in `signIn()` never fires for them — see "First-time
SSO sign-in" above) with MFA enabled could sign in via Google and land
in a fully authenticated session with the second factor never checked.
Fixed in S8.

**Mechanism — `mfa_pending` on the JWT, enforced by `proxy.ts`:**

```
OAuth sign-in completes
  → jwt() callback: account.provider !== "credentials" && user.mfa_enabled
    → token.mfa_pending = true
  → session() callback exposes session.mfa_pending

proxy.ts, every request
  → req.auth.mfa_pending && path !== /mfa-challenge
    → redirect to /mfa-challenge?callbackUrl=<original path>

/mfa-challenge (app/[locale]/mfa-challenge/)
  → user submits a TOTP or recovery code (verifyMfaCode() — same
    TOTP→recovery fallback the credentials path uses)
  → on success: unstable_update({ mfa_pending: false })
  → jwt() callback (trigger: "update") clears the flag
  → full page navigation (window.location, not the client router — see
    the page's handleSubmit comment) to the original destination
```

Credentials sign-in does **not** set `mfa_pending`: `authorize()`
already requires a valid code before a JWT is ever minted, so there's
nothing left to challenge.

**Session-persistence gap — `mfa_token_version`:** enabling MFA does
not, by itself, revoke an already-active JWT (JWT strategy has no
server-side session table to delete a row from). Without a fix, a user
with a long-lived session could enable MFA and still ride the
pre-existing cookie unchallenged until the session expires
(`SESSION_MAX_AGE_SECONDS`, default 30 days) — for either provider, not just OAuth. `user.mfa_token_version`
(`Int @default(0)`) closes this: `completeEnrollment()`
(`lib/mfa/enrollment.ts`) increments it when MFA is enabled; the
`jwt()` callback snapshots the version into the token at sign-in and
re-compares it against the DB on **every** subsequent session read (the
`account`-less branch — see auth.ts). A mismatch re-arms `mfa_pending`
immediately instead of waiting for the token to expire.

**Cost/trade-off**: the version re-check is one indexed primary-key
lookup on every authenticated request (not just MFA-enabled users,
since there's no cheaper way to know a user *doesn't* have MFA without
asking the DB) — the same cost class as the authz permission cache this
app already pays for (`lib/authz.ts`), but without that cache's TTL:
correctness here means checking on every request, not a stale window.
Acceptable for a generated-app baseline; revisit with caching (careful —
caching would reintroduce the exact revocation delay this field exists
to close) if it shows up in profiling for a specific deployment.

**Recovery code generation:** `lib/mfa/recovery.ts` draws each of the eight
8-character codes from a 31-character look-alike-free alphabet with
`crypto.randomInt`, which rejection-samples internally, so every character is
equally likely. Codes are shown as `abcd-efgh` and stored bcrypt-hashed.

**Recovery code strength and the compensating controls (Issue #1292):** a code is 8 characters from a
31-character alphabet, so one code carries 31^8 (about 8.5 x 10^11, roughly 40 bits) of entropy. That is below the
128 bits ASVS 5.0 V11.5.1 asks of a random secret, and the codes were deliberately kept short enough to be typed
from a printout. The app instead limits what an attacker can do with a guess:

- **A recovery code is never the only credential.** It is accepted by the MFA challenge (after the first factor
  succeeded), by the credentials sign-in step that follows a correct password, and by the mobile token route after a
  correct password. Guessing one therefore needs the user's password or a stolen first-factor session.
- **Guesses are rate limited per user.** Every attempt, whether it presents a TOTP code or a recovery code, spends one
  attempt from the per-user `auth:mfa:challenge` bucket (10 attempts per 5 minutes, `lib/rate-limit/index.ts`),
  and the check runs before the code is evaluated (see "Rate limiting the challenge itself" below). That caps one
  user at 2,880 guesses a day. With 8 valid codes among 8.5 x 10^11 possibilities, each guess succeeds with a
  probability of about 10^-11, so reaching even odds takes about 7 x 10^10 guesses, which is more than 70,000 years at
  the cap. With Redis unset or unreachable the bucket is kept per instance in memory, so the cap multiplies by the
  number of instances, not by orders of magnitude.
- **A code works once.** A used code is stamped with a conditional write and is never accepted again, and a
  successful guess spends one of the eight codes, not a reusable credential.
- **Stored codes are hashed.** A database read yields bcrypt hashes (cost 10, per-hash salt), not codes. An attacker
  who holds the hashes can test guesses offline without the rate limit; at 31^8 possibilities per hash that is the
  residual risk this section accepts. Raising the code length or the bcrypt cost is the way to reduce it, and either
  change makes existing codes unusable or slower to verify, so it is not done here.

These controls make online guessing impractical; they do not make the codes as strong as a 128-bit secret, and
the ASVS coverage row for V11.5.1 says so.

**One-time use of codes:** `verifyMfaCode()` keeps the last accepted TOTP time step in
`user.mfa_last_totp_step` and refuses a code from that step or an earlier one, so a code cannot be replayed
inside its validity window. The step is claimed with a conditional `updateMany`, so two concurrent requests
presenting the same code cannot both succeed. A recovery code is stamped used with a conditional `updateMany`
(only while `used_at` is still null), so it also works once. Tests: `lib/mfa/verify.test.ts`,
`lib/mfa/totp.test.ts`.

**Confirming a password change or an MFA disable over REST (Issue #1188):**
the account settings page asks for the current password before it accepts a new
one and for a TOTP or recovery code before it turns MFA off. On an account with
MFA on, a password or email address change also needs a TOTP or recovery code
(`mfa_code`), on every path below and on the settings screen. The REST update
routes of the self-only account view (`PUT /api/setting/:id` and
`PUT /api/setting/bulk`, generated for a self-only view of the `user` model that
has both `password` and `mfa_enabled`) ask for the same proof through
`confirmCredentialChange()` (`lib/auth/credential-confirmation.ts`), so an API
key or a mobile token alone cannot change either:

- A non-empty `password` needs `current_password` (HTTP 400 when missing, 403
  when wrong or when the account has no password). The new password is sent in
  plain text and stored as a bcrypt hash. Wrong attempts spend the
  `auth:password:confirm` bucket (10 per user per 5 minutes, keyed by user id
  like `auth:mfa:challenge`); a spent budget answers `429` with `Retry-After`.
- The settings screen asks for it as well: its edit form has one "Current
  password" field posted as `current_password` (the change-password block holds
  only "New Password" and "Confirm New Password"; it hands the new password to
  the form once the two agree and shows a message while they differ), and the generated Server Action
  (`upsertSetting`) calls the same `confirmCredentialChange()` after the
  permission check and before the write. The form posts the new password in
  plain text and the action stores only the hash that function returns; a value
  that did not pass the check is never written. A refusal comes back as a
  `VALIDATION` failure on the `current_password` field with the message keys
  `Errors.currentPasswordRequired`, `Errors.currentPasswordIncorrect` or
  `Errors.currentPasswordRateLimited`, not as a thrown error.
- A changed email address needs the current password too, on the REST routes
  and in the settings Server Action: the submitted address is compared with the
  stored one ignoring case and surrounding spaces, and a different address is
  handled like a password change (HTTP 400 without `current_password`, 403 when
  wrong, 429 when the budget is spent). Sending the stored address back
  unchanged asks for nothing. The stored password hash stays as it is.
- `mfa_enabled: false` on an account that has MFA on needs `mfa_code`, a current
  TOTP or recovery code (HTTP 400 when missing, 403 when invalid). It runs
  `disableMfa()`, so the secret and the recovery codes are cleared exactly as on
  the settings page, and shares the `auth:mfa:challenge` budget.
- **With MFA on, a password or email change needs `mfa_code` too**, checked after
  the current password (so a wrong password answers 403 before any code is
  spent): HTTP 400 when missing, 403 when invalid, 429 when the
  `auth:mfa:challenge` budget is spent. A code is single use (the last accepted
  TOTP step, or the recovery code, is consumed); when the same request also turns
  MFA off, `disableMfa()` checks the code once for both. The settings screen shows
  an "Authentication code" field (`mfa_code`) when the stored account has MFA on;
  the Server Action maps each refusal to a `VALIDATION` failure on its field
  through `credentialActionFailure()` (`current_password` with
  `Errors.currentPassword*`, `mfa_code` with `Errors.mfaCodeRequired` /
  `Errors.mfaCodeIncorrect` / `Errors.mfaCodeRateLimited`, `password` with
  `Errors.passwordTooWeak`). The refusals are `CredentialConfirmationError`, an
  `ApiError` that names the field, so the REST answers are unchanged.
- `mfa_enabled: true` on an account that has MFA off answers 400: MFA is turned
  on only through the enrollment flow on the settings page.
- Omitting `password`, sending it empty, omitting `mfa_enabled` or repeating the
  stored value needs no confirmation.

**Rate limiting the challenge itself (Issue #588):** `proxy.ts`'s
rate-limit matcher only covers `/api/auth/*` — `/mfa-challenge` is a
normal page route whose Server Action (`completeMfaChallenge`,
`app/[locale]/mfa-challenge/actions.ts`) sat entirely outside it, so an
attacker holding a stolen first-factor session could brute-force the
TOTP/recovery code with no rate limit at all. `completeMfaChallenge` now
spends a dedicated `auth:mfa:challenge` bucket (`lib/rate-limit/index.ts`,
10 attempts / 5 min) through `verifyMfaCode`. Unlike every other
bucket in that module, it's keyed by the session's **user id**, not IP:
the attacker in this scenario already holds a valid session (so IP
rotation is trivial) but can't change which user id that session belongs
to. The bucket is enforced inside `verifyMfaCode` itself
(`lib/mfa/verify.ts`), so every caller shares one per-user budget: the
credentials sign-in, the challenge action, the mobile token route
(`POST /api/mobile/auth/token`), and the enrollment helpers. Once the budget
is spent `verifyMfaCode` throws `MfaRateLimitedError` (`lib/mfa/errors.ts`)
before evaluating the code, so no guess is spent against the DB while
blocked. The challenge action maps it to `{ ok: false, error: 'RATE_LIMITED',
retryAfterSeconds }`, the mobile token route to `429` with `Retry-After`, and
credentials sign-in reports it as an invalid code.

**Client address for rate-limit keys.** The per-IP buckets (`auth:*` in
`proxy.ts`, `auth:register`, `mobile:auth:token`) key on `clientIp()`
(`lib/rate-limit/client-ip.ts`). `X-Forwarded-For` is a list that each proxy
appends to, so its left-most entries are whatever the client sent. `clientIp()`
therefore takes the entry `TRUSTED_PROXY_HOPS` positions from the right
(default `1`: the platform edge, which appends the peer address it saw).
Set `TRUSTED_PROXY_HOPS=2` when a further trusted proxy (for example an
external load balancer) sits in front of the platform edge. A platform that
overwrites the header yields a single entry, which is returned as is. When
the list is shorter than the hop count the left-most entry is used.
`X-Real-IP` is consulted only when `X-Forwarded-For` is absent.

**Account lockout (Issue #1125).** Password sign-in counts failures in two
tiers, both in the rate-limit store and both counting failures only:

| Tier | Bucket | Key | Default | Override |
|------|--------|-----|---------|----------|
| 1 | `auth:account:lockout` | SHA-256 of the lower-cased email and the client address | 10 failures / 15 min | `RATE_LIMIT_ACCOUNT_LOCKOUT_LIMIT` |
| 2 | `auth:account:lockout:email` | SHA-256 of the lower-cased email | 100 failures / 15 min | `RATE_LIMIT_ACCOUNT_LOCKOUT_EMAIL_LIMIT` |

Tier 1 locks one email from one address, so failures sent from elsewhere never
lock the owner's own address. Tier 2 counts the email across every address and
stops guessing that is spread over many of them; 100 failures per 15 minutes is
the ceiling NIST SP 800-63B (section 5.2.2) allows for memorized secrets. The
client address comes from `clientIp()` in `lib/rate-limit/client-ip.ts`, the
function `proxy.ts` uses for the per-IP limits, so the left-most (client
controlled) `X-Forwarded-For` entries never choose the tier-1 key; it inherits
the `TRUSTED_PROXY_HOPS` requirement above. If a deployment does trust a
client-set address, every request gets a fresh tier-1 key and only tier 2 stops
the guessing.

Keys are derived from the submitted email whether or not an account exists, so
a lock reveals nothing about which emails are registered. While either tier is
spent the web credentials sign-in refuses every password with the usual
"Invalid credentials", after the same password comparison a wrong password gets,
and the mobile token route answers `429` with `Retry-After`. A tier lifts when
its oldest counted failure leaves the window. A successful sign-in resets both
counts for that email (tier 1 for the signing-in address, and tier 2): a correct
password ends the guessing the counters measure, and keeping the tier-2 count
would let mistypes spread over the owner's devices lock the owner out later in
the same window. The attempt that locks a tier records an `auth:account.locked` audit event
(metadata `tier`: `email_and_address` or `email`). Both paths go through
`lib/auth/account-lockout.ts`. The state is shared across instances only when
`REDIS_URL` is set.

Known limits:

- Users behind one shared address (an office NAT, a mobile carrier gateway)
  share the tier-1 counter for an email, so they can lock one another out of
  that email from that address.
- Anyone who can send failures from many addresses can spend tier 2 and keep an
  account from signing in by password until the window passes (about 100
  requests, each from an address that stays under 10 failures).
- An administrator cannot unlock an account early: no state is stored in the
  database, and there is no unlock link or reset flow.

**Trusted proxy rule per platform.** The rule is a deployment contract: set
`TRUSTED_PROXY_HOPS` to the number of proxies you operate between the internet
and the app, and make sure nothing else can reach the app directly (a direct
connection lets a caller send any `X-Forwarded-For`).

| Deployment | What the platform does to `X-Forwarded-For` | `TRUSTED_PROXY_HOPS` |
|---|---|---|
| Vercel | overwrites the header with the peer address (one entry) | `1` (default) |
| Cloud Run, reached directly | appends the peer address | `1` (default) |
| Cloud Run behind an external HTTPS load balancer | the balancer appends the client address and Cloud Run appends the balancer address | `2` |
| Any other host | check what your proxies append and count them | the number of your proxies |

`lib/rate-limit/client-ip.test.ts` has a case for each row that sends a forged
left-most entry and a forged `X-Real-IP`, and expects the key to stay the
address the platform recorded. If the app is run where no proxy sets the
header, every caller can choose its own key, so the per-IP buckets are no
barrier there; keep the per-user buckets (`api:read`, `api:write`) in mind
as the real ceiling.

**Self-registration.** `/register` and `POST /api/auth/register` (hand-written)
work in one of two modes, chosen by `x-generator.email-verification.enabled` in
the schema (default off). generate-code copies the value into
`siteConfig.auth.registration.emailVerification` (`lib/site-config.ts`); the
routes and the page read only that line.

| | Verification off (default) | Verification on |
|---|---|---|
| `/register` asks for | name, email, password | email only |
| `POST /api/auth/register` | creates the account, `201`; an address that already has an account gets `409` | creates nothing; `202 { ok: true }` for every well-formed address, so the answer says nothing about which addresses are registered |
| Mail | none | a new address gets a sign-up link `/{locale}/register/complete?token=…`; an address with an account gets a notice with a sign-in link and no token |
| Account created | at once | when the link is used: `/register/complete` asks for name and password and posts to `POST /api/auth/register/complete`, which creates the user with `emailVerified` set and answers `201 { ok, email }`; the page then signs the user in |

Link tokens (`lib/auth/registration-token.ts`): 32 random bytes, base64url in the
link. The Auth.js `VerificationToken` table stores `identifier =
registration:<email>`, `token = sha256(token)` and `expires = now + 24 h`. A new
request for the same address deletes its earlier token, so only the newest link
works. Consumption is a conditional delete inside the transaction that creates
the user, so a link works once even under concurrent use. An unknown, expired,
used or replaced token, and a token whose address got an account in the
meantime, all answer `400 INVALID_TOKEN`. A weak password is refused (`400
WEAK_PASSWORD`) before the token is used, so it does not burn the link.
`POST /api/auth/register/complete` answers `404` while verification is off.

Limits: `auth:register` (5 / 10 min per IP) on the first step;
`auth:register:email` (3 / hour per address, keyed by its SHA-256): past it the
route still answers `202` and sends nothing, so a caller with many addresses
cannot flood one inbox; `auth:register:complete` (10 / 10 min per IP) on the
second step.

The link's host comes from `resolveExternalUrl()` (`lib/auth/external-url.ts`):
a forwarded or `Host` header is believed only for a configured host, otherwise
`AUTH_URL` / `NEXTAUTH_URL` is used, so a forged header cannot put another host
in the mail. `/register/complete` sends `Referrer-Policy: no-referrer` and
removes the token from the address bar once read.

Mail goes through `lib/mail.ts`: SMTP via `nodemailer` when `SMTP_URL` is
set (sender `MAIL_FROM`); otherwise, outside production, a JSON file per message
in `MAIL_OUTBOX_DIR` (default `.mail-outbox/`). In production with verification on
and no `SMTP_URL`, the first step answers `500` and logs
`[register] email verification is on but no mail transport is configured`,
instead of answering `202` for mail that is never sent. The mail text is the
`RegistrationMail` messages of the locale the page sent.

What verification does not change: email case is kept as typed, as in sign-in;
one person with several addresses can still register one account per address
(Issue #1092 leaves this as expected behavior); the existing-account case skips
issuing a token, so the two cases differ by two small database writes in
response time, while the mail send, done in both, dominates.

**Registration domain allow-list** (Issue #1093). `siteConfig.auth.registrationAllowedDomains`
in `lib/site-config.ts` (a site-config setting, not a schema key) restricts who may
register. It is also set without editing the file through `REGISTRATION_ALLOWED_DOMAINS`
(comma-separated; a set variable replaces the list written in the file, unset or blank keeps
it; read at server start, so a change needs a restart or redeploy, not a rebuild; parsed by
`domainListFromEnv()`, which trims, lower-cases and de-duplicates the entries). Empty (the default) allows every address. Otherwise the part of the address
after the last `@` must equal one listed domain, case-insensitively; subdomains do not
match (`sub.example.com` is not `example.com`). Both registration modes refuse another
address with `403 { code: "REGISTRATION_NOT_ALLOWED" }`, a message that does not name the
list, before any account lookup, token or mail, so a refused domain never triggers an
outbound message. `POST /api/auth/register/complete` checks again, because the list may
have changed since the link was sent. The same list applies to a changed email address
(Issue #1402; see "Changing the email address" below), so an account cannot move to a
domain it could not have registered with. The OAuth list `allowedDomains` is separate (it
matches Google's `hd` claim) and unchanged. Helpers: `isRegistrationEmailAllowed()` and
`registrationAllowedDomains()` in `lib/auth/domain-allow-list.ts` (the latter reads an
older site config without the property as an empty list). Tests:
`lib/auth/domain-allow-list.test.ts`, `app/api/auth/register/route.test.ts`,
`app/api/auth/register/complete/route.test.ts`, `lib/auth/credential-confirmation.test.ts`,
`app/api/auth/email-change/complete/route.test.ts`.

**Password reset** (Issue #1282). Self-service reset by emailed link, available **only
with email verification on** (`siteConfig.auth.registration.emailVerification`): the
deployment then has a mail transport and proven addresses. With verification off both
routes answer `404`, the login page shows no link and `/forgot-password` shows no form;
a lost password is then an operator task (below).

| Step | Route | Behavior |
|---|---|---|
| Request | `/forgot-password` -> `POST /api/auth/password-reset` `{ email, locale? }` | `202 { ok: true }` for every well-formed address. Only an address with a password account that is not anonymized receives a link `/{locale}/reset-password?token=…`; OAuth-only, erased and unknown addresses receive nothing. |
| Complete | `/reset-password` -> `POST /api/auth/password-reset/complete` `{ token, password, mfaCode? }` | Password policy first (`400 WEAK_PASSWORD`, link kept). A user with MFA enabled must also give a current TOTP code or an unused recovery code: `401 MFA_REQUIRED` without one, `401 INVALID_MFA_CODE` for a wrong one, `429 MFA_RATE_LIMITED` past `auth:mfa:challenge`; the code is checked before the link is used up. Then, in one transaction: the token is consumed (conditional delete, so a link works once), the password replaced, the user's mobile sessions revoked and `auth:passwordReset` audited. The sign-in lockout counters of the address are cleared. `200 { ok: true }`; the page asks the user to sign in. |

Tokens (`lib/auth/password-reset-token.ts`): same storage as sign-up tokens,
`identifier = password-reset:<email>`, `token = sha256(token)`, valid **one hour**, only
the newest link works. The prefixes keep the kinds apart: a sign-up link never resets a
password and a reset link never finishes a sign-up. An unknown, expired, used or
replaced token answers `400 INVALID_TOKEN`. Limits: `auth:password-reset` (5 / 10 min
per IP), `auth:password-reset:email` (3 mails / hour per address; past it still `202`),
`auth:password-reset:complete` (10 / 10 min per IP). Link host from
`resolveExternalUrl()`; `/reset-password` sends `Referrer-Policy: no-referrer` and drops
the token from the address bar once read. Mail text: the `PasswordResetMail` messages.

A reset also ends every web session of the account (its `web_session` rows are deleted in
the same transaction, Issue #1127; see "Server-side session revocation"). API keys are not
rotated. Tests:
`app/api/auth/password-reset/route.test.ts`,
`app/api/auth/password-reset/complete/route.test.ts`,
`app/[locale]/forgot-password/page.test.tsx`,
`app/[locale]/reset-password/ResetPasswordForm.test.tsx`,
`app/[locale]/login/page.test.tsx`.

**Changing the email address** (Issue #1400). Changing the address always needs the current
password (Issue #1285; `confirmCredentialChange()` in `lib/auth/credential-confirmation.ts`, used by
the settings screen's Server Action, `PUT /api/setting/:id` and `PUT /api/setting/bulk`). What
happens next depends on email verification (`siteConfig.auth.registration.emailVerification`):

**Domain allow-list** (Issue #1402). Whatever the verification setting, a new address must pass
the registration domain allow-list (`siteConfig.auth.registrationAllowedDomains`, "Registration
domain allow-list" above), with the same matching rule as sign-up. `confirmCredentialChange()`
checks it first, before the current password, the MFA code, the rate limit and any mail, and
refuses another address with a `CredentialConfirmationError` on the `email` field: `400` with a
message that does not name the list on the REST routes, a `VALIDATION` failure with
`messageKey: 'Errors.emailDomainNotAllowed'` on the settings screen. An address resent unchanged is
not checked, so an account whose domain left the list can still save its other settings. With
verification on, `POST /api/auth/email-change/complete` checks the list again, because it may have
been narrowed since the link was sent: such a link is used up and answers
`403 { code: "EMAIL_NOT_ALLOWED" }` (the `/confirm-email` page shows
`Auth.confirmEmailNotAllowed`), and the address is not changed.

| | Verification off (default) | Verification on |
|---|---|---|
| Stored address on save | the new address, at once (unchanged behavior) | the current address; the save succeeds and the other fields are stored |
| Mail | none | a link `/{locale}/confirm-email?token=…` to the new address; a notice to the current address that a change was requested, with a link `/{locale}/cancel-email-change?token=…` that cancels it |
| Address changes | at once | when the link is used: `/confirm-email` shows a button (opening the link alone changes nothing, so a mail scanner cannot use it) that posts to `POST /api/auth/email-change/complete` `{ token, locale? }`, which stores the new address with `emailVerified` set, audits `auth:emailChange.complete` and notifies the previous address |

The generated update paths hand the service `_credential.email`, the address
`confirmCredentialChange()` returns, never the submitted one; with verification on that is the
current address while the change is pending, so a REST or settings save cannot store an unproven
address. The current address keeps working for sign-in and mail until the link is used. The
check runs last in `confirmCredentialChange()`, so a save refused for another reason (wrong
password, wrong MFA code) sends no mail.

`startEmailChange()` (`lib/auth/email-change.ts`) sends nothing, and the save answers the same,
when the new address already belongs to another account or its per-address budget
`auth:register:email` (3 / hour, shared with sign-up) is spent, so a save does not reveal which
addresses are registered. Tokens (`lib/auth/email-change-token.ts`): same storage as sign-up and
reset tokens, `identifier = email-change:<user id>:<new address>`, `token = sha256(token)`, valid
**24 hours**; a new request of the same account replaces its earlier link, and a link works once
(conditional delete inside the transaction that changes the address). The completion step
answers `400 INVALID_TOKEN` for an unknown, expired, used or replaced token and for an erased
account, `409 EMAIL_TAKEN` when another account took the address after the link was sent, and
`404` while verification is off; it is limited per IP by `auth:register:complete`. Link host from
`resolveExternalUrl()`; `/confirm-email` sends `Referrer-Policy: no-referrer` and drops the token
from the address bar. Mail text: the `EmailChangeMail` messages; the notices to the current
address do not name the new one. A failed notice is logged and does not undo the change.

**Cancelling a pending change.** The notice to the current address carries a cancel link,
so the owner of that address can stop a change they did not ask for (for example one made
from a stolen session). Its token is stored like the change link (`identifier =
email-change-cancel:<user id>`, SHA-256, 24 hours, `lib/auth/email-change-token.ts`), is
replaced together with it by a new request, and works once. `/cancel-email-change` shows a
button (opening the link alone cancels nothing) that posts `{ token }` to
`POST /api/auth/email-change/cancel`: `cancelPendingEmailChange()` consumes the cancel token,
deletes the account's pending change link, so the new address can no longer be confirmed,
and audits `auth:emailChange.cancel`. It answers `400 INVALID_TOKEN` for an unknown, expired
or used token, when the change was already completed or replaced (completing a change deletes
the cancel token), for an erased account and for a token of another kind, and `404` while
verification is off; it is limited per IP by `auth:register:complete`. The token names the
account, so it cannot reach another account's change. Cancelling does not end sessions or
change the password; the page and the notice tell the user to sign in and change the password
if they did not ask for the change. Completing a change ends the user's other sessions (see
"Ending the other sessions on a credential change").

The settings screen does not yet show that a change is pending: after the save it still shows
the current address. Tests: `lib/auth/credential-confirmation.test.ts`,
`lib/auth/email-change.test.ts`, `app/api/auth/email-change/complete/route.test.ts`,
`app/api/auth/email-change/cancel/route.test.ts`,
`app/[locale]/confirm-email/ConfirmEmailForm.test.tsx`,
`app/[locale]/cancel-email-change/CancelEmailChangeForm.test.tsx`,
`code_generator/tests/test_rest_credential_confirmation.py` (the generated paths store
`_credential.email`).

**Lost password without email verification, and a lost second factor** (operator
procedure, ASVS V6.4.3, V6.4.4). A user who lost the authenticator first uses a
recovery code (accepted wherever a TOTP code is) and can then re-enrol at
`/setting/mfa`. When no recovery code is left, or a password must be reset on a
deployment without email verification, an administrator:

1. proves the requester's identity outside the app with the deployment's own procedure
   (for example a call-back to a number on file, or confirmation by the user's manager);
   the app does not decide what is sufficient;
2. as the database owner clears the factor (`mfa_enabled = false`, `mfa_secret = NULL`,
   `mfa_last_totp_step = NULL`, delete the user's `mfa_recovery_code` rows, increment
   `mfa_token_version`) and/or sets a temporary password hash, in one transaction;
3. records the action outside `audit_log` (the table takes no operator writes), with who
   asked, who approved, and when;
4. asks the user to sign in, change the password and enrol MFA again; with
   `MFA_REQUIRED_ROLES` covering the user, the app enforces the re-enrolment.

**Password strength** (Issues #1125, #1280). `lib/auth/password-policy.ts` has no
composition rules (V6.2.5) and applies one policy on every path that sets a password
(registration, both steps; the settings form and the REST/bulk credential change through
`confirmCredentialChange()`; the password reset), so no path can set a weaker password:

| Rule | ASVS | Detail |
|------|------|--------|
| at least 8 characters | V6.2.1 | counted as Unicode characters, not UTF-16 units |
| at most 72 bytes of UTF-8 | V6.2.9 | bcrypt reads only the first 72 bytes, so a longer password is refused instead of cut silently. 72 ASCII characters are allowed (V6.2.9 asks for at least 64); a password in a three-byte script such as Japanese is limited to 24 characters. Pre-hashing would lift that limit but changes the stored hash format, so it is not done |
| not a common password | V6.2.4 | `lib/auth/common-passwords.ts`, a built-in floor of frequent passwords of 8+ characters, compared case-insensitively, plus `PASSWORD_DENYLIST_FILE` (one password per line, `#` comments; an unreadable configured file throws instead of silently checking nothing). The built-in list is shorter than the top 3000 that V6.2.4 names; a deployment that needs the full list supplies it as the file or turns on the breach check |
| no context word | V6.2.11 | the password must not contain (case-insensitive) the app title's words, the user's name words, the email local part and its pieces, the domain name labels (webmail names and the last label skipped), or `PASSWORD_CONTEXT_WORDS` (comma-separated); only words of 4+ characters. The address is checked where it is known: registration, the settings change and the reset (after the link names the account); the second registration step checks the name and the title |
| not breached (opt-in) | V6.2.12 | `PASSWORD_BREACH_CHECK=hibp`: a k-anonymity range query to `api.pwnedpasswords.com` (or `PASSWORD_BREACH_CHECK_URL`) with `Add-Padding`; only the first 5 hex characters of the SHA-1 leave the server. When the service fails or takes over 3 seconds the check is skipped and a warning logged (fail open), so a third-party outage does not stop password changes. Off by default (no outbound call) |

`passwordPolicyError()` is the synchronous part; `checkPassword()` adds the breach check
and is what the routes call. A refusal answers `400` with `code: "WEAK_PASSWORD"` and the
rule's message on the register and reset routes, `400` on the REST setting update, and
`Errors.passwordTooWeak` on the settings screen. Existing passwords are not re-checked.

**Self-registration and API keys.** `POST /api/auth/register` is limited per
client IP by the `auth:register` bucket (5 requests / 10 min) and answers
`429` with `Retry-After` when it is spent. With email verification on (see
"Self-registration" below) the address is also limited by `auth:register:email`
and the second step by `auth:register:complete`. `authenticateApiKey`
(`lib/api-auth.ts`) spends the `auth:apikey` bucket (10 failures / min) each
time a presented key matches no user; the limiter key is the SHA-256 of the
presented key, never the key itself. Only failures are counted, so a valid
key is never throttled by this bucket. Once the budget for a key is spent the
rejection is `429` with `Retry-After` instead of `401`.

The same "Server Action outside the `/api/auth/*` matcher" shape exists
in `lib/mfa/enrollment.ts`'s `completeEnrollment`/`disableMfa`/
`regenerateRecoveryCodes` (backing `/setting/mfa`) — flagged but left
unfixed by this change, since those all operate on the caller's *own*
account code (materially lower severity than a stolen-session attacker
against someone else's second factor) and were out of the fix's stated
scope.

**Redis outage: the limiter never rejects because of the fault (Issues #587,
#1176, #1178):** the rate limiter is a defensive gate in front of auth, not
auth itself. `lib/rate-limit/redis.ts`'s `check()` catches any error from the
underlying `ioredis` `eval` call (connection refused, timeout, a provider
that answers every command with a quota error, ...) and never throws — an
unreachable Redis must not take the `/api/auth/*` surface down with a 500.
Instead of allowing everything, a failed check is answered by a per-process
in-memory limiter built from the same buckets, so exhausting the provider's
command quota does not switch limiting off; the counters are per instance,
so the effective ceiling is weaker than the shared one. Every failure is
logged (`console.error`, tagged `[rate-limit:fail_open]`, same "log and
continue" contract as `lib/audit-log.ts`) so the degraded window is visible
in server logs.

The failure is reached within seconds: the client is built with
`connectTimeout` and `commandTimeout` of 2000 ms, `maxRetriesPerRequest: 1`
and a backoff capped at 1 s, and each check is also bounded by the same
timeout (`RATE_LIMIT_REDIS_TIMEOUT_MS`, default 2000). After a failure Redis
is bypassed for 5 s (`RATE_LIMIT_REDIS_COOLDOWN_MS`) and the in-memory
limiter answers directly, so a sustained outage costs one timeout per
cooldown window rather than one per request.

**API keys are unaffected by any of this.** `authenticateApiKey()`
(`lib/api-auth.ts`) has no MFA check by design — API keys are
machine-to-machine, long-lived credentials with their own secret; MFA
is an interactive-login concept. This boundary is intentional, not a
gap.

**Testing without real Google credentials**: `auth.ts` registers an
additional CredentialsProvider under `id: "google"` when
`isMockGoogleOAuthTestEnabled()` (`lib/auth/mock-oauth-gate.ts`) returns
true. Auth.js sets `account.provider = provider.id` for any
Credentials-shaped provider regardless of its `id`, so this reaches the
exact same OAuth branch of `signIn()`/`jwt()` a real Google sign-in
would, via a real HTTP POST to `/api/auth/callback/google` — with zero
outbound calls to Google and zero real Google credentials. See
`cypress/e2e/auth/mfa.cy.ts` (`mockGoogleSignIn()`) for the test-side
contract.

**Double-gated** — a single env var is not an acceptable gate
on its own here: the mock provider's `authorize()` looks a user up by
email with no password or MFA check, so if `MOCK_GOOGLE_OAUTH_TEST=true`
ever leaked into a real deploy's environment (e.g. a platform env var
mistakenly scoped to "all environments" instead of just Preview),
anyone who knows a user's email could sign in as them. Registration
requires **both**:

1. `MOCK_GOOGLE_OAUTH_TEST=true` (set only in a gitignored
   `.env.test.local`, never in a committed env file), **and**
2. The filesystem sentinel file `.mock-oauth-test-sentinel` (repo root,
   gitignored) existing.

The sentinel is written only by `scripts/write-mock-oauth-sentinel.js`,
which is wired into the `pre*` hooks of every `test:e2e:*` npm script
that builds or starts the server (`package.json`). It is **not** part of
`build`, `build:full`, or `vercel-build` — the only commands any real
deployment pipeline runs — so the sentinel never exists in a real
deploy's filesystem, regardless of what env vars are set there. Enabling
the mock provider in production would require both a dashboard env var
change AND a code/pipeline change that ships the sentinel writer into
the build — a materially different, PR-reviewed change, not a dashboard
toggle.

A second *env var* was considered and rejected as insufficient: it would
sit behind the exact same "flip it in the platform dashboard" channel as
the first one, so it wouldn't add an independent gate. A
`NODE_ENV === 'test'` check was also considered and rejected:
`next build` (Turbopack) bakes in `process.env.NODE_ENV` at build time
regardless of the runtime env — and this isn't limited to the
`process.env.NODE_ENV` member-access form. Experimentally verified
(throwaway probe route + `next build` + grep on the compiled
output): `process.env["NODE_ENV"]` (bracket notation) and even
`process.env[k]` for a module-level `const k = "NODE_ENV"` all compiled
down to the literal string `"production"` too. There is no
bracket-notation escape hatch (see `docs/knowledge/testing-cypress.md`
for the original `NODE_ENV`-baking finding this extends).

**Fail-closed**: if `MOCK_GOOGLE_OAUTH_TEST=true` but the sentinel is
missing, `isMockGoogleOAuthTestEnabled()` throws at module load (server
startup / cold start) instead of silently skipping provider
registration — a misconfigured deploy fails loudly rather than quietly
running with a live account-takeover path.

**Unit vs. e2e coverage split**: `isMockGoogleOAuthTestEnabled()` lives
in its own dependency-free module (`lib/auth/mock-oauth-gate.ts`)
specifically so its fail-closed logic can be unit tested in isolation —
see `lib/auth/mock-oauth-gate.test.ts`. Importing `auth.ts` itself
directly in vitest is **not currently possible**: `next-auth`
transitively imports a `next/server` subpath that vitest's Vite-based
resolver cannot resolve outside Next.js's own bundler
(`Cannot find module '.../node_modules/next/server' imported from
next-auth/lib/env.js`). That means the `signIn()`/`jwt()` callback logic
in `auth.ts` — and the OAuth+MFA wiring end to end — can only be
exercised via e2e (`cypress/e2e/auth/mfa.cy.ts`), not vitest, until/unless
that logic is extracted into standalone modules the way the mock-OAuth
gate was.

---

## Required MFA (`MFA_REQUIRED_ROLES`)

MFA is opt-in per user unless `MFA_REQUIRED_ROLES` says otherwise (Issue #1281, ASVS V6.3.3; `lib/auth/mfa-required.ts`):

| Value | Who must enrol |
|---|---|
| unset or empty (default) | nobody: behavior unchanged |
| `*` | every user |
| `Admin,Approver` | a user holding at least one of the named roles (`role.name`, exact and case-sensitive) |

A required user who has not enrolled still signs in normally, with any sign-in method (password or OAuth), but the session is restricted until enrolment completes:

- `jwt()` in `auth.ts` sets `token.mfa_enrollment_required` at sign-in and re-evaluates it on every request, so enrolling, a role change or a change of the variable takes effect on the next request. The extra query (the user's role names) runs only for a user who is not enrolled while the variable is set; `*` needs no query.
- `proxy.ts` redirects every page except `/setting/mfa` and `/mfa-challenge` to `/setting/mfa`.
- `getSessionUserId()` (`lib/authz.ts`) answers `null` for the restricted session, so a Server Action (whichever page it is posted to) and a cookie-authenticated API route act for nobody. Only the MFA settings page and its Server Actions read the user, through `getSessionUserIdForMfaSetup()` / `requireMfaSetupUserId()`; do not use those anywhere else. Generated templates never call `auth()` directly for the same reason (`code_generator/tests/test_session_reads_through_authz.py`); the search route reads the session through `getSessionUserId()`.
- After enrolment the MFA version bump re-arms `mfa_pending` (see above), so the user is asked for the new factor once on `/mfa-challenge`, then continues normally.
- API-key and mobile-token callers are not affected: the policy is about interactive web sessions.
- A required user who disables MFA is restricted again on the next request.
- There is no exemption list. A service or demo account that must not be forced should not hold a listed role; use an API key for automation.

Tests: `lib/auth/mfa-required.test.ts`, `auth.mfa-required.test.ts`, `lib/authz_mfa_enrollment.test.ts`.

## Password hashing cost (`BCRYPT_COST`)

Password hashes are bcrypt (bcryptjs). `BCRYPT_COST` sets the cost (Issue #1291, ASVS V11.4.2; `lib/auth/bcrypt-cost.ts`):

- Unset or empty: 10. Allowed: an integer from 10 to 15. Any other value makes every password write (registration, password reset, password change, seeding) fail with `BCRYPT_COST must be an integer from 10 to 15`; there is no silent fallback to a weaker cost.
- Every path that stores a password hash uses `hashPassword()`, and the throwaway hash used for unknown accounts (`lib/auth/password-check.ts`) has the same cost, so timing stays equal after a change.
- **Rehash on sign-in.** A successful password sign-in (web `authorize()` in `auth.ts` and `POST /api/mobile/auth/token`) replaces a stored hash whose cost differs from the setting (`lib/auth/password-rehash.ts`). The write is conditional on the stored hash being unchanged, and a failure is logged without failing the sign-in. Raising the cost therefore upgrades each account at its next sign-in; accounts that never sign in keep the old hash, which still verifies. Lowering it (not below 10) works the same way.
- MFA recovery codes keep cost 10 (random, single-use, up to eight compared per attempt).

Each step of the cost doubles the time of a hash: measure a sign-in on the production instance size before raising it.

Tests: `lib/auth/bcrypt-cost.test.ts`, `lib/auth/password-rehash.test.ts`.

## Rotating `AUTH_SECRET`

Values encrypted at rest use keys derived from `AUTH_SECRET`, one per kind of value (Issue #1291, ASVS V11.2.2; `lib/auth/secret-key-ring.ts`): `user.mfa_secret` (`lib/mfa/crypto.ts`) and `attachment.encrypted_original_name` (`lib/compliance/attachment_name_crypto.ts`). Each stored value names its key:

| Format | Written by | Read with |
|---|---|---|
| `v2:<key_id>:<nonce>:<tag>:<ciphertext>` | everything since #1291 | the configured secret whose key id matches; the key id is authenticated with the ciphertext |
| `v1:<nonce>:<tag>:<ciphertext>` | code before #1291 | `AUTH_SECRET`, then `AUTH_SECRET_PREVIOUS` |

The key id is the first 8 hex characters of SHA-256(`key-id:` + secret); it identifies a secret without revealing it. A value whose key id matches no configured secret fails with `No configured secret has key id <id>`.

`AUTH_SECRET_PREVIOUS` (optional) holds the old value during a rotation. While it is set:

- values under either key decrypt; new values are written under `AUTH_SECRET`;
- a successful TOTP check re-encrypts that user's MFA secret under the current key (conditional on the stored value, failures logged only);
- web sessions issued under the old secret stay valid and are re-issued under the new one (`secret: [AUTH_SECRET, AUTH_SECRET_PREVIOUS]` in `auth.ts`).

`npm run secrets:reencrypt` (`scripts/reencrypt-secrets.ts`, `lib/auth/reencrypt-stored-secrets.ts`) rewrites every stored value that is not under the current key, a page at a time with conditional writes, and prints how many it rewrote, found current, or could not decrypt (by row id; exit code 1 then). A second run changes nothing.

**Planned rotation (sessions survive).**

1. Deploy with `AUTH_SECRET=<new>` and `AUTH_SECRET_PREVIOUS=<old>`.
2. Run `npm run secrets:reencrypt` with the same two variables until it reports no failures.
3. After the web session lifetime (`SESSION_MAX_AGE_SECONDS`) has passed, remove `AUTH_SECRET_PREVIOUS` and redeploy.

**Compromised secret (end every session).** `AUTH_SECRET_PREVIOUS` would keep the old sessions valid, so the app must not run with it:

1. Deploy with `AUTH_SECRET=<new>` only. Every web session ends. Until step 2 finishes, a user whose MFA secret is under the old key cannot complete MFA, and an old attachment's original name is not shown.
2. Immediately run `npm run secrets:reencrypt` with `AUTH_SECRET=<new>` and `AUTH_SECRET_PREVIOUS=<old>` in the script's environment only.

**Not covered by the key ring.** These also use `AUTH_SECRET` and are not readable under the previous value after a rotation: the mobile access token (15 minutes) and refresh-token lookup hash (`lib/mobile-auth.ts`; mobile users sign in again), the CSV import token (5 minutes, `lib/_import.ts`) and the payment cancel-link signature (an in-flight checkout's cancel link stops working). None of them is stored encrypted data.

Losing `AUTH_SECRET` without a copy makes the encrypted values unreadable: affected users re-enrol MFA (an operator clears it, see "Lost password without email verification, and a lost second factor" above) and old attachments show their stored UUID instead of the original name.

Tests: `lib/auth/secret-key-ring.test.ts`, `lib/mfa/crypto.test.ts`, `lib/compliance/attachment_name_crypto.test.ts`, `lib/mfa/verify.test.ts`, `lib/auth/reencrypt-stored-secrets.test.ts`.

## Audit and log records carry no email address

The generator's own auth code never writes an email address into
`audit_log.metadata` or into the `[auth:*]` `console.info` lines (which
end up in hosting runtime logs). A user is identified by id only:

| Event | `audit_log` row |
|---|---|
| `auth:signIn` | `actor_user_id` and `target_id` = the user; `metadata` = `{ provider, isNewUser }` |
| `auth:createUser` | `actor_user_id` and `target_id` = the new user; `metadata` = `{ tenant_id }` |
| `auth:signIn.reject` / `email_in_use_by_credentials` | `actor_user_id` null (the existing user did not make the attempt), `target_table` = `user`, `target_id` = the existing user's id; `metadata` = `{ reason, provider }` |
| `auth:signIn.reject` / `domain_not_allowed` | no local user exists, so `metadata` = `{ reason, provider }` only |

`audit_log.metadata` never holds personal data, so `anonymizeUser()` does not
touch `audit_log`: the table is append-only (see
[audit-log-append-only.md](audit-log-append-only.md)) and `actor_user_id` stays
as the pseudonymous key. The person is erased on the `user` row.

Erasure also ends the person's sessions. The web `jwt()` callback in `auth.ts` returns `null` for a user whose
`anonymized_at` is set, so Auth.js treats the cookie as no session and clears it (the callback already reads the user
row on every session read). Mobile access tokens are rejected by `verifyMobileAccessToken()` for the same reason, and
`anonymizeUser()` revokes the user's `mobile_session` rows so their refresh tokens stop working.
Failed credential and MFA sign-ins are not recorded in `audit_log`; they
are throttled by the Redis rate limits described above. Rows written by
earlier versions may still hold `metadata.email` in a deployed database;
cleaning them up is a manual operation.

---

## Reading the session on the server

Auth.js v5 replaces v4's `getServerSession(authOptions)` with a single
`auth()` helper exported from `@/auth`. Pattern:

```ts
import { auth } from '@/auth';

export async function GET() {
  const session = await auth();
  if (!session?.user?.id) return NextResponse.json({ error: 'Unauthorized' }, { status: 401 });
  // ...
}
```

In middleware (`proxy.ts` in Next.js 16), use the wrapper form:

```ts
import { auth } from '@/auth';

export const proxy = auth(async (req) => {
  // req.auth is the resolved Session (or null) — DB-backed for OAuth,
  // JWT-decoded for credentials. Transparent to the caller.
  if (!req.auth) return NextResponse.redirect(new URL('/login', req.url));
  // ...
});
```

Next.js 16 proxies always run on the Node.js runtime, so Prisma queries
from `auth()` work without extra config. (Don't add `runtime: 'nodejs'`
to the proxy `config` export — Next.js rejects it.)

For the full unauthenticated-redirect behavior — the public-path
exclusion list, the `?redirect=` return-to-original-page mechanism, and
its open-redirect defense — see
`docs/knowledge/unauthenticated-page-redirect.md`.

### One session lookup per request

Resolving a session (`auth()`, or the proxy's `auth()` wrapper) runs the
`jwt()` callback, whose user + `web_session` lookup is one DB round trip:
the price of server-side revocation (#1127) and MFA drift detection. It is
paid once per request:

- **`proxy.ts` resolves the session only where it uses it**, on protected
  pages. `/api/auth/*` (Auth.js resolves it itself where needed) and the
  public paths (`/login`, `/legal`, ...) go through the proxy without the
  `auth()` wrapper; the outer `proxy()` handles them and calls the wrapped
  `authProxy` only for the rest.
- **The render takes the proxy's session.** On a protected page the proxy
  sets the request header `x-app-forwarded-session`
  (`lib/auth/forwarded-session.ts`) to the session it resolved, signed with
  an HMAC keyed from `AUTH_SECRET` and stamped with the time.
  `getCookieSession()` (`lib/authz.ts`), behind `getSessionUserId()` and
  `getSessionForClientProvider()`, uses it when the signature verifies and
  it is under 30 seconds old, and otherwise calls `auth()` as before.
- **Why the header can be trusted**: the proxy deletes any client-sent copy
  on every path it matches before anything reads it; on the paths it does
  not match (`/api/*` other than `/api/auth/*`) a client can send one, but
  cannot sign it, and an unverifiable value only means "resolve it
  yourself". It never reaches the client. It carries the proxy's answer for
  this request, so revocation and MFA re-arming apply exactly as before.
- Code outside a request (scripts, scheduled tasks) has no headers;
  `getCookieSession()` then resolves the session itself.
- `completeMfaChallenge()` (`app/[locale]/mfa-challenge/actions.ts`) still
  calls `auth()` directly; it runs once per challenge and is left as is.

Tests: `lib/auth/forwarded-session.test.ts` (signature, tampering, age),
`lib/authz_forwarded_session.test.ts` (used when valid, ignored otherwise,
required-MFA-enrolment restriction kept). Measured with
`npm run measure:request-queries` (`docs/knowledge/request-cost-measurement.md`):
a signed-in page went from 2 session lookups to 1, `GET /api/auth/session`
from 2 to 1.

### The client session (`useSession()`) starts from the server

Every `auth()` resolution, including `GET /api/auth/session`, runs the
`jwt()` callback's user and `web_session` lookup (one DB round trip). A
`SessionProvider` given no `session` prop fetches that endpoint on every page
load and again whenever the tab becomes visible. To avoid both:

- The root layout (`app/[locale]/layout.tsx`) reads the session with
  `getSessionForClientProvider()` (`lib/authz.ts`), which shares the
  request's `auth()` call with `getSessionUserId()`, and passes it to
  `Providers` (`app/[locale]/providers.tsx`), which hands it to
  `<SessionProvider session={...}>`. The object is the one
  `/api/auth/session` already returns to the browser, so nothing new is
  disclosed. `session` is a required prop of `Providers`, so a caller cannot
  silently fall back to fetching.
- `refetchOnWindowFocus={false}`. Sign-in and sign-out in another tab still
  reach the tab through next-auth's broadcast channel, and `signIn()` /
  `update()` refresh the client session themselves. A session that expires
  or is revoked while the tab is hidden stays shown as signed in until the
  next navigation, which `proxy.ts` then redirects to `/login`. The client
  session only drives display (header, sidebar); access is decided on the
  server on every request.

`SessionProvider` reads the `session` prop only on mount, and the layout does
not re-render on client navigation, so flows that change the session use a
full navigation (`window.location`, the login and MFA challenge pages) or
next-auth's `signIn()` / `update()`, which refetch. Keep it that way for a
new flow. `app/[locale]/providers.test.tsx` checks that neither page load
nor focus requests `/api/auth/session`.

---

## Why `user.password` is nullable

SSO-provisioned users have no password. The `password` column is
`String?` in `prisma/schema.prisma`, and the matching `required:` list
in `code_generator/json_schema.yaml` omits `password`.

The credentials `authorize()` in `auth.ts` rejects accounts where
`password === null`, returning the same "Invalid credentials" message
as a missing account. This avoids leaking that an email is registered
as an SSO account when a credentials sign-in is attempted. The password
check goes through `verifyPassword()` (`lib/auth/password-check.ts`), which
runs a bcrypt comparison against a throwaway hash of the same cost when there
is no stored hash, so an unknown or SSO-only account does not answer faster
than a wrong password. `POST /api/mobile/auth/token` uses the same helper.

If an SSO user later wants to *also* sign in with a password, an admin
(or a future self-serve flow) sets `password` to a bcrypt hash. No
other change is needed.

---

## Adding another OAuth provider

1. Install the provider (most ship inside `next-auth/providers/*`).
2. Add the provider id to `AuthProviderId` in `lib/site-config.ts` and
   include it in `siteConfig.auth.providers`.
3. In `auth.ts`'s `buildProviders()`, add a matching `if (siteConfig …
   includes && env vars present)` block that calls the provider's
   factory with `clientId` / `clientSecret` from env. The
   `isGoogleEnabled()` helper is currently only used to decide
   whether to register the Google provider; the session strategy is
   pinned to `"jwt"` for everyone (see "Session strategy"), so a new
   provider doesn't need a session-strategy hook.
4. Add the env vars to `.env.example` with the redirect URI documented.
5. Verify the provider sets `profile.email_verified` (or an
   equivalent) — the `signIn()` callback's verified-email guard is
   provider-specific. For providers that don't expose this, decide
   deliberately whether to trust the email or to require admin
   pre-provisioning.

---

## Every API route must authenticate

`code_generator/tests/test_api_route_authentication_enumeration.py` enumerates
every route source that can end up under `app/api/`: the `*route*.jinja2`
templates and the hand-written `app/api/**/route.ts` files. Each must call an
authentication helper from `lib/api-auth.ts` (`authenticate`,
`authenticateApiKey`, `requireCaller`, `requireDualAuth`, `requireMobileAuth`,
`requireSession`, `requireScheduledTaskRole`, `requireScheduledTaskOperator`,
`resolveActorId`), `getSessionUserId`, or `auth()`. The test also checks that
every route template `generate.py` writes as a `route.ts` is covered.

A route that is reachable without a user session or API key is listed by name in
`_ALTERNATE_CREDENTIAL` in that test, with the marker that proves what it checks
instead (a webhook signature, a refresh token, a test token) or `None` when it is
intentionally public (sign-up, public uploads). The list is checked for stale
entries and for routes that now authenticate. When adding a route:

1. Authenticate the caller with one of the helpers above.
2. Only if the route is deliberately open, add it to `_ALTERNATE_CREDENTIAL` with a
   reason.

The check is a source-level guard: it proves an authentication call is present, not
that every code path uses its result. Route-specific behaviour stays covered by the
Cypress API specs.

---

## Cross-site requests, forwarded headers and cached responses

Four small controls sit around the session cookie:

- **Cross-site writes.** `assertSameSiteCookieWrite()` in `lib/api-auth.ts` refuses
  a `POST`, `PUT`, `PATCH` or `DELETE` that a browser sent from another site when
  the caller is identified only by the session cookie (HTTP 403). `Sec-Fetch-Site`
  decides when the browser sends it: only `same-origin` and `none` pass (so a
  request from a sibling subdomain, `same-site`, is refused). Without it, `Origin`
  must name a host this deployment serves or the request's own `Host`. A request
  with neither header is not a browser that can be driven cross-site and passes.
  `requireCaller`, `resolveActorId` (hence `requireDualAuth`) and the
  notifications mark-read route call it before they read the cookie; a route that
  reads the cookie some other way has to call it itself
  (`code_generator/tests/test_cookie_write_cross_site_enumeration.py` enumerates
  the routes). The generated CRUD routes accept only an API key or a mobile token
  and are not affected. Server Actions are checked by Next.js.
- **Forwarded headers.** `proxy.ts` builds its redirect URLs through
  `resolveExternalUrl()` (`lib/auth/external-url.ts`). `x-forwarded-host`, `Host`
  and `x-forwarded-proto` are believed only when the host is the one in
  `AUTH_URL` / `NEXTAUTH_URL`, a Vercel deployment host (`VERCEL_URL`,
  `VERCEL_BRANCH_URL`, `VERCEL_PROJECT_PRODUCTION_URL`) or an entry of
  `AUTH_ALLOWED_HOSTS` (comma-separated host names, for extra custom domains).
  Any other host is ignored and the redirect goes to the configured application
  URL; with none configured the request's own URL is used. The scheme is
  `http` or `https` only, and an https URL never carries a port.
- **Caching.** Every `/api/` response carries `Cache-Control: no-store`
  (`next.config.ts`, from `lib/security-headers.ts`); the attachment route keeps its
  own `private, no-store`. `proxy.ts` sets `no-store` on signed-in page responses.
- **Sign-out.** The Auth.js sign-out response (`POST /api/auth/signout`) carries
  `Clear-Site-Data: "cache", "cookies", "storage"`, so the browser drops cached
  pages and local storage for the origin.

### Cookie names (`__Host-` prefix)

Over https the Auth.js cookies carry the `__Host-` prefix (Issue #1274, ASVS V3.3.3):
`__Host-authjs.session-token`, `__Host-authjs.callback-url`, `__Host-authjs.pkce.code_verifier`,
`__Host-authjs.state` and `__Host-authjs.nonce` (Auth.js already names the CSRF cookie
`__Host-authjs.csrf-token`). A browser accepts a `__Host-` cookie only with `Secure`, `Path=/` and no
`Domain`, so a sibling host under the same parent domain cannot plant or overwrite one. The default
`__Secure-` prefix does not forbid `Domain`.

`resolveAuthCookies()` in `lib/auth/cookie-policy.ts` builds the `cookies` option `auth.ts` passes to
Auth.js. The names are fixed when `auth.ts` loads, so the prefix follows the configured application URL:

| `AUTH_URL` / `NEXTAUTH_URL` | `AUTH_COOKIE_HOST_PREFIX` | Cookie names |
|------------------------------|---------------------------|--------------|
| https | unset (default) | `__Host-authjs.*` |
| https | `false` | Auth.js default, `__Secure-authjs.*` |
| http (local development, the test server) | any | Auth.js default, `authjs.*` |
| unset | any | Auth.js default, decided per request from the protocol |

Set `AUTH_COOKIE_HOST_PREFIX=false` only for a deployment that has to share these cookies across hosts
(a `Domain` attribute set through a customised `cookies` option). Turning the prefix on renames the
session cookie, so every user signs in again once after the deploy.

## Out of scope

The following are explicitly out of scope for the current implementation:

- **Server-side revocation**: Delivered for every provider by `web_session` (Issue #1127, see "Server-side session revocation"). Ending sessions on a settings password change or MFA change, an administrator action and a session list are not wired in yet. Rotating `AUTH_SECRET` (without `AUTH_SECRET_PREVIOUS`, see "Rotating `AUTH_SECRET`") remains the global invalidation of every token.
- **MFA / TOTP**: Shipped in v1 (S5 phase 5a) for the credentials provider, opt-in per user. Shipped for the OAuth path too as of S8 — see "MFA on the OAuth path" below. Admin-mandated MFA is still deferred.
- **Account linking UI**: Shipped in v1 (S7). `/setting/accounts` lists and connects/detaches OAuth providers; linking needs a signed-in session and the same email, cross-email linking deferred. See `lib/account-link/`, `auth.ts`.
- **Audit-log table**: Not implemented. Auth events log to `console.info` only. Prisma model with role/permission hooks deferred.
- **Per-tenant SSO (SAML)**: Not implemented. Would use SAML Jackson / WorkOS with per-tenant domain binding.

See also [security-asvs-coverage.md](security-asvs-coverage.md), which maps each OWASP ASVS 5.0 requirement to the code, test or Issue that covers it.
