# Orca Worktree Setup

**Status: Adopted**
**Date: 2026-12-06**

Work in a worktree (Orca, or any `git worktree`) runs against the **test** environment: every gate step runs
with `NODE_ENV=test`, so it reads `.env.test.local` over `.env.test`. Two worktrees that keep the defaults of
`.env.test` share host ports (3000 / 5432 / 6379) and the Docker Compose project `app-generator-test`, and
stop or overwrite each other's containers. Three files in the repo root prevent this.

| File | What it does |
|------|--------------|
| `.worktreeinclude` | Orca copies the gitignored files listed here from the main checkout into a new worktree: `.env.test.local` (holds `AUTH_SECRET`, `MOCK_GOOGLE_OAUTH_TEST`). `.env.test` is tracked, so the worktree already has it; it is listed to make the intent explicit. One path per line, no globs, no comments. |
| `orca.yaml` | `scripts.setup` runs `node scripts/worktree-setup.js`, `npm ci`, and creates `.venv` with `requirements.txt` (the gates need it). |
| `scripts/worktree-setup.js` | Writes the per-worktree values into the worktree's `.env.test.local`. |

## What `scripts/worktree-setup.js` writes

1. If the worktree has no `.env.test.local`, it copies the main checkout's (a fallback for the case where Orca
   did not apply `.worktreeinclude`). With neither, it warns that `AUTH_SECRET` and `MOCK_GOOGLE_OAUTH_TEST=true`
   must still be added (see README "Configure Local Env Files").
2. It picks a slot: the one already recorded as `WORKTREE_SLOT` in `.env.test.local`, otherwise the smallest
   number above 0 that no other worktree in `git worktree list` records. The main checkout is slot 0, and the
   script never changes it.
3. It replaces these keys in `.env.test.local` (other lines are kept), offset from the values in `.env.test`
   by `slot × 10`:

| Key | Slot 1 | Slot 2 |
|-----|--------|--------|
| `PORT`, `NEXTAUTH_URL` | 3010 | 3020 |
| `POSTGRES_PORT`, `DATABASE_URL` | 5442 | 5452 |
| `REDIS_PORT`, `REDIS_URL` | 6389 | 6399 |
| `COMPOSE_PROJECT_NAME` | `app-generator-test-wt1-<worktree dir>` | `app-generator-test-wt2-<worktree dir>` |

The database name stays `POSTGRES_DB` from `.env.test`: each worktree has its own Postgres container (its own
Compose project and volume), so the name does not need to differ.

It reports a port that is already in use, and never stops the process that holds it.

## Why nothing else had to change

Every consumer already reads these keys from the env files, with `.env.test.local` winning (see
`env-file-loading-and-local-overrides.md`): `scripts/run-e2e.js`, `scripts/run-next-start.js` and
`cypress.config.ts` read `PORT` (the server port and Cypress `baseUrl`), `prisma.config.ts` reads
`DATABASE_URL`, and `scripts/docker-compose-env.js` layers `.env.test.local` over `.env.test` for
`docker:up:test` / `docker:down:test`, so `POSTGRES_PORT`, `REDIS_PORT` (the host ports of
`docker-compose.test.yml`) and `COMPOSE_PROJECT_NAME` take effect there.

A `COMPOSE_PROJECT_NAME` exported in the shell still beats both files for `docker compose`.

## Limits

- Create worktrees one at a time: two setups running at once can pick the same slot.
- Whether an agent waits for `scripts.setup` to finish is not documented by Orca. Before starting work in a
  worktree, check that `.env.test.local` has `WORKTREE_SLOT` and that `node_modules` exists; otherwise run
  `node scripts/worktree-setup.js` and `npm ci`.
- On WSL, an Orca version with the fix for stablyai/orca#9206 is needed for the setup script to receive its
  environment variables (`ORCA_WORKTREE_PATH`). Without it the script falls back to the current directory.
- The development environment (`.env.development*`, `docker-compose.dev.yml`) is not set up per worktree.
