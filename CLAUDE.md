# my-next - App Generator

Pipeline: `code_generator/json_schema.yaml` + `prisma/schema.prisma` -> Python
generators (`code_generator/*.py`) -> TypeScript modules under `app/generated/`
and Cypress tests.

## Authoritative knowledge

When editing the schema or generators, these docs are the source of truth. If
behavior conflicts with a doc, treat the doc as wrong and fix it as part of
your change.

- `docs/knowledge/prisma-schema-conventions.md` - Prisma model rules
- `docs/knowledge/schema-yaml-configuration.md` - `code_generator/json_schema.yaml` reference
- `docs/knowledge/code-generation-custom-extensions.md` - `x-generate` extensions
- `docs/knowledge/testing-cypress.md` - generated Cypress patterns
- `docs/knowledge/architecture-overview.md` - project structure, code generation pipeline
- `docs/knowledge/multi-tenancy-and-permissions.md` - tenant isolation, auth/authz system
- `docs/knowledge/troubleshooting.md` - common errors and fixes
- `docs/knowledge/appendix/approval-flow.md` - Approval Flow System detail
- `docs/knowledge/appendix/comment-bridge.md` - Comment Bridge System detail
- `docs/knowledge/virtual-resolver-guide.md` - virtual display columns spec
- `docs/knowledge/orca-worktree-setup.md` - per-worktree ports / `COMPOSE_PROJECT_NAME` (`orca.yaml`, `scripts/worktree-setup.js`)
- `docs/knowledge/claude-code-hooks-and-agents.md` - `.claude/` hooks, `gate-runner` /
  `schema-consistency-reviewer` subagents, `learning-observer` skill
- Other `docs/knowledge/*.md` - topical references (i18n, dark mode, datagrid, timezone, etc.)

## Docker Compose Setup

Two separate Compose files manage local containers:

| File | Purpose | Containers |
|------|---------|------------|
| `docker-compose.dev.yml` | Development database | `postgres-dev` (port 5433, DB `my_next_dev`) |
| `docker-compose.test.yml` | Test containers | `postgres-test` (port 5432) + `redis-test` (port 6379) |

```bash
# Development
npm run docker:up:dev    # start postgres-dev
npm run docker:down:dev  # stop postgres-dev

# Testing
npm run docker:up:test   # start postgres-test + redis-test
npm run docker:down:test # stop test containers
```

Dev environment sets no `REDIS_URL` in `.env.development`, so `getRateLimiter()` falls back to the in-memory rate limiter automatically. Redis is only required for E2E tests and Redis adapter unit tests.

### Working in a worktree (Orca)

Worktree work uses the test environment. Orca's `orca.yaml` setup runs `scripts/worktree-setup.js`, which writes
this worktree's own `PORT` / `POSTGRES_PORT` / `REDIS_PORT`, URLs and `COMPOSE_PROJECT_NAME` into `.env.test.local`
(see `docs/knowledge/orca-worktree-setup.md`).

- Before starting, check that `.env.test.local` has `WORKTREE_SLOT` and that `node_modules` and `.venv` exist;
  otherwise run `node scripts/worktree-setup.js`, `npm ci` and create `.venv` from `requirements.txt`.
- Never hard-code a port, database URL or compose project name; read them from the env files.
- If a port is in use, report it; do not stop the other process.

## Task classification

Every request is one of six types. Identify the type before touching anything;
if unclear, ask. Each type has its own completion gate.

### generate-schema

Edits restricted to `prisma/schema.prisma`, `code_generator/json_schema.yaml`,
and `docs/knowledge/*.md`. Python generators and existing (non-generated) TypeScript
are **unchanged**.

Use `/generate-schema` slash command.

### update-generator

Adds or modifies Python generators (`code_generator/*.py`) or templates
(`code_generator/templates/`). May include a schema update. Document new behavior
under `docs/knowledge/`.

Use `/update-generator` slash command.

### add-component

Adds or updates a UI component (non-generated TypeScript/React). Always create or
update the corresponding component test.

Use `/add-component` slash command.

### update-code

Updates non-generated TypeScript, configuration, or framework integrations (other
than UI components). May include build config, middleware, auth, etc.

Use `/update-code` slash command.

### update-docs

Changes documentation only: the paths CI treats as docs-only (`docs/**` except
`docs/consumer-commands/**`, `README.md`, `README_ja.md`, `CHANGELOG.md`, `CLAUDE.md`,
`LICENSE`). `AGENTS.md`, `.claude/**`, `.codex/**` and `docs/consumer-commands/**` are
update-code. The gate's first step checks the scope mechanically.
See `docs/knowledge/update-docs-gate.md`.

Use `/update-docs` slash command.

### investigate

Reading code, answering "how does X work?", or proposing solutions. **No** edits
to source files, no commands run.

Use `/investigate` slash command.

## Gate matrix

The canonical gate of each task type is the `## Completion gate` section of
`.claude/commands/<type>.md` (`gate-runner` runs exactly that). This table summarizes it.

| Task type        | lint | pytest | vitest | build + checks | e2e API | e2e UI | audit | readme-sync | other |
|------------------|:----:|:------:|:------:|:--------------:|:-------:|:------:|:-----:|:-----------:|-------|
| generate-schema  | ✓    | ✓      | ✓      | ✓              | ✓       | named  | npm   | ✓           |       |
| update-generator | ✓    | ✓      | ✓      | ✓              | ✓       | ✓      | npm + pip | ✓       | tsc fixture gates, Semgrep; fixture E2E gates and mobile Playwright (path-triggered) |
| add-component    | ✓    | ✓      | ✓      | ✓              | ✓       | named  | npm   | ✓           |       |
| update-code      | ✓    | ✓      | ✓      | ✓              | ✓       | named  | npm   | ✓           |       |
| update-docs      | -    | ✓      | -      | -              | -       | -      | -     | ✓           | docs-only scope check (first) |
| investigate      | -    | -      | -      | -              | -       | -      | -     | -           |       |

- **build + checks**: `npm run test:e2e:build` (docker:up:test + generate-code + db:push + db:generate +
  db:seed-baseline + build), then `check:generated`, `check:security-matrix`, `check:handwritten-routes`
- **e2e API**: `npm run test:e2e:cy:api`; **e2e UI**: `npm run test:e2e:cy:ui`
- **named**: `npm run test:e2e:cy:spec -- <spec> ...` runs only when the task names failing Cypress specs
  (for example UI specs that failed in CI) or quotes a CI log naming them; when CI failed but no spec can
  be identified, ask. See `docs/knowledge/testing-cypress.md` "Re-running named specs".
- **docs-only scope check**: `npm run check:docs-only`
- Lint runs first, before generate-code (`docs/knowledge/lint-gate-must-match-ci-precondition.md`).
- Each gate runs in the `### Run order` of its command file (cheap checks first), each step through
  `python3 scripts/gate_plan.py run <type> <step>`. After a fix, `python3 scripts/gate_plan.py plan <type>`
  says which steps must run again; the rest carry over. See `docs/knowledge/gate-reverification.md`.

## Common rules

1. `npm run lint` must pass (every task type whose gate includes it; not update-docs or investigate).
2. If a gate step fails: investigate root cause → fix → re-run until it passes.
3. Always maintain compatibility between Prisma schema and JSON schema.
4. Follow model and field naming conventions (e.g., no models ending with `_detail`).
   See `docs/knowledge/prisma-schema-conventions.md`.
5. Follow the docs (`docs/knowledge/` is the source of truth).
6. If you discover a new rule or useful skill, update the rule/skill documentation
   (the `learning-observer` skill says where it goes and when to propose instead of apply).
7. Read the docs before acting: at minimum CLAUDE.md, and relevant `docs/knowledge/` files.

## Debug priority

| Failure              | Investigate in this order                                          |
|----------------------|--------------------------------------------------------------------|
| Code generation fails | 1. schema (check undocumented implicit rules) → 2. generator bug |
| Build fails          | 1. config → 2. schema → 3. code bug (VCS-managed and generated)  |
| Test fails           | 1. generated test code bug                                         |
| Other test fails     | 1. generation logic missing a case → 2. product code bug           |

## When a gate step fails

- Failure caused by your change → fix it and re-run.
- `generate-code` fails but `npm run migrate:reset:test` + `npm run db:generate` would
  succeed and the non-generated code is correct → **stop and report**: there is a
  generator/web inconsistency that needs separate attention.
- Environmental failure (network, missing OS package, hardware) → report and ask for
  direction.

## Skip = fail

A skipped test is a failed test unless the user has explicitly approved
skipping it.

## Permanent Rules

### Raw SQL
Use Prisma's query builder or the service layer. `$queryRawUnsafe` / `$executeRawUnsafe` / `Prisma.raw`
are always forbidden; a tagged-template `$queryRaw` / `$executeRaw` is allowed only where the query builder
cannot express the query, with every value bound through `${}` and an entry in
`code_generator/check_generated_allowlist.yaml` stating why. See `docs/knowledge/raw-sql-policy.md`.

### Starting test server with different ports
Start server for test execution using ports that are different from existing ones. Don't kill or restart existing ones. 

### Don't overwrite / delete stub files generated once
Files such as `lib/{entity}/virtual_resolvers.ts` are generated by `generate-code` only once and not overwritten later. Don't try to delete them or make `generate-code` overwrite them. Custom logic may be included there.

### Template MUI Import Rule (all agents)

**Templates (`*.jinja2`) MUST NOT import from `@mui` directly.**
Use wrapper components from `components/ui/` or `components/_standard/` only.

- AP-6 exceptions apply to wrapper *implementations* and provider files only
  (`components/ui/**`, `components/_standard/**`, `app/layout.tsx`,
  `app/[locale]/providers.tsx`) — these are NOT templates.
- No template may contain a line matching `from '@mui` or `from "@mui`.
- Adding a new MUI component = add a wrapper first, then use the wrapper in the template.

**Enforcement (mandatory gate):**
  pytest code_generator/tests/test_template_mui_imports.py
SKIP = FAIL. Gate runs as part of every code change that touches templates.

History: cmd_170 initial cleanup → cmd_358 hardened with mechanical gate after
post-170 regression (split_action_section / form_upsert / bridge_grid / ImportModal).

## Security (hand-written code)

Rules for routes, Server Actions and services you write in an app:

1. **Use the wrappers.** Authenticate with `authenticate()`, check the permission with `requireApiPermission()` /
   `requireApiRecordPermission()` (`lib/api-auth.ts`) and rate-limit with `getRateLimiter()` in every route.
   `npm run check:handwritten-routes` flags a writing route without them.
2. **Write entity rows only through the checked entry points** in `lib/<entity>/checked.ts`
   (`checkedAdd<Entity>`, `checkedUpdate<Entity>`, `checkedDelete<Entity>`), which check the permission and the
   organization before they call the service. Never call `lib/<entity>/service.ts` directly (it checks nothing) and
   never write with a direct `prisma.<model>.create/update/delete`. `npm run check:handwritten-routes` flags a direct
   write in hand-written code unless the file is listed under `direct_writes` with a reason; `npm run check:generated`
   covers generated code.
3. **Add a security matrix test for every new route**: an actor without the permission and an actor from another
   organization, with `expectDeniedFor` and a `security-cell:` marker; `npm run check:security-matrix` checks the claims.

See `docs/knowledge/security-test-helpers.md`, `docs/knowledge/security-test-matrix.md` and the
`security-test-matrix` skill (`.claude/skills/`).

## Sanity check

Before stopping, review the change and answer:

- Does this match the original request?
- Are there missing edge cases?
- Could this break anything else?

Report the result explicitly.
