/* eslint-disable @typescript-eslint/no-require-imports */
'use strict';
// Runs only the named Cypress specs against a production build, the same way test:e2e:cy:api runs the API
// specs (scripts/run-e2e.js starts `test:e2e:start` on PORT from .env.test). Used to re-run the specs that
// failed, typically UI specs that failed in CI. Needs a finished `npm run test:e2e:build`.
//
//   npm run test:e2e:cy:spec -- cypress/e2e/import_modal.cy.ts cypress/e2e/mobile/layout.cy.ts
//   npm --prefix app-generator run test:e2e:cy:spec -- cypress/e2e/<spec>.cy.ts   (from a consumer repo)
//
// Fails closed: no spec, a path outside cypress/e2e/, or a path that does not exist exits 1 instead of
// running nothing or the whole suite. See docs/knowledge/testing-cypress.md "Re-running named specs".
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const SPEC_ROOT = 'cypress/e2e/';
// The spec list goes into a shell command line (start-server-and-test runs it with shell: true),
// so only plain path characters are accepted.
const SAFE_PATH = /^[A-Za-z0-9_./-]+$/;

function fail(message) {
  console.error(`[run-e2e-spec] ${message}`);
  console.error('[run-e2e-spec] Usage: npm run test:e2e:cy:spec -- cypress/e2e/<spec>.cy.ts [more specs or directories]');
  process.exit(1);
}

const specs = process.argv.slice(2).flatMap((arg) => arg.split(',')).map((s) => s.trim()).filter(Boolean);
if (specs.length === 0) fail('No spec given.');

for (const spec of specs) {
  if (!SAFE_PATH.test(spec)) fail(`Unsupported characters in "${spec}" (glob patterns are not accepted; name files or directories).`);
  const normalized = spec.replace(/\/+$/, '');
  if (path.posix.normalize(normalized) !== normalized || !normalized.startsWith(SPEC_ROOT) || normalized.includes('..')) {
    fail(`"${spec}" is not a normalized path under ${SPEC_ROOT}.`);
  }
  if (!fs.existsSync(path.join(process.cwd(), normalized))) {
    fail(`"${spec}" does not exist. Generated specs exist only after \`npm run test:e2e:build\` (generate-code).`);
  }
}

const result = spawnSync(
  process.execPath,
  [path.join(__dirname, 'run-e2e.js'), 'test:e2e:start', `cypress run --browser chromium --spec "${specs.join(',')}"`],
  { stdio: 'inherit', env: process.env }
);
process.exit(result.status ?? 1);
