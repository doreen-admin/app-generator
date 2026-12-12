# Measuring per-request database cost

How to measure what one request costs the database, and which questions that answers
locally and which need a production-like deployment. Written for the caching plan
(option A: measure before choosing what to cache) and for Issue #1224, whose adoption is
decided by "latency and database load per request against today's cache, plus the cost of
the extra Redis read".

## Local: `npm run measure:request-queries`

`scripts/measure-request-queries.mjs` starts the already-built test server on a free port
(never `PORT` from the env files, so it does not collide with a running server) with
`PRISMA_SLOW_QUERY_LOG=true` and `PRISMA_SLOW_QUERY_THRESHOLD_MS=0`. `lib/prisma.ts` then logs
every query as one `[prisma slow-query ...]` line. The script signs in as the seed-baseline
admin, sends each scenario request one at a time, and attributes the query lines that appear
between the request's start and a 300 ms settle delay to that request (the delay catches
fire-and-forget writes such as audit rows).

Prerequisites: the test containers up, a test build (`npm run test:e2e:build`), and the
seed-baseline admin in the test database. A Cypress run leaves other data behind; run
`NODE_ENV=test npm run db:seed-baseline` again if sign-in fails with `Invalid credentials`.

```
npm run measure:request-queries -- --iterations 10 [--reset-caches] [--detail] [--json out.json] [--scenarios file.json]
```

- The first request of each scenario is reported as cold, the rest as warm. `--reset-caches`
  clears the permission and API-key caches (`/api/test-utils/reset-caches`, needs
  `TEST_RESET_TOKEN`) before the first one, so cold means "caches empty".
- `--detail` prints the queries of the last warm request grouped by verb and first table.
- `--scenarios` takes a JSON array of `{ "name", "path", "auth": "cookie" | "apiKey" | "none", "method"? }`. `path` must be a path on
  the local test server (one leading `/`); the script refuses any `path` that would resolve to
  another origin (`//host`, `@host`, `/\host`, an absolute URL), because the requests carry the
  session cookie and the seed API key (`scenarioUrl()`).
  The default set covers the signed-in top page, one entity list page, the anonymous login page,
  `/api/auth/session`, `/api/notifications` and one REST list with the API key.
- The built server runs with `NODE_ENV=production` baked in, so every per-process cache is
  on, as in a deployment.

What it gives: **query counts per request** (deterministic, comparable across commits) and
latency against the local Docker Postgres (useful only for relative comparison on the same
machine). Figures after one-session-lookup-per-request (2026-12-12, 6 requests each,
caches reset first):

| scenario | cold queries | warm queries | what the warm queries are |
|---|---|---|---|
| signed-in top page | 2 (was 3) | 1 (was 2) | the `jwt()` user + `web_session` lookup, once, in `proxy.ts`; the render takes the proxy's session |
| `/user` list page | 4 (was 5) | 3 (was 4) | the same 1, plus the list `findMany` and `count` |
| anonymous `/login` | 0 | 0 | |
| `GET /api/auth/session` | 1 (was 2) | 1 (was 2) | the route's own lookup; the proxy no longer resolves the session for `/api/auth/*`. No longer requested by the browser on each page load |
| `GET /api/notifications` | 3 | 3 | 1 session lookup (the route's; the proxy does not run on `/api/*`), 2 notification queries |
| `GET /api/user` with API key | 4 | 2 | the list `findMany` and `count`; the API-key lookup (5 min) and permission rows (30 s) come from the caches |

The "was" figures are the first baseline, before one-session-lookup-per-request
(`docs/knowledge/authentication.md` "One session lookup per request"). Permission rows cost
nothing on a warm request: the per-process cache answers them. What remains of the session cost
is one DB round trip per signed-in request, the revocation and MFA check the jwt() callback
exists for.

## What local measurement cannot answer

These depend on the deployment and need a production-like environment (same platform, same
database service and region as production, production-scale data), not production itself:

- **Latency of a DB round trip**: local Postgres answers in well under a millisecond; a managed
  database in another zone or region costs milliseconds per query, which is what turns a query
  count into user-visible latency.
- **Connection pool contention and DB CPU under concurrency**: the 2026-09 load test
  (`app-generator-project-docs/articles/high-load-availability-and-performance.md`) failed first
  on pool contention at 20 VUs and was CPU-bound at 200 VUs; neither shows up in a sequential
  local run.
- **Cross-instance effects**: per-process caches are cold on each new instance, and #1224's
  question (a Redis version read per permission check versus today's 30 s window) only has a cost
  worth measuring against a remote Redis.
- **Cold starts and autoscaling** (Cloud Run `min-instances=0`, Vercel function starts).

The k6 scenarios, plan and results of the earlier load test live in the separate control repo
(`docs/load-testing/`), not in this repository.
