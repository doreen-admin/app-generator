import { AsyncLocalStorage } from 'node:async_hooks';

/**
 * Request-scoped memoization, replacing React `cache()` as the mechanism
 * that dedupes repeated calls (e.g. permission lookups) within one request.
 *
 * `cache()` only dedupes inside a React render tree (Server Component
 * render or Server Action) — a Next.js Route Handler (`app/api/.../
 * route.ts`) is not part of a React render, so a function wrapped in
 * `cache()` and called multiple times with identical arguments inside one
 * Route Handler invocation runs its body in full every time. This module
 * provides the same one-call-per-request guarantee for BOTH paths, since
 * it relies only on Node's own async execution graph, not React internals.
 *
 * `enterRequestScope()` is called once, at the top of each of the two
 * shared entry points every generated Route Handler / Server Action /
 * Server Component already calls first — `authenticateApiKey()` (API-key
 * auth) and `getSessionUserId()` (session-cookie auth, also the first call
 * most session-based code makes) — so no other call site needs to know
 * this module exists. `AsyncLocalStorage.enterWith()` scopes the store to
 * the current causal chain only (the awaits that follow, not concurrent,
 * unrelated requests being interleaved on the same process), which is what
 * makes a single Map safe to share across an entire request without
 * leaking into any other request.
 */
/**
 * The API key a request authenticated with (Issue #1124), set once by
 * `authenticateApiKey()` (lib/api-auth.ts). `restricted: false` is a key that
 * acts with every permission its user has; `restricted: true` acts only with
 * the roles associated with the key that the user still holds, and with none
 * when there is no such role (lib/authz.ts). Absent for a session cookie, a
 * mobile access token and code outside a request: those act with every
 * permission of their user.
 */
export type ApiKeyScope = {
  userId: string;
  apiKeyId: string;
  restricted: boolean;
};

type RequestScopeStore = { memo: Map<string, Promise<unknown>>; apiKeyScope: ApiKeyScope | null };

const requestScopeStorage = new AsyncLocalStorage<RequestScopeStore>();

/** Idempotent: a second call within the same causal chain is a no-op, so
 * calling this from more than one entry point (e.g. a Route Handler that
 * happens to call both authenticateApiKey() and getSessionUserId()) never
 * resets an already-active store mid-request. */
export function enterRequestScope(): void {
  if (!requestScopeStorage.getStore()) {
    requestScopeStorage.enterWith({ memo: new Map(), apiKeyScope: null });
  }
}

/**
 * Runs `fn` in a request scope of its own, isolated from any scope the caller
 * is in. For tests and for code that handles one unit of work outside a
 * Next.js request; a request handler calls `enterRequestScope()` instead.
 */
export function runInRequestScope<T>(fn: () => T): T {
  return requestScopeStorage.run({ memo: new Map(), apiKeyScope: null }, fn);
}

/**
 * Returns the memoized promise for `key` if the current request already has
 * one, else calls `compute()`, stores its promise immediately (before it
 * resolves), and returns it — so a concurrent caller (e.g. two `canAccess()`
 * calls run inside `Promise.all`) that reaches this before `compute()`
 * settles reuses the same in-flight promise instead of starting a second
 * one, matching `cache()`'s own concurrent-dedup semantics.
 *
 * Falls through to a plain, unmemoized `compute()` when no request scope is
 * active (e.g. a caller reached before either entry point ran, a unit test
 * that doesn't go through the app's normal Next.js request path, or a
 * build-time call) — this is the same "no dedup" behavior every such call
 * already had before this module existed, so there is no regression, only
 * an added fast path when a scope IS active.
 */
export function memoizeInRequestScope<T>(key: string, compute: () => Promise<T>): Promise<T> {
  const store = requestScopeStorage.getStore();
  if (!store) return compute();
  const existing = store.memo.get(key);
  if (existing) return existing as Promise<T>;
  const promise = compute();
  store.memo.set(key, promise);
  return promise;
}

/**
 * Records the API key scope of the current request. Called by
 * `authenticateApiKey()` right after `enterRequestScope()`, so the store exists.
 * Throws when there is none: a scope that could not be stored would leave the
 * request acting with every permission of the key's user.
 */
export function setApiKeyScope(scope: ApiKeyScope): void {
  const store = requestScopeStorage.getStore();
  if (!store) throw new Error('setApiKeyScope() called outside a request scope.');
  store.apiKeyScope = scope;
}

/** The API key scope of the current request, or null when it was not authenticated by an API key. */
export function getApiKeyScope(): ApiKeyScope | null {
  return requestScopeStorage.getStore()?.apiKeyScope ?? null;
}

/**
 * Caller identity for code that is normally reached through a Server Action
 * (identity from the session cookie) but is invoked by a REST route whose
 * caller was authenticated another way (mobile access token, API key).
 *
 * `runAsActor()` makes `getSessionUserId()` (lib/authz.ts) resolve to the given
 * user for the duration of `fn` and every async continuation it starts, so the
 * REST route calls the very same function the Server Action calls — permission
 * checks, organization scoping and row mapping stay in one place. Only server
 * code that imports this module can set the actor; a client cannot, because
 * nothing here is a Server Action.
 */
const actorStorage = new AsyncLocalStorage<string>();

export function runAsActor<T>(userId: string, fn: () => Promise<T>): Promise<T> {
  return actorStorage.run(userId, fn);
}

/** The user id set by the enclosing `runAsActor()`, or undefined outside one. */
export function getActorOverride(): string | undefined {
  return actorStorage.getStore();
}
