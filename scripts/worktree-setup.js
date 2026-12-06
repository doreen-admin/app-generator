/* eslint-disable @typescript-eslint/no-require-imports */
'use strict';
// Per-worktree test environment setup (Orca `scripts.setup` in orca.yaml).
//
// Work in a worktree runs against the TEST environment (.env.test +
// .env.test.local; every gate step runs with NODE_ENV=test). Two worktrees
// that keep the defaults of .env.test would share host ports and the Docker
// Compose project, and stop or overwrite each other's containers. This
// script gives each worktree its own values, written into its gitignored
// `.env.test.local`, which overrides `.env.test` both for @next/env
// (cypress.config.ts, prisma.config.ts, scripts/run-*.js) and for
// scripts/docker-compose-env.js (docker:up:test / docker:down:test).
//
//   1. Copies .env.test.local from the main checkout when the worktree has
//      none (Orca copies it through .worktreeinclude; this is the fallback).
//   2. Picks the smallest slot number no other worktree uses (slot 0 is the
//      main checkout, which this script never changes).
//   3. Writes WORKTREE_SLOT, PORT, POSTGRES_PORT, REDIS_PORT, DATABASE_URL,
//      NEXTAUTH_URL, REDIS_URL and COMPOSE_PROJECT_NAME, derived from the
//      defaults in .env.test, into .env.test.local. Other lines (AUTH_SECRET,
//      MOCK_GOOGLE_OAUTH_TEST, ...) are kept.
//
// Re-running keeps the slot already recorded in .env.test.local. Create
// worktrees one at a time: two setups running at once can pick the same slot.
// See docs/knowledge/orca-worktree-setup.md.
const { execFileSync } = require('node:child_process');
const { copyFileSync, existsSync, readFileSync, writeFileSync } = require('node:fs');
const net = require('node:net');
const path = require('node:path');

const BASE_FILE = '.env.test';
const LOCAL_FILE = '.env.test.local';
const SLOT_STEP = 10;
const MANAGED_HEADER = '# --- per-worktree values (scripts/worktree-setup.js) ---';

function readText(file) {
  return existsSync(file) ? readFileSync(file, 'utf8') : '';
}

// Last-line-wins `KEY=value` parse with optional quotes, the same rule
// scripts/docker-compose-env.js and dotenv apply.
function parseEnv(text) {
  const values = {};
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith('#')) continue;
    const eq = line.indexOf('=');
    if (eq === -1) continue;
    let value = line.slice(eq + 1).trim();
    if ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))) {
      value = value.slice(1, -1);
    }
    values[line.slice(0, eq).trim()] = value;
  }
  return values;
}

function slotOf(dir) {
  const slot = Number(parseEnv(readText(path.join(dir, LOCAL_FILE))).WORKTREE_SLOT);
  return Number.isInteger(slot) && slot > 0 ? slot : 0;
}

// Worktree paths from `git worktree list --porcelain`; the first is the main checkout.
function listWorktrees(cwd) {
  return execFileSync('git', ['worktree', 'list', '--porcelain'], { cwd, encoding: 'utf8' })
    .split(/\r?\n/)
    .filter((line) => line.startsWith('worktree '))
    .map((line) => path.resolve(line.slice('worktree '.length)));
}

function pickSlot(current, usedSlots) {
  if (current > 0) return current;
  const used = new Set(usedSlots);
  let slot = 1;
  while (used.has(slot)) slot++;
  return slot;
}

// Docker Compose project names: lowercase letters, digits, '-' and '_', starting with a letter or digit.
function composeName(...parts) {
  return parts
    .join('-')
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '-')
    .replace(/-{2,}/g, '-')
    .replace(/^[^a-z0-9]+|-+$/g, '');
}

function withPort(urlText, port, fallback) {
  try {
    const url = new URL(urlText);
    url.port = String(port);
    const text = url.toString();
    // URL adds a trailing '/' to a bare origin; keep the original shape.
    return !urlText.endsWith('/') && text.endsWith('/') ? text.slice(0, -1) : text;
  } catch {
    return fallback;
  }
}

// The values a worktree in `slot` gets, offset from the defaults in .env.test.
function computeValues(base, slot, worktreeDir) {
  const offset = slot * SLOT_STEP;
  const port = Number(base.PORT || 3000) + offset;
  const postgresPort = Number(base.POSTGRES_PORT || 5432) + offset;
  const redisPort = Number(base.REDIS_PORT || 6379) + offset;
  const db = base.POSTGRES_DB || 'my_next_test';
  return {
    WORKTREE_SLOT: String(slot),
    PORT: String(port),
    POSTGRES_PORT: String(postgresPort),
    REDIS_PORT: String(redisPort),
    DATABASE_URL: withPort(
      base.DATABASE_URL,
      postgresPort,
      `postgresql://postgres:postgres@localhost:${postgresPort}/${db}`,
    ),
    NEXTAUTH_URL: withPort(base.NEXTAUTH_URL, port, `http://localhost:${port}`),
    REDIS_URL: withPort(base.REDIS_URL, redisPort, `redis://localhost:${redisPort}`),
    COMPOSE_PROJECT_NAME: composeName(
      base.COMPOSE_PROJECT_NAME || 'app-test',
      `wt${slot}`,
      path.basename(worktreeDir),
    ),
  };
}

// Keeps every line of the existing file except the managed keys (and the
// managed header), then appends the managed block.
function mergeLocalEnv(existingText, values) {
  const kept = existingText
    .split(/\r?\n/)
    .filter((line) => {
      if (line.trim() === MANAGED_HEADER) return false;
      const eq = line.indexOf('=');
      if (eq === -1 || line.trim().startsWith('#')) return true;
      return !Object.prototype.hasOwnProperty.call(values, line.slice(0, eq).trim());
    });
  while (kept.length && kept[kept.length - 1].trim() === '') kept.pop();
  const block = [MANAGED_HEADER, ...Object.entries(values).map(([k, v]) => `${k}=${v}`)];
  return [...kept, ...(kept.length ? [''] : []), ...block].join('\n') + '\n';
}

function portInUse(port) {
  return new Promise((resolve) => {
    const server = net.createServer();
    server.once('error', () => resolve(true));
    server.once('listening', () => server.close(() => resolve(false)));
    server.listen(port, '127.0.0.1');
  });
}

async function main() {
  const here = path.resolve(process.env.ORCA_WORKTREE_PATH || process.cwd());
  const worktrees = listWorktrees(here);
  const mainCheckout = worktrees[0];
  if (path.resolve(here) === mainCheckout) {
    console.log('[worktree-setup] This is the main checkout (slot 0); nothing to change.');
    return;
  }

  const localPath = path.join(here, LOCAL_FILE);
  if (!existsSync(localPath)) {
    const source = path.join(mainCheckout, LOCAL_FILE);
    if (existsSync(source)) {
      copyFileSync(source, localPath);
      console.log(`[worktree-setup] Copied ${LOCAL_FILE} from ${mainCheckout}.`);
    } else {
      console.warn(
        `[worktree-setup] ${source} does not exist; ${LOCAL_FILE} will hold only the per-worktree values. ` +
          'Add AUTH_SECRET and MOCK_GOOGLE_OAUTH_TEST=true to it before running the gates (see README).',
      );
    }
  }

  const basePath = path.join(here, BASE_FILE);
  if (!existsSync(basePath)) {
    console.error(`[worktree-setup] ${basePath} is missing; cannot derive the per-worktree values.`);
    process.exit(1);
  }
  const base = parseEnv(readText(basePath));
  const slot = pickSlot(
    slotOf(here),
    worktrees.filter((dir) => dir !== here).map(slotOf),
  );
  const values = computeValues(base, slot, here);
  writeFileSync(localPath, mergeLocalEnv(readText(localPath), values));

  console.log(`[worktree-setup] Wrote slot ${slot} values to ${localPath}:`);
  for (const key of ['PORT', 'POSTGRES_PORT', 'REDIS_PORT', 'COMPOSE_PROJECT_NAME']) {
    console.log(`  ${key}=${values[key]}`);
  }
  // Report a busy port; never stop the process that holds it.
  for (const key of ['PORT', 'POSTGRES_PORT', 'REDIS_PORT']) {
    if (await portInUse(Number(values[key]))) {
      console.warn(`[worktree-setup] Warning: port ${values[key]} (${key}) is already in use on this machine.`);
    }
  }
}

module.exports = { parseEnv, pickSlot, composeName, computeValues, mergeLocalEnv, MANAGED_HEADER };

if (require.main === module) {
  main().catch((err) => {
    console.error(`[worktree-setup] ${err && err.message ? err.message : err}`);
    process.exit(1);
  });
}
