#!/usr/bin/env node
// Per-request database cost of the built app (Issue #1224 decision input, caching plan option A).
//
// Starts the already-built test server (`npm run test:e2e:build`) on a free port with
// PRISMA_SLOW_QUERY_LOG=true and PRISMA_SLOW_QUERY_THRESHOLD_MS=0, so lib/prisma.ts logs every
// query as one `[prisma slow-query ...]` line. Each scenario request is sent one at a time; the
// lines that appear between its start and a short settle delay are its queries. Reports, per
// scenario, the query count and wall-clock latency of the first (cold) request and of the warm
// ones that follow.
//
// What it measures is deterministic (query counts) or local (latency against the Docker
// Postgres on this machine). It does not measure network round trips to a remote database,
// connection contention, Redis latency or cold starts: those need a production-like deployment
// (docs/knowledge/request-cost-measurement.md).
//
// Usage: node scripts/measure-request-queries.mjs [--iterations N] [--scenarios file.json]
//          [--reset-caches] [--detail] [--json out.json]
// Needs: the test containers up, the test database seeded (db:seed-baseline), a test build.

import { spawn } from 'node:child_process';
import { createServer } from 'node:net';
import { writeFileSync, readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { createRequire } from 'node:module';

const REQUEST_TIMEOUT_MS = 60_000;
const QUERY_LINE = /\[prisma slow-query (\d+(?:\.\d+)?)ms\] ([^\n]*?)(?: -- params=|$)/;

export const DEFAULT_SCENARIOS = [
  { name: 'page / (signed in)', path: '/en', auth: 'cookie' },
  { name: 'page /user list (signed in)', path: '/en/user', auth: 'cookie' },
  { name: 'page /login (anonymous)', path: '/en/login', auth: 'none' },
  { name: 'GET /api/auth/session', path: '/api/auth/session', auth: 'cookie' },
  { name: 'GET /api/notifications', path: '/api/notifications', auth: 'cookie' },
  { name: 'GET /api/user (API key)', path: '/api/user', auth: 'apiKey' },
];

/**
 * The URL a scenario requests: its `path` resolved against the local test server. A scenario file
 * may only name a path on that server, never another host (`//host/x`, `@host/x`, `http://...`):
 * the requests carry the signed-in session cookie and the seed API key.
 */
export function scenarioUrl(baseUrl, path) {
  if (typeof path !== 'string' || !path.startsWith('/') || path.startsWith('//')) {
    throw new Error(`scenario path must start with a single '/': ${JSON.stringify(path)}`);
  }
  const url = new URL(path, baseUrl);
  if (url.origin !== new URL(baseUrl).origin) {
    throw new Error(`scenario path leaves the test server: ${JSON.stringify(path)}`);
  }
  return url;
}

/** Every query line in a chunk of server output, as { durationMs, sql }. */
export function parseQueryLines(text) {
  const out = [];
  for (const raw of text.split('\n')) {
    // The server logs one JSON object per line unless LOG_FORMAT=text (lib/logger.ts).
    let line = raw;
    if (raw.startsWith('{')) {
      try {
        const msg = JSON.parse(raw).message;
        if (typeof msg === 'string') line = msg;
      } catch {
        // not JSON after all: match the raw line
      }
    }
    const m = QUERY_LINE.exec(line);
    if (m) out.push({ durationMs: Number(m[1]), sql: m[2].trim() });
  }
  return out;
}

/** A short label for a query: its verb and first table, e.g. `SELECT user`. */
export function queryLabel(sql) {
  const verb = (/^\s*(\w+)/.exec(sql)?.[1] ?? '?').toUpperCase();
  const table =
    /(?:FROM|INTO|UPDATE)\s+"?\w+"?\."?(\w+)"?/i.exec(sql)?.[1] ??
    /(?:FROM|INTO|UPDATE)\s+"?(\w+)"?/i.exec(sql)?.[1] ??
    '';
  return table ? `${verb} ${table}` : verb;
}

/** Nearest-rank percentile of a numeric list (p in 0..100); null for an empty list. */
export function percentile(values, p) {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const rank = Math.max(1, Math.ceil((p / 100) * sorted.length));
  return sorted[rank - 1];
}

/** Cold (first) and warm (rest) figures of one scenario's samples. */
export function summarize(samples) {
  const [cold, ...warm] = samples;
  const warmQueries = warm.map((s) => s.queries.length);
  const warmLatency = warm.map((s) => s.latencyMs);
  return {
    status: [...new Set(samples.map((s) => s.status))].join(','),
    coldQueries: cold ? cold.queries.length : null,
    coldLatencyMs: cold ? Math.round(cold.latencyMs) : null,
    warmQueriesMedian: percentile(warmQueries, 50),
    warmQueriesMax: warmQueries.length ? Math.max(...warmQueries) : null,
    warmLatencyMedianMs: warm.length ? Math.round(percentile(warmLatency, 50)) : null,
    warmLatencyP95Ms: warm.length ? Math.round(percentile(warmLatency, 95)) : null,
  };
}

/** The Markdown table the script prints. */
export function formatTable(rows) {
  const head =
    '| scenario | status | cold queries | cold ms | warm queries (median / max) | warm ms (median / p95) |\n' +
    '|---|---|---|---|---|---|';
  const body = rows.map(
    (r) =>
      `| ${r.name} | ${r.status} | ${r.coldQueries ?? '-'} | ${r.coldLatencyMs ?? '-'} | ` +
      `${r.warmQueriesMedian ?? '-'} / ${r.warmQueriesMax ?? '-'} | ` +
      `${r.warmLatencyMedianMs ?? '-'} / ${r.warmLatencyP95Ms ?? '-'} |`,
  );
  return [head, ...body].join('\n');
}

function parseArgs(argv) {
  const args = { iterations: 10, scenarios: null, resetCaches: false, detail: false, json: null };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--iterations') args.iterations = Number(argv[++i]);
    else if (a === '--scenarios') args.scenarios = argv[++i];
    else if (a === '--reset-caches') args.resetCaches = true;
    else if (a === '--detail') args.detail = true;
    else if (a === '--json') args.json = argv[++i];
    else throw new Error(`unknown argument: ${a}`);
  }
  if (!Number.isInteger(args.iterations) || args.iterations < 2) {
    throw new Error('--iterations must be an integer >= 2 (one cold request plus warm ones)');
  }
  return args;
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** Minimal cookie jar: name -> value, from Set-Cookie headers. */
function storeCookies(jar, response) {
  for (const c of response.headers.getSetCookie?.() ?? []) {
    const [pair] = c.split(';');
    const eq = pair.indexOf('=');
    if (eq > 0) jar.set(pair.slice(0, eq).trim(), pair.slice(eq + 1).trim());
  }
}
const cookieHeader = (jar) => [...jar].map(([k, v]) => `${k}=${v}`).join('; ');

async function signIn(baseUrl, email, password) {
  const jar = new Map();
  const csrfRes = await fetch(`${baseUrl}/api/auth/csrf`);
  storeCookies(jar, csrfRes);
  const { csrfToken } = await csrfRes.json();
  const res = await fetch(`${baseUrl}/api/auth/callback/credentials`, {
    method: 'POST',
    redirect: 'manual',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded', Cookie: cookieHeader(jar) },
    body: new URLSearchParams({ email, password, csrfToken, callbackUrl: `${baseUrl}/en` }),
  });
  storeCookies(jar, res);
  if (![...jar.keys()].some((k) => k.includes('session-token'))) {
    throw new Error(`sign-in as ${email} failed (status ${res.status}, location ${res.headers.get('location')}); is the test database seeded (npm run db:seed-baseline)?`);
  }
  return jar;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const require = createRequire(import.meta.url);
  process.env.NODE_ENV = process.env.NODE_ENV || 'test';
  require('@next/env').loadEnvConfig(process.cwd(), false);
  const { DEFAULT_ADMIN_EMAIL, DEFAULT_ADMIN_PASSWORD, DEFAULT_ADMIN_API_KEY } = await loadSeedCredentials();
  const scenarios = args.scenarios ? JSON.parse(readFileSync(args.scenarios, 'utf8')) : DEFAULT_SCENARIOS;

  const port = await freePort();
  const baseUrl = `http://localhost:${port}`;
  const env = {
    ...process.env,
    PORT: String(port),
    NEXTAUTH_URL: baseUrl,
    AUTH_URL: baseUrl,
    PRISMA_SLOW_QUERY_LOG: 'true',
    PRISMA_SLOW_QUERY_THRESHOLD_MS: '0',
  };
  // The Next.js CLI directly (not through npx, whose SIGTERM does not reach next-server), in a
  // process group of its own so stop() ends every process it starts.
  const nextBin = require.resolve('next/dist/bin/next');
  const server = spawn(process.execPath, [nextBin, 'start', '-p', String(port)], {
    env,
    stdio: ['ignore', 'pipe', 'pipe'],
    detached: true,
  });
  let output = '';
  const collect = (chunk) => { output += chunk.toString(); };
  server.stdout.on('data', collect);
  server.stderr.on('data', collect);
  const stop = () => {
    if (server.exitCode !== null) return;
    try { process.kill(-server.pid, 'SIGTERM'); } catch { /* already gone */ }
  };
  process.on('exit', stop);
  for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => { stop(); process.exit(130); });

  try {
    await waitForServer(baseUrl, server);
    const jar = await signIn(baseUrl, DEFAULT_ADMIN_EMAIL, DEFAULT_ADMIN_PASSWORD);
    const results = [];
    for (const sc of scenarios) {
      console.error(`[measure-request-queries] ${sc.name} (${args.iterations} requests)`);
      const samples = [];
      for (let i = 0; i < args.iterations; i++) {
        if (i === 0 && args.resetCaches) await resetCaches(baseUrl);
        await sleep(300);
        const from = output.length;
        const headers = {};
        if (sc.auth === 'cookie') headers.Cookie = cookieHeader(jar);
        if (sc.auth === 'apiKey') headers['X-API-Key'] = DEFAULT_ADMIN_API_KEY;
        const started = performance.now();
        const res = await fetch(scenarioUrl(baseUrl, sc.path), {
          method: sc.method ?? 'GET',
          headers,
          redirect: 'manual',
          signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
        });
        await res.arrayBuffer();
        const latencyMs = performance.now() - started;
        await sleep(300); // fire-and-forget writes (audit, session extension) land after the response
        samples.push({ status: res.status, latencyMs, queries: parseQueryLines(output.slice(from)) });
      }
      const row = { name: sc.name, path: sc.path, ...summarize(samples) };
      if (args.detail) {
        const counts = {};
        for (const q of samples[samples.length - 1].queries) counts[queryLabel(q.sql)] = (counts[queryLabel(q.sql)] ?? 0) + 1;
        row.warmQueryBreakdown = counts;
      }
      results.push(row);
    }
    console.log(formatTable(results));
    if (args.detail) {
      for (const r of results) console.log(`\n${r.name}: ${JSON.stringify(r.warmQueryBreakdown)}`);
    }
    if (args.json) writeFileSync(args.json, JSON.stringify({ measuredAt: new Date().toISOString(), iterations: args.iterations, resetCaches: args.resetCaches, results }, null, 2));
  } catch (err) {
    // The server's own log usually says why (a missing env value, an unseeded database).
    const tail = output.split('\n').filter((l) => !QUERY_LINE.test(l)).slice(-30).join('\n');
    console.error(`--- last server output ---\n${tail}\n---`);
    throw err;
  } finally {
    stop();
  }
}

async function loadSeedCredentials() {
  // scripts/seed-baseline-credentials.ts is TypeScript; read its constants instead of importing it.
  const src = readFileSync(new URL('./seed-baseline-credentials.ts', import.meta.url), 'utf8');
  const pick = (name) => {
    const m = new RegExp(`export const ${name} =\\s*['"]([^'"]+)['"]`).exec(src);
    if (!m) throw new Error(`${name} not found in scripts/seed-baseline-credentials.ts`);
    return m[1];
  };
  return {
    DEFAULT_ADMIN_EMAIL: pick('DEFAULT_ADMIN_EMAIL'),
    DEFAULT_ADMIN_PASSWORD: pick('DEFAULT_ADMIN_PASSWORD'),
    DEFAULT_ADMIN_API_KEY: pick('DEFAULT_ADMIN_API_KEY'),
  };
}

async function waitForServer(baseUrl, server) {
  for (let i = 0; i < 120; i++) {
    if (server.exitCode !== null) throw new Error(`server exited with code ${server.exitCode}; run npm run test:e2e:build first`);
    try {
      await fetch(`${baseUrl}/api/auth/csrf`, { signal: AbortSignal.timeout(2000) });
      return;
    } catch {
      await sleep(500);
    }
  }
  throw new Error('server did not start within 60 seconds');
}

async function resetCaches(baseUrl) {
  const token = process.env.TEST_RESET_TOKEN;
  if (!token) throw new Error('--reset-caches needs TEST_RESET_TOKEN (set in .env.test)');
  const res = await fetch(`${baseUrl}/api/test-utils/reset-caches`, { method: 'POST', headers: { 'X-Test-Reset-Token': token } });
  if (!res.ok) throw new Error(`reset-caches answered ${res.status}`);
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  main().catch((err) => {
    console.error(`[measure-request-queries] ${err instanceof Error ? err.message : err}`);
    process.exit(1);
  });
}
