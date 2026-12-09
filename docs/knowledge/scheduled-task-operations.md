# Operating the x-scheduled-task mechanism (Vercel and GCP)

`x-scheduled-task` declares a recurring, filtered row-scan + per-row handler
call on any entity. Declaring the key in `code_generator/json_schema.yaml`
is not enough by itself for anything to actually run — this doc is the
operational half: what generate.py produces, what has to be true outside
the repo for it to fire, and how to tell whether it's actually firing.

A task can be started three ways, and all three go through one shared
completion-record guard (see "Completion records and the run guard"):

- the generated HTTP route, called by Vercel Cron or any external scheduler;
- `npm run task:run -- <task_id>`, one task, run directly against the database;
- `npm run task:run-all`, every task in `depends_on` order, run directly
  against the database. This is the intended nightly trigger for tasks that
  declare `depends_on` (see "Running tasks directly: `task:run` and
  `task:run-all`").

There is a second, entity-agnostic mode — top-level `x-scheduled-tasks`
(plural) — for operations that don't fit a single-entity filtered row scan.
See "Bulk mode" below; everything else on this page (the route, auth,
`CRON_SECRET`, the system actor, the Vercel/GCP mechanics) applies
identically to both modes, since they share one dispatcher route and one
registry.

## What gets generated

For every entity that declares `x-scheduled-task`:

- `lib/{entity}/service_scheduled.ts` — regenerated every `generate-code` run.
  Selects rows matching the declared filter (`expires_at_before_now` and/or
  `status_in`) and calls the configured handler once per row, each in its own
  transaction.
- `lib/{entity}/service_scheduled_handler.ts` — **GENERATED ONCE** (safe to
  hand-edit). The actual side effect. Ships as a `// TODO` stub; nothing
  happens until this is filled in.

For every top-level `x-scheduled-tasks` (bulk) entry:

- `lib/scheduled-tasks/{task_id}/service_scheduled.ts` — regenerated every
  `generate-code` run. No row selection: calls the configured handler once,
  directly, with the system actor id.
- `lib/scheduled-tasks/{task_id}/service_scheduled_handler.ts` — **GENERATED
  ONCE** (safe to hand-edit). Ships as a `// TODO` stub; nothing happens
  until this is filled in — same write-once contract as the row-scan
  handler stub above, just with a `(systemActorId)` signature instead of
  `(tx, entityId, systemActorId)` (no row/transaction to hand it).

Fixed, task-count-independent (regenerated every run regardless of how many
tasks — either mode — declare a key):

- `lib/scheduled-tasks/registry.ts` — maps every declared `task_id`, from
  either mechanism, to its `run()` function. The registry and the route
  below are unaware which mode produced any given entry.
- `lib/scheduled-tasks/dependencies.ts` — `TASK_DEPENDENCIES` (`task_id` to
  its declared `depends_on` predecessors) and `TASK_INTERVALS` (`task_id` to
  its `interval` cron string, or `null`), in schema declaration order.
- `lib/scheduled-tasks/run-guard.ts` — the completion-record guard every run
  goes through. Without any declared task it is a stub that references no
  table, so the route and scripts still compile.
- the `scheduled_task_run` model and `ScheduledTaskRunStatus` enum, appended
  to `prisma/schema.prisma` only when at least one task is declared.
- `app/api/scheduled-tasks/[task]/route.ts` — the one HTTP endpoint that
  dispatches to `TASK_REGISTRY[task]`.
- `vercel.json`'s `crons` array (Vercel path only — see below).

Hand-authored, not generated (schema-independent, so `generate.py` never
touches them):

- `lib/scheduled-tasks/system-actor.ts` — the fixed lookup email for the
  scheduled-task system actor (see "Who does a scheduled write belong to"
  below).
- `lib/scheduled-tasks/run-all.ts` — the pure planning logic behind
  `task:run-all`: dependency ordering, the "is this task due tonight" check
  and exit-code mapping.
- `scripts/scheduled-task-run.ts` — the entry point behind `task:run` and
  `task:run-all`.
- `scripts/seed-baseline.ts` — upserts that system-actor user.

## Bulk mode (`x-scheduled-tasks`, top-level)

Entity-level `x-scheduled-task` requires a `filter` (`expires_at_before_now`
and/or `status_in`) and always scans exactly one entity's rows. That doesn't
fit an operation that spans many entities/tables, or an entire table with no
filter at all — a full demo-data reset was the motivating case (see
`docs/knowledge/seed-demo-data.md` in a consumer schema that declares one).
`x-scheduled-tasks` is a top-level, plural sibling key for exactly that
shape:

```yaml
x-scheduled-tasks:
  - task_id: demo_reset
    handler: resetDemo
    interval: "0 3 * * *"
```

No `filter` key — bulk mode never selects rows itself; `validate.py` rejects
one if present, precisely because it would silently do nothing (there is no
row scan to apply it to). If a bulk task genuinely needs to filter
something, do that filtering inside the handler itself.

`handler` is still a plain TypeScript identifier — the exported function
name in `lib/scheduled-tasks/<task_id>/service_scheduled_handler.ts` — but
its signature is `(systemActorId: string) => Promise<void>`, not
`(tx, entityId, systemActorId)`: there is no matched row and no per-row
transaction to hand it.

**Business logic still lives outside the generator.** The generated
`service_scheduled.ts` for a bulk task does nothing but import and call the
configured handler — the dispatch file never inlines business logic itself,
same contract as the row-scan variant. The hand-edited handler stub is the
thin layer a consumer wires up; if the actual work already exists elsewhere
(a standalone script, a Server Action), the stub should import and call
that, not reimplement it:

```ts
export async function resetDemo(systemActorId: string): Promise<void> {
  const { main } = await import('@/scripts/reset-demo');
  await main();
}
```

**Reserved task ids.** Two `task_id`s get a working handler instead of the
`// TODO` stub (still written once, so an edit survives regeneration):

| `task_id` | What the handler does | Requires |
|---|---|---|
| `attachment_orphan_cleanup` | deletes uploads never attached to a record, older than 24 hours (`docs/knowledge/attachment-storage.md`) | — |
| `payment_reconciliation` | settles `x-payment` records whose Stripe webhook never arrived, from what Stripe reports for each session (`docs/knowledge/stripe-payment-integration.md`, Issue #789) | an entity declaring `x-payment: true`; `validate.py` refuses the task otherwise |

**Namespace and limits are shared with entity-level tasks.** `task_id` must
be unique across both mechanisms (one registry key, one URL segment); the
Vercel 100-cron-jobs-per-project limit below counts entity-level and
top-level tasks together, not as two separate budgets.

## Declaring ordering between tasks (`depends_on`)

`depends_on: [task_id, ...]` is an optional key on both entity-level
`x-scheduled-task` and top-level `x-scheduled-tasks` entries, naming other
`task_id`s (from either mechanism — they share one namespace) that this
task is declared to run after:

```yaml
x-scheduled-tasks:
  - task_id: payment_allocation
    handler: allocatePayments
    interval: "15 17 * * *"
  - task_id: dunning_and_grace
    handler: runDunning
    interval: "30 17 * * *"
    depends_on: [payment_allocation]
```

**The key is enforced twice.** At generate time the graph is validated (below).
At run time every path that runs a task checks that each predecessor has a
usable completion record for the same business date, and refuses to run the
task otherwise (see "Completion records and the run guard"). `task:run-all`
additionally orders its pass so predecessors run first.

**The key only takes effect when it is declared.** A schema that declares no
`depends_on` anywhere generates a graph with no edges, so nothing waits on
anything: every task runs independently, in declaration order under
`task:run-all`. A consumer that wants ordering has to declare `depends_on`
in its own schema.

`generate-code` validates the `depends_on` graph and fails closed —
loudly, at generation time, never silently — on:

- **Self-dependency**: a `task_id` naming itself.
- **Dangling reference**: naming a `task_id` not declared anywhere in
  `x-scheduled-tasks`/`x-scheduled-task` (a typo, or a stale reference to a
  removed/renamed task).
- **Cycle**: any `task_id` reachable from itself by following `depends_on`
  edges, however many hops long.

A straight chain (`a` depends on nothing, `b` depends on `a`, `c` depends
on `b`, ...) is a valid, ordinary use of this key — it is how strict
one-at-a-time ordering across a set of tasks is expressed, with no separate
"serialize these" mechanism needed.

## The `interval` key

`interval` is optional on both entity-level `x-scheduled-task` and
top-level `x-scheduled-tasks` entries. When present it must be a non-empty
five-field cron string.

- **Vercel**: an entry with `interval` gets a `vercel.json` `crons` entry; one
  without gets none, so **nothing invokes it on its own**.
- **`task:run-all`**: `interval` says when a task is *due*, not when to
  invoke it (see "Which tasks run tonight"). A task without one is due every
  night.

`generate-code` cannot check whether the deployment actually runs
`task:run-all` on a schedule — that is a deploy-time fact, not a schema-time
one. **If `task:run-all` is not started every night, an interval-less task is
silently inert.** Before relying on an interval-less task, confirm that
something (Cloud Scheduler, an operator cron, a CI schedule) starts
`task:run-all` nightly.

## The business date

Every scheduled-task path (the run guard, `task:run-all` and its `not_due`
check, the admin page's default date, `GET /api/scheduled-task-runs` without
`date`) reads the business date from `app_setting` through one function,
`getBusinessContext()` in `lib/business-date.ts`. Scheduled tasks are
tenant-wide, so they read the tenant-wide default row (`organization_id` NULL).

| `app_setting` row | Business date |
|---|---|
| `is_pinned` true | the stored `business_date` (`YYYY-MM-DD`), whatever the clock says |
| `is_pinned` false | today's date in the row's `timezone`; `business_date` is not read |
| no row | today's date in UTC |

`business_date` is required while `is_pinned` is true (the save is refused
otherwise). While `is_pinned` is false it is not checked and never read: today's
date in the row's `timezone` wins. Callers that work for one
organization pass its id: the organization's own row is used when it has one,
otherwise the default row.

The same time zone decides where a day starts for a task's `interval`: the
cron expression is evaluated in the row's zone, not in UTC.

**A pinned date does not advance.** While `is_pinned` is true every night has
the same business date, so a daily task reports `already_succeeded` from the
second night on, until the date is changed (or the row is unpinned). That is
what pinning means.

**Two different knobs.** `TASK_RUNNER_TIME_ZONE` only decides *when* the
Cloud Scheduler job starts the Job. `app_setting.timezone` decides *which date*
that start counts as. With the default `TASK_RUNNER_SCHEDULE="0 2 * * *"`,
`TASK_RUNNER_TIME_ZONE=Asia/Tokyo` and `app_setting.timezone` set to Asia/Tokyo,
the 02:00 JST start gets the Tokyo date; with `app_setting.timezone` left at
`utc` it gets the UTC date, which is the previous day's.

## Completion records and the run guard

Every run of a task, from any of the three entry points, goes through
`runScheduledTask` in `lib/scheduled-tasks/run-guard.ts`. It reads and writes
one `scheduled_task_run` row per `(task_id, business_date)`; the business
date is the one the App Setting row resolves to (see "The business date").

| Column | Meaning |
|---|---|
| `task_id`, `business_date` | Unique together — the row's identity |
| `status` | `running`, `succeeded`, `failed` or `not_due` |
| `started_at`, `finished_at` | When the run began and ended |
| `error_message` | The handler's error message (first 2000 characters), on `failed` |

For each call the guard decides, in this order:

1. A `succeeded` record exists for the business date: **`already_succeeded`**,
   nothing runs. A duplicate delivery is a no-op.
2. A `running` record exists: **`already_running`**, nothing runs. A `running`
   row is either a live concurrent run or a run that crashed before writing a
   terminal status; nothing can tell which, so only `task:run <task_id>` takes
   it over.
3. A declared predecessor has no `succeeded` (or `not_due`) record for the
   business date: **`blocked`**, nothing runs and no record is written. A
   predecessor that was `not_due` tonight counts as satisfied — otherwise a
   daily task behind a weekly one would be blocked six nights in seven.
4. Otherwise the row is claimed as `running`, the handler is called, and the
   row becomes `succeeded`, or `failed` with the error message. A `failed`
   record is retried by the next call for the same business date.

The record is written around the whole handler call, not inside any per-row
transaction: a row-scan task's work spans many independent transactions, so
there is no single one the completion write could share. Handlers therefore
still need to be idempotent (a crash between the handler finishing and the
`succeeded` write leaves a `running` row and a re-run possible).

The generated HTTP route maps the outcomes to status codes: `succeeded` and
`already_succeeded` return 200 (`{ ok, task, outcome }`), `blocked` and
`already_running` return 409, and a handler failure is recorded and then
returns the same 500 as before.

`running` records are only taken over by `task:run <task_id>`, never by the
HTTP route or by `task:run-all`.

**Consumer migration.** The `scheduled_task_run` table is created by the
generated Prisma schema. The generator does not write a migration for it;
a consumer writes that migration when it deploys (the same cadence as any
other schema change), not on every generator bump. Test databases pick the
table up through `db:push`. A consumer that declares no task gets no table.
`scripts/check-migrations-match-schema.sh` reports a migration that is still
missing (see `migration-schema-check.md`).

This holds for every model the generator injects, not only models written in the consumer's schema: `scheduled_task_run`
and `ScheduledTaskRunStatus` appear in `prisma/schema.prisma` without a line in the consumer's schema file. Because
`db:push` creates them, a test environment hides a missing migration; a deployment that runs `migrate deploy` does not,
and every scheduled task then fails with `The table public.scheduled_task_run does not exist in the current database`.
Before the first deployment of a consumer that declares a task, confirm that its migrations create the table and the enum,
for example by applying them to an empty database and running `prisma migrate diff --from-migrations prisma/migrations
--to-schema-datamodel prisma/schema.prisma --shadow-database-url <scratch database>` (empty output means no drift).

## Admin page: run status, why a task did not run, and recovery

When the schema declares a scheduled task, `generate-code` also writes an admin
page at `/scheduled_task_run` (sidebar entry "Scheduled Task Run") over the
`scheduled_task_run` table:

- `app/[locale]/scheduled_task_run/page.tsx`, `actions.ts` and
  `components/scheduled_task_run/ScheduledTaskRunTable.tsx`;
- `lib/scheduled-tasks/admin.ts`, the data access and the three actions;
- `app/api/scheduled-task-runs/route.ts` and
  `app/api/scheduled-task-runs/[task]/[action]/route.ts`, the REST form of the
  same overview and actions (see "REST routes" below).

Without a declared task none of these exist, like the table itself.

**What it shows.** One row per declared task for a chosen business date
(default: the current business date; pick another with the date field or `?date=YYYY-MM-DD`),
including tasks that have no record yet: status, started/finished time, the
recorded message, and a "Why" column.

| Status | Meaning | Why |
|---|---|---|
| Running | a `running` record younger than the stuck threshold | Already running |
| Stuck | a `running` record older than the threshold | Running for too long; it may have crashed |
| Succeeded / Failed | the stored status | (message column carries the error) |
| Not due | a `not_due` record written by `task:run-all` | Not due tonight |
| Blocked | no record, and a declared predecessor has no `succeeded`/`not_due` record | Waiting for the named predecessor(s) |
| Not run yet | no record, nothing holding it back | Has not been run for this date |

Below the table, failed and stuck records of **other** business dates are
listed, newest first (at most 100), so a failure from last week is not lost
just because the date field points at today.

**Who can use it.** Only members of the `ScheduledTaskRunner` role, the same
role that gates the generated HTTP route: grant it through the Role management
UI. Anyone else sees a "you need the role" message and no sidebar entry, an
Administrator included. The Server Actions re-check the role themselves.

**Actions** (each writes an `audit_log` row: `scheduled_task_run.rerun` /
`.resolve` / `.skip`, with the operator, task, business date and reason):

| Action | Available for | Effect |
|---|---|---|
| Rerun | Failed, Stuck, Not due, Blocked, Not run yet | Runs the handler for the **recorded** business date (not today) through the same guard as any run, so a predecessor that has not succeeded still blocks it. A stuck `running` record is taken over. The handler runs inside the request, like a call to the HTTP route. |
| Mark resolved | Failed, Stuck | Sets the record to `succeeded` without running anything, which releases successors waiting on it. The previous error is kept in the message. |
| Skip | Failed, Stuck, Not due, Blocked, Not run yet | Records `succeeded` with no work done. A reason is required and is stored in the message (`Skipped: <reason>`). Works where no record exists, which is how a task that cannot run is stepped over. |

Nothing is offered for a `succeeded` or a fresh `running` record. Mark resolved
and skip both make the record `succeeded`; they differ in that skip also
covers a task with no record, and requires a reason.

**Rerun runs in the app, with the app's environment.** When the tasks
normally run somewhere else — the app on Vercel and the tasks on the GCP
task-runner Job — a Rerun from this page has only the app's environment
variables and the app's credentials, not the Job's. A task that needs values
only the Job holds (for example `AUDIT_LOG_GCS_*` and the bucket grant of the
Job's service account) fails again the same way. In that layout, rerun by
starting the Job and use Mark resolved / Skip here for the old record; see
"Rerunning a failed task" in `gcp-task-runner-operations.md`.

**REST routes.** A native client reads the same overview and runs the same
actions over HTTP. The routes are thin: the overview comes from the page's own
loader (`loadAdminOverview`) and every action goes through
`performOperatorAction` in `lib/scheduled-tasks/admin.ts`, the function the
Server Actions call, so input validation, the guard a rerun passes through and
the `audit_log` row are the same code. Web behavior is unchanged.

| Route | Purpose |
|---|---|
| `GET /api/scheduled-task-runs[?date=YYYY-MM-DD]` | The overview for a business date (default: the current business date) |
| `POST /api/scheduled-task-runs/{task}/rerun` | Rerun, body `{ "business_date": "YYYY-MM-DD" }` |
| `POST /api/scheduled-task-runs/{task}/resolve` | Mark resolved, body `{ "business_date": "...", "reason": "..." }` (reason optional) |
| `POST /api/scheduled-task-runs/{task}/skip` | Skip, body `{ "business_date": "...", "reason": "..." }` (reason required) |

The overview response is `{ business_date, settings: { stuck_after_minutes,
predecessor_recheck_minutes }, rows, attention }`. Each row in `rows` (one per
declared task) and in `attention` (failed or stuck runs of other dates) is
`{ task_id, business_date, status, started_at, finished_at, message,
blocked_by, interval, actions: { rerun, resolve, skip } }`, with `status` one of
`running`, `succeeded`, `failed`, `not_due`, `stuck`, `blocked`, `pending` (the
table above), and `actions` the buttons the page would offer.

Authentication is `authenticate()`: a mobile access token or an `X-API-Key`
(not a session cookie). The caller must also hold the `ScheduledTaskRunner`
role, the same check as the page and the Server Actions; an Administrator
without the role is refused. An action returns `{ ok: true, outcome? }` or
`{ ok: false, code, detail? }` with the codes of the Server Actions:

| HTTP status | Meaning |
|---|---|
| 200 | Done |
| 400 | `BAD_INPUT` (missing or invalid `business_date`, or an invalid `date` query on the overview) or `REASON_REQUIRED` |
| 401 | No or invalid credential |
| 403 | Authenticated, but without the `ScheduledTaskRunner` role |
| 404 | `UNKNOWN_TASK`, or an action other than `rerun`, `resolve`, `skip` |
| 409 | `NOT_ALLOWED` (the record's state does not allow it), `BLOCKED` (a predecessor has not succeeded) or `RUNNING` |
| 500 | `FAILED` (the handler threw; `detail` carries its message) or `NO_ACTOR` |

The routes sit beside, not under, `/api/scheduled-tasks/{task}`: that route
starts a run (cron or an operator) and keeps its own authentication.

**Operational settings.** Two nullable columns on the tenant-wide default
`app_setting` row (`organization_id` NULL), edited through the App Setting UI
with no regeneration:

| Column | Default when NULL | Read by |
|---|---|---|
| `scheduled_task_stuck_after_minutes` | 60 | the admin page, to call a `running` record stuck |
| `scheduled_task_recheck_minutes` | 5 | nothing yet |

`scheduled_task_recheck_minutes` is stored for a predecessor wait/recheck, but
the guard does not wait: a task behind an unmet predecessor is reported
`blocked` and retried on the next run. Nothing reads the column today.

**Consumer migration.** The two `app_setting` columns are added to the base
`prisma/schema.prisma`; a consumer writes that migration when it deploys, like
any other schema change. Test databases pick them up through `db:push`.

**Consumer migration for the business date.** `app_setting.business_date` is
nullable. A database created before this change runs
`scripts/migrations/06_app_setting_business_date_optional.sql` once (makes the
column nullable and clears the date of every unpinned row; safe to repeat)
before regenerating against this version. Test databases pick the change up
through `db:push`. `npm run test:business-date-migration` runs the script on a
scratch database built from the previous schema and checks that no difference
from `prisma/schema.prisma` remains. A consumer that kept a copy of
`scripts/seed-baseline.ts` stops writing `business_date` on the default row, and
a consumer that has its own `lib/app_setting/service_validation_custom.ts` merges
`validateBusinessDateFields` (from `lib/business-date-core.ts`) into it.

**Not covered.** The page has no pagination beyond the 100-row attention list
and does not change the ordering rules or the completion-record model.

## Running tasks directly: `task:run` and `task:run-all`

```sh
npm run task:run -- <task_id>   # one task
npm run task:run-all            # every task, in depends_on order
```

Both run the handlers inside the calling process against the configured
`DATABASE_URL`; they do not call the deployed app's HTTP route, so
`CRON_SECRET` and the `ScheduledTaskRunner` role play no part. Both need the
system-actor user that `db:seed-baseline` creates in the target database
(see "Who does a scheduled write belong to") and stop with an error if it is
missing.

For staging or production, reuse the seed wrapper's environment loading and
`--prod` / `DRY_RUN` handling rather than a second script:

```sh
SEED_COMMAND=task:run-all ./scripts/vercel-seed.sh [--prod]
```

For a nightly trigger on GCP, see "Nightly trigger: Cloud Scheduler + a
minimal Cloud Run Job". Replacing its image, running staging by hand and
deleting the resources are in `gcp-task-runner-operations.md`.

A handler may call anything the deployed app can call (payment gateways,
email, third-party APIs). Run outside the deployed app, **every env var those
handlers read must be present in the environment that runs `task:run` /
`task:run-all`**, not just `DATABASE_URL`.

### Which tasks run tonight

`task:run-all` walks every declared task in dependency order (Kahn's
algorithm; ties between independent branches resolve in schema declaration
order, so the order is the same on every run). For each task:

- a task with no `interval` is always attempted;
- a task with an `interval` is **due** once a cron occurrence has passed since
  its last `succeeded` record, and one that has never succeeded is due
  immediately. A task that is not due gets a `not_due` record and is skipped;
- a due task goes through the guard, so one that already succeeded tonight
  reports `already_succeeded` and does not run again.

The comparison is by calendar day of the business date, and the cron
expression is evaluated in the business date's time zone (`app_setting.timezone`;
UTC when there is no row). A weekly task is picked up on the night its schedule
falls; after a long stop it runs once to catch up rather than once per missed occurrence.

A failed task does not stop the pass. Independent branches still run, and a
task downstream of the failure is reported `blocked` by the guard's
predecessor check. Running `task:run-all` again the same night retries the
failed task and then runs what was blocked behind it; tasks that already
succeeded are not run twice.

### Exit codes

| Command | Code | Meaning |
|---|---|---|
| `task:run` | 0 | Succeeded, or already succeeded for tonight |
| | 1 | The handler threw |
| | 2 | Blocked by a predecessor, or a run is already in progress |
| | 64 | Usage error, or unknown `task_id` |
| `task:run-all` | 0 | Every task succeeded, already succeeded, or was not due |
| | 1 | Any task failed, was blocked, or already had a run in progress |
| | 64 | Usage error |

A `not_due` skip on its own never makes `task:run-all` exit non-zero.

`not_due` records are written only by `task:run-all`. A task started through the
HTTP route on a night `task:run-all` did not run has no `not_due` record for a
weekly predecessor, so it is blocked by that predecessor's missing record.

`task:run <task_id>` is the operator's explicit rerun: it takes over a stale
`running` record and retries a `failed` one, but still refuses to run ahead of
an unsatisfied predecessor.

## Nothing calls this unless something outside the repo calls it

The generated route is a passive HTTP endpoint, and `task:run-all` is a
command. No generated artifact invokes either on a schedule by itself.
Something external has to call `GET /api/scheduled-tasks/<task_id>` (or
`POST` — both are accepted, see below) on the declared `interval`, or start
`task:run-all` every night. Which external caller that is depends on the
deploy target.

## Vercel path (default)

### `generate-code` writes `vercel.json`'s `crons` — into its own working tree

`generate.py` writes one `crons` entry per `x-scheduled-task` entity into
`vercel.json`:

```json
{ "path": "/api/scheduled-tasks/<task_id>", "schedule": "<interval>" }
```

`vercel.json` at the app-generator submodule root is the file Vercel
reads: consumer Vercel projects have their **Root Directory** project
setting pointed at `app-generator/` (`scripts/vercel-setup.sh`'s Root
Directory step sets this), so Vercel resolves `vercel.json` relative to
that submodule, not the consumer repo's own root.

Only the `crons` key is generator-owned. `framework`/`buildCommand`/
`regions` (and anything else a human adds) are read back verbatim and left
untouched on every run — `crons` is fully replaced, not merged, so removing
an `x-scheduled-task` declaration from the schema also removes its cron
entry, the same "no orphaned entries" contract `lib/scheduled-tasks/
registry.ts` already has.

**The write lands in the local working tree of the submodule, not in a
commit.** app-generator's committed `vercel.json` has no `crons` key, and a
consumer does not commit changes into the submodule. Whether the crons
reach Vercel therefore depends on how the deployment is made (Issue #1490):

| Deploy path | `vercel.json` Vercel receives | Crons registered |
|---|---|---|
| Vercel CLI upload (`scripts/vercel-deploy.sh`, `vercel deploy`) from a working tree where `generate-code` has run | The uploaded working-tree file, with `crons` | Expected: the CLI uploads the submodule's files as they are on disk. Not confirmed here; check the dashboard after the first such deploy. |
| Git-provider deploy (push to the connected repository) | The committed submodule file, without `crons` | **No.** Observed on a consumer: the dashboard listed no scheduled jobs and no task ever ran, although `vercel-build` runs `generate-code` and rewrites the file during the build. Do not rely on that build-time rewrite. |

A consumer deployed from the Git provider needs another caller for its
tasks: the GCP task-runner (`scripts/gcp-task-runner.sh`, "Nightly trigger:
Cloud Scheduler + a minimal Cloud Run Job" below) is the documented one.
Check after any change of deploy path: Vercel dashboard → project → Cron
Jobs (or Schedules) must list one entry per task. An empty list means
nothing runs the tasks — and on an app with `audit_log`, that
`audit_log_ensure_partitions` never runs, so next month's rows pile up in the
default partition (see "Recovering when the default partition already holds
a month's rows" in `audit-log-append-only.md`).

Vercel now also offers **Schedules**, which replace Cron Jobs for new
scheduled work (static entries under `schedules` in `vercel.json`, or created
at runtime with `@vercel/schedules`; existing `crons` keep working). The
generator writes `crons` only; it does not write `schedules`.

**Do not** place a copy of `vercel.json` under `prj/`. An earlier convention
told consumers to copy the recommended cron entry into `prj/vercel.json` by
hand; `npm run prj:sync` would then copy that file back over the
generator's own `vercel.json` **verbatim on every sync**, silently
reverting whatever the generator had just written. `prj_sync.py` now skips
`vercel.json` outright (prints a warning if a stray one exists) — remove
any old `prj/vercel.json` you already have; it is no longer read.

`x-cloud.provider: gcp` skips this entirely — see the GCP section below.

### HTTP method: GET, not POST

Vercel invokes a cron job's `path` with a plain `GET` request (confirmed
against Vercel's own docs, 2026-08-22 — see "Sources" below). The route
exports both `GET` and `POST` (`export const GET = handleScheduledTask;
export const POST = handleScheduledTask;`) so a Vercel-triggered `GET`
always works and a manual/GCP `POST` still works too. An earlier version of
this route exported `POST` only — Vercel Cron would 405 against it every
time, so no `x-scheduled-task` declaration could ever have actually fired on
Vercel, with no exception anywhere and no red gate to catch it.

**How to confirm it's actually firing**: Vercel dashboard → project →
Cron Jobs → select the job → **View Logs**, or Logs → filter
`requestPath:/api/scheduled-tasks/<task_id>`. A 405 there is exactly the
old, silent-failure symptom above.

### `CRON_SECRET`

Optional but recommended. When set on the Vercel project, Vercel
automatically sends `Authorization: Bearer $CRON_SECRET` on every Cron Job
invocation; the route compares it and skips the `requireScheduledTaskRole`
check (below) when it matches. **Vercel does not generate or set this for
you** — `scripts/vercel-env.sh` now does (generate-once-persist into
`.env.production.local`, injected via `vercel_env_inject`, mirroring
`AUTH_SECRET`'s existing pattern), so running `scripts/vercel-setup.sh` is
enough; no separate manual step. Production and Preview get different
values (`CRON_SECRET` and `CRON_SECRET_STAGING`). See `.env.example`/
`.env.vercel.production.local.example`.

If `CRON_SECRET` is unset, an unauthenticated Vercel Cron request falls
through to `requireScheduledTaskRole`, which will reject it (no session
cookie, no `X-API-Key`) — a visible 401 in the logs, not a silent no-op.
That is the *only* thing `CRON_SECRET` being unset breaks: Vercel Cron
itself can no longer fire the route.

### Manual triggers require the `ScheduledTaskRunner` role

The non-`CRON_SECRET` path is gated by `requireScheduledTaskRole`
(`lib/api-auth.ts`), not plain `requireDualAuth`: it resolves the caller via
dual-auth (`X-API-Key`/session cookie) exactly as before, then additionally
requires membership in the dedicated `ScheduledTaskRunner` role
(`lib/scheduled-tasks/system-actor.ts`'s `SCHEDULED_TASK_ROLE_NAME`) — a
401 for no/invalid credential, a 403 for an authenticated caller who lacks
the role. `scripts/seed-baseline.ts` seeds this role unconditionally but
with **zero members**, not even the admin account — a fresh deployment
rejects every manual trigger attempt until an operator explicitly grants
the role to a specific account via the Role management UI. This is
narrower than "any Administrator passes": the role is purpose-built for
this one mechanism and is not implied by any other role, including
Administrator.

`CRON_SECRET` is one of three env vars canonically injected via
`scripts/vercel-env.sh`'s `vercel_env_inject` (alongside
`NEXT_PUBLIC_APP_TITLE`/`NEXT_PUBLIC_APP_COPYRIGHT`, unrelated branding
vars — see `docs/knowledge/noindex-default-and-branding-env-vars.md`). The
full injected-var list lives in `.env.vercel.production.local.example`;
local-dev defaults live in `.env.example`. Both are kept in sync with
`scripts/vercel-env.sh` by hand — this doc does not duplicate that list.

### Who does a scheduled write belong to

Every scheduled write is attributed to one fixed system-actor `user` row,
looked up by a **fixed, well-known email**
(`lib/scheduled-tasks/system-actor.ts`'s `SCHEDULED_TASK_ACTOR_EMAIL`,
`scheduled-task-actor@internal.local`) rather than an env-var-configured
user id.

An earlier design used an environment variable a human had to set manually
to an existing user's id — undocumented in `.env.example`, absent from
`vercel-setup.sh`/`vercel-env.sh`, and returning HTTP 500 on **every single
invocation** until someone remembered to set it, with no signal that it was
missing before the first scheduled run actually happened. The fixed-email
lookup removes that step entirely: `scripts/seed-baseline.ts` (the
`db:seed-baseline` npm script) upserts this account unconditionally — the
same script that is already a mandatory step on every setup/deploy path
(`vercel-seed.sh`, `gcp-seed.sh`, the `test:e2e:*` scripts, `setup`,
`build:full`, `dev:full`) — so the account exists before any scheduled task
could ever fire, with no additional configuration step. The account has no
password/api_key: it never signs in or calls the API as itself, it is only
ever referenced by id for `creator_id`/`updater_id` attribution.

### Vercel cron limits (confirmed 2026-08-22, page `last_updated` 2026-07-15
— https://vercel.com/docs/cron-jobs/usage-and-pricing)

| | Cron jobs / project | Minimum interval | Scheduling precision |
|---|---|---|---|
| Hobby | 100 | once per day | ±59 min |
| Pro | 100 | once per minute | per-minute |
| Enterprise | 100 | once per minute | per-minute |

- **100 cron jobs per project, all plans.** `validate.py` rejects a schema
  declaring more than 100 `x-scheduled-task` entities at generate time
  (fail-closed) rather than letting `vercel.json` reach Vercel with an
  unsupported count.
- **Hobby plans can only run once per day.** A more-frequent cron
  expression (e.g. `*/15 * * * *`) is not rejected by `validate.py` (the
  generator has no way to know which Vercel plan a given deployment target
  is on), but **Vercel's own deploy step will fail the build** with "Hobby
  accounts are limited to daily cron jobs" — loud, at deploy time, not a
  silent drop. If you need sub-daily scheduling, use the Pro plan.
- Disabled cron jobs still count toward the 100-job limit.
- Cron delivery is best-effort and can duplicate or skip an invocation —
  handlers must be idempotent/reconciliation-based (see Vercel's "Cron job
  delivery and idempotency" guidance). `service_scheduled_handler.ts`'s
  per-row transaction plus a status/filter-driven query (rather than an
  unconditional increment) already fits this shape; keep new handler logic
  in that same style.
- A cron job for a nonexistent path still executes and 404s — check logs,
  not just "did the deploy succeed."

## GCP path (`x-cloud.provider: gcp`)

`vercel.json` is not read at all under GCP Cloud Run — `generate.py` skips
writing the `crons` key entirely when `x-cloud.provider: gcp` (mirroring how
the same flag selects the container artifacts).
Per-task Cloud Scheduler jobs that call the HTTP route are not provisioned
by `gcp-setup.sh` or `gcp-deploy.sh`. To create one by hand:

```sh
gcloud scheduler jobs create http <job-name> \
  --schedule="<interval>" \
  --uri="https://<cloud-run-url>/api/scheduled-tasks/<task_id>" \
  --http-method=GET \
  --headers="Authorization=Bearer <CRON_SECRET value>"
```

Cloud Scheduler's HTTP target lets the operator choose `GET` or `POST`
freely (unlike Vercel, which always uses `GET`) — the route accepts both,
so either works. `CRON_SECRET` is not Vercel-specific; the same env var and
`Authorization: Bearer` header work identically here since the route's auth
check doesn't distinguish caller platform.

For a nightly run of every task, use the task-runner Job below instead.

### Nightly trigger: Cloud Scheduler + a minimal Cloud Run Job

`scripts/gcp-task-runner.sh` provisions a small executor on GCP that runs
`npm run task:run-all` every night. The app itself can stay on Vercel; only
the trigger lives on GCP. It creates:

- a Cloud Run Job `task-runner` (image built from the Dockerfile's
  `task-runner` stage; command `npm run task:run-all`; one task, no retries)
- a Cloud Scheduler job `task-runner-nightly` that POSTs to the Cloud Run
  Jobs API (`.../jobs/task-runner:run`) with an OAuth token
- two service accounts: `task-runner-sa` (the Job's runtime identity, with
  access to its own secrets only) and `task-runner-invoker-sa` (may run this
  one Job, via `roles/run.invoker` on the Job)
- one Secret Manager secret per key in the secrets file (below)

The `task-runner` stage installs dependencies, runs `generate-code` and
`prisma generate`, and stops there: `next build` never runs, because the Job
executes `scripts/scheduled-task-run.ts` through `tsx` and never reads `.next`.
DevDependencies stay in the image because `tsx` and the Prisma CLI are among
them. The Dockerfile's `builder` stage extends `task-runner` with `npm run
build`, so the migrate image that `gcp-deploy.sh` builds (`--target builder`) is
unchanged. Set `TASK_RUNNER_DOCKER_TARGET=builder` to build the heavier image.

Measured on the dogfood schema (`docker build --no-cache`, one machine, two
runs under shared load): the `next build` step took about 51 s and the image is
535 MB for `task-runner` against 749 MB for `builder` (29% smaller). Total wall
time was 419 s and 380 s respectively, so run-to-run variance in `npm install`
(137-166 s) was larger than the saved step on this schema; the saving grows with
the number of generated entities, since `next build` scales with them while the
other stages do not. With a warm layer cache, a handler-only change rebuilds
from `COPY . .` and no longer pays for `next build`.

Try it on a separate project first:

```sh
# 1. Configure the target GCP project (its project ID, not a Vercel project)
echo 'PROJECT_ID=<your-gcp-test-project-id>' >> .env.production.local

# 2. Fill in the secrets file (see the warning below)
cp .env.task-runner.production.local.example .env.task-runner.production.local

# 3. Preview: prints every command, runs nothing
DRY_RUN=true ./scripts/gcp-task-runner.sh

# 4. Live run
./scripts/gcp-task-runner.sh
```

Reading the `DRY_RUN` output: every line starting with `[DRY-RUN]` is a
command a live run would execute. No `gcloud` or `docker` process is started
and no secret value is printed, only secret names. Where a live run picks
between `create` and `update` based on what already exists, the preview
shows `create`. The script never falls back to the ambient `gcloud` project;
`PROJECT_ID` must be set explicitly (`DRY_RUN` uses a placeholder if not).

**Two env files, two jobs.** The script reads two files that look alike and
do different things:

| | `.env.production.local` | `.env.task-runner.production.local` |
|---|---|---|
| Role | Assembly settings for the script itself | The Job's runtime environment |
| Typical keys | `PROJECT_ID`, `REGION`, `TASK_RUNNER_*` (including `TASK_RUNNER_BUCKET_ROLES`) | `DATABASE_URL` (unpooled), handler secrets, `AUDIT_LOG_GCS_*` |
| Read by | The script, which sources it | The script, which parses it line by line and never sources it |
| Reaches the Job | No | Yes, one Secret Manager secret per key |

`PROJECT_ID` is the **GCP project ID** (the one `gcloud config get-value
project` prints), not the name of a Vercel project.

**Where the Dockerfile comes from.** The image is built from the generated
`Dockerfile`. `generate-code` writes it, and `.dockerignore`, whenever the
schema declares a scheduled task, so a Vercel-hosted app has both without
`x-cloud`. Run `generate-code` first. Docker must be available on the machine
that runs the script (unless `SKIP_BUILD=true`), because Step 5 runs
`docker build` and `docker push` locally. It builds the `task-runner` stage
described above, which installs dependencies and runs `generate-code` but skips
`next build`; the first build still takes a while because of `npm install`.
Vercel does not build this image.

**Create the bucket before Step 4b; the script does not.** The script only
grants the runtime service account access to buckets that already exist
(`TASK_RUNNER_BUCKET_ROLES`, Step 4b). For the audit-log archive, create the
bucket with Object Retention enabled, which cannot be switched on later:

```sh
gcloud storage buckets create gs://<bucket> --project=<project> \
  --location=<region> --enable-per-object-retention
```

Then grant the Job's runtime service account (`task-runner-sa`) a role on the
bucket that carries `storage.objects.setRetention`: the GCS adapter writes every
object with its own retention setting. **`roles/storage.objectUser` is not
enough** — it has no `setRetention`, and the first nightly run then fails in
`audit_log_digest_close` and `audit_log_export_for_retirement` with
`... does not have storage.objects.setRetention access to the Google Cloud
Storage object` (Issue #1490). Two ways that work:

- **A custom role with the four permissions the adapter needs** (recommended;
  see "GCS: retention and permissions" in `audit-log-append-only.md`).
  `TASK_RUNNER_BUCKET_ROLES` accepts only predefined `roles/...` names (the
  pattern check in Step 4b), so grant the custom role yourself, after the
  script has created the service account, and leave this bucket out of
  `TASK_RUNNER_BUCKET_ROLES`:

  ```sh
  gcloud iam roles create auditLogDigestWriter --project=<project> \
    --title="Audit log digest writer" \
    --permissions=storage.objects.get,storage.objects.create,storage.objects.setRetention,storage.objects.update
  gcloud storage buckets add-iam-policy-binding gs://<bucket> \
    --member="serviceAccount:task-runner-sa@<project>.iam.gserviceaccount.com" \
    --role="projects/<project>/roles/auditLogDigestWriter"
  ```

  Use the `TASK_RUNNER_SA_NAME` value instead of `task-runner-sa` if you set
  one. The four permissions are taken from the IAM reference and the
  adapter's calls; check the role once against a real bucket.
- **`TASK_RUNNER_BUCKET_ROLES="<bucket>=roles/storage.objectAdmin"`**, the
  smallest predefined role that carries `setRetention` (Cloud Storage IAM
  roles reference). It is broader than needed: it also grants `delete`,
  `list` and `storage.objects.overrideUnlockedRetention`, which can shorten
  or remove an `unlocked` retention.

Put the three values
`AUDIT_LOG_GCS_BUCKET`, `AUDIT_LOG_GCS_RETENTION_DAYS` and
`AUDIT_LOG_GCS_RETENTION_MODE` in `.env.task-runner.production.local` so the
Job receives them (see `audit-log-append-only.md`). A test bucket uses
`AUDIT_LOG_GCS_RETENTION_MODE=unlocked`; `locked` is permanent for the
retention period and belongs to production only.

**Two names, two jobs.** `task-runner` is the Cloud Run Job: the worker that
runs `npm run task:run-all`. `task-runner-nightly` is the Cloud Scheduler job:
the alarm clock that starts the worker on a schedule. Starting one does not
change the other.

**Rebuild after code changes.** On both Vercel and GCP hosting, the Job runs
the image it was created with. After changing a handler, the schema or any
other code a task uses, rebuild and push the image (run the script again) or
the Job runs the old code.

**Reusing the app's migrate image on GCP.** When the app itself is deployed
with `gcp-deploy.sh`, its `<service>-migrate` image is built from the same
`builder` stage the Job needs. Pass it instead of building a second image:
`SKIP_BUILD=true TASK_RUNNER_IMAGE=<region>-docker.pkg.dev/<project>/<repo>/<service>-migrate:<tag> ./scripts/gcp-task-runner.sh`.

Settings (environment or `.env.production.local`): `REGION`
(default `asia-northeast1`), `SERVICE_NAME`, `REPO_NAME`,
`TASK_RUNNER_SCHEDULE` (cron, default `0 2 * * *`), `TASK_RUNNER_TIME_ZONE`
(default `Asia/Tokyo`), `TASK_RUNNER_TASK_TIMEOUT` (default `3600s`),
`TASK_RUNNER_NPM_SCRIPT` (default `task:run-all`), `TASK_RUNNER_IMAGE` with
`SKIP_BUILD=true` to reuse an image, and `TASK_RUNNER_JOB_NAME` /
`TASK_RUNNER_SCHEDULER_JOB_NAME` / `TASK_RUNNER_SA_NAME` /
`TASK_RUNNER_INVOKER_SA_NAME` for resource names. `TASK_RUNNER_BUCKET_ROLES` grants the
Job's runtime service account access to Cloud Storage buckets (see below). The Dockerfile and
`.dockerignore` are generated files: `generate-code` writes both whenever the
schema declares a scheduled task (`x-scheduled-task` or `x-scheduled-tasks`),
whatever the deployment provider, so a Vercel-hosted app has them without
enabling `x-cloud`. Run `generate-code` before the script builds the image.
`.dockerignore` excludes `.env*` (except `.env.example`) and `node_modules`
from the build context, so secrets files never reach the image pushed to
Artifact Registry. Vercel ignores both files.

**Bucket access.** The runtime service account holds only
`roles/secretmanager.secretAccessor` on its own secrets. A handler that reads
or writes a Cloud Storage bucket through Application Default Credentials needs
a bucket-scoped role as well. Set `TASK_RUNNER_BUCKET_ROLES` to space-separated
`BUCKET=ROLE` pairs, for example
`TASK_RUNNER_BUCKET_ROLES="my-archive=roles/storage.objectUser"`; the script
adds one `gcloud storage buckets add-iam-policy-binding` per pair (idempotent,
shown under `DRY_RUN`, never project-wide). Choose the role your handler
needs; the script does not pick one. Unset, nothing changes. Only predefined
`roles/...` names are accepted; grant a custom role
(`projects/<project>/roles/<id>`) with `gcloud` yourself. `objectUser` covers
plain reads and writes, not the audit-log bucket, which needs
`storage.objects.setRetention` (see "Create the bucket before Step 4b" above).

**Non-secret values.** Every key in the secrets file reaches the Job as a
Secret Manager secret, bucket names and other plain settings included. Put them
in the same file.

**Collect every production secret, not just the database URL.** The secrets
in `gcp-setup.sh` (`app-database-url` and the others) belong to a Cloud Run
*service* hosted entirely on GCP. They are not what a Job for a
Vercel-hosted app needs, and they are not shared with the Job. A scheduled
task's handler is hand-edited business logic and can call anything the
deployed app can: payment gateways, email or SMS providers, any third-party
API. When the handler runs from the Job instead of inside the deployed app,
every env var it reads must be present in the Job. List **all** production
secrets of the target app (compare with the env vars configured on its
production deployment) in `.env.task-runner.production.local`.
`DATABASE_URL` (unpooled) is required; the script stops if it is missing.
`CRON_SECRET` is not needed, because `task:run-all` runs the tasks directly
and never goes through the HTTP route that checks it. A missing handler key
otherwise fails only at run time, inside the handler that needs it.

Permissions the operator needs: enable APIs (`serviceusage.services.enable`),
create service accounts, secrets, an Artifact Registry repository, a Cloud
Run Job and a Scheduler job, set IAM policies, and act as the two service
accounts. Project Owner covers all of it.

Verify after a live run:

```sh
gcloud scheduler jobs run task-runner-nightly --location=<region> --project=<project>
gcloud run jobs executions list --job=task-runner --region=<region> --project=<project>
```

`gcloud scheduler jobs run` only asks Cloud Scheduler to start the Job and
returns at once; it does not wait for the work. `executions list` only reads
the current state, so an execution that is still running is listed as running.
The result (succeeded or failed) shows in the console and in `executions list`
once the execution finishes. To wait for the result in the terminal, start the
Job directly instead:
`gcloud run jobs execute task-runner --region=<region> --project=<project> --wait`.

Cleanup, in a test project: delete the Scheduler job, the Cloud Run Job, the
two service accounts, the `task-runner-*` secrets, and the
`<service>-task-runner` images. Or delete the whole test project.

`gcp-setup.sh` also enables `cloudscheduler.googleapis.com` and, when
`CRON_SECRET` is set in `.env.production.local`, stores it as
`app-cron-secret`. Wiring that secret into the Cloud Run service's env is
still not done by `gcp-deploy.sh`.

### Running tasks in dependency order on GCP

This section answers the questions an operator has before relying on the
nightly Job. "Verified" means the behavior was observed by running
`npm run task:run-all` against a local database with a shifted clock (see
"Dry run on a local machine"). "Not run" means the step comes from reading
the scripts and the official Google Cloud documentation and has not been
executed.

**What to register.** Register the single nightly `task-runner` Job
(`scripts/gcp-task-runner.sh`) and let `task:run-all` decide what is due. Do
not also register a per-task Cloud Scheduler job for any task that has a
`depends_on` edge or a non-daily `interval`:

| | One `task:run-all` Job | One Cloud Scheduler job per task, calling the HTTP route |
|---|---|---|
| Order | Dependency order (Kahn), every night | None. Each job fires at its own time. A task whose predecessor has no completion record for the day is refused (HTTP 409) and not retried until the next firing |
| Non-daily intervals | `not_due` is recorded on the nights the task is not due | The Scheduler cron is the only gate; no `not_due` record is written, so a successor of a weekly or monthly task is blocked on the other nights |
| Missed nights | One catch-up run | The missed firing is lost |
| Needs | `DATABASE_URL` and every secret the handlers read, in the Job | The deployed app reachable over HTTPS and `CRON_SECRET` |

If both exist for the same task, the completion record makes the second
caller a no-op for that business date (`already_succeeded`, HTTP 200), so a
double trigger never runs a handler twice. It can still make the task run at
the wrong moment relative to its predecessors, which is why the combination
is not recommended.

**Is the order of the declared times honored?** No. `task:run-all` does not
read the time of day of an `interval`. It starts once, at the time the
Scheduler job fires, and for each task decides only whether it is *due* for
the current business date (see "The business date" and "Which tasks run tonight"). The order in
which the tasks run is the `depends_on` order; tasks with no edge between them
run in declaration order, entity-level `x-scheduled-task` entries before
top-level `x-scheduled-tasks` entries. Declare `depends_on` for every order
that matters; a declared `interval` of `0 1 * * *` versus `15 1 * * *` creates
no ordering by itself. Verified: started at 12:00 UTC, all four tasks of the
example below ran in one pass regardless of their declared times (01:00,
01:15, 02:00, 03:00 on the 1st).

The business date is the one `app_setting` resolves to at the moment the Job
starts (see "The business date"). While it is not pinned, a manual run on a
given calendar day (in the `app_setting.timezone` zone) therefore uses up that
day's business date: the scheduled start that follows within the same day
reports `already_succeeded` for every task that already succeeded. With the
default `TASK_RUNNER_SCHEDULE="0 2 * * *"` and `TASK_RUNNER_TIME_ZONE=Asia/Tokyo`,
the Job starts at 17:00 UTC of the previous day: with `app_setting.timezone`
`utc` (the default) the business date lags the Tokyo date by one day, and with
`app_setting.timezone` `asia_tokyo` it is the Tokyo date. Set
`app_setting.timezone` to the zone the business runs in.

**Tasks that are not daily.** Example task: `audit_log_export_for_retirement`
with `interval: "0 3 1 * *"`. Under `task:run-all`:

- It runs on the first night whose business date is on or after the 1st of a
  month that has no success yet, and on the very first run of a database
  whatever the date.
- On every other night the pass writes a `not_due` record for it and exits 0.
- One run covers all months missed: after a long stop it runs once, not once
  per missed month. What a run does is up to its handler. The audit-log export
  writes the month before the run date only, so an earlier missed month is
  exported by hand (`npm run audit-log:digest -- export-month YYYY-MM`).
- A date that already has a `succeeded` record cannot be run again:
  `task:run <task_id>` and `task:run-all` both report `already_succeeded`
  and the admin page offers no action on a succeeded record.

Verified sequence (one local database, the four audit-log tasks of the
example; each line is one `task:run-all` invocation; dates are in 2026 unless
a year is shown):

| Business date | Situation | close | verify | partitions | export (`0 3 1 * *`) | Exit |
|---|---|---|---|---|---|---|
| 10-13 | First run on a fresh database | succeeded | succeeded | succeeded | succeeded | 0 |
| 10-13 | Same day again | already_succeeded | already_succeeded | already_succeeded | already_succeeded | 0 |
| 10-14 | Next day | succeeded | succeeded | succeeded | not_due | 0 |
| 10-15 | Storage not configured | failed | blocked (waiting on close) | succeeded | not_due | 1 |
| 10-15 | Same night again, storage configured | succeeded | succeeded | already_succeeded | not_due | 0 |
| 10-31 | Night before the 1st | succeeded | succeeded | succeeded | not_due | 0 |
| 11-01 | The 1st | succeeded | succeeded | succeeded | succeeded | 0 |
| 11-01 | Same night again | already_succeeded (all four) | | | | 0 |
| 11-02 | Day after | succeeded | succeeded | succeeded | not_due | 0 |
| 12-05 | Nothing ran 11-03 to 12-04 (the run of 12-01 missed) | succeeded | succeeded | succeeded | succeeded (exports November) | 0 |
| 2027-02-10 | Nothing ran for two months | succeeded | succeeded | succeeded | succeeded (exports January only; December stays missing until `export-month`) | 0 |

Exporting the skipped month by hand then writes its file and checksum;
running the same export again with unchanged rows is a no-op.

**Tasks attached to an entity.** An entity-level task is declared with a
singular `x-scheduled-task` key inside an entity definition; at most one per
entity:

```yaml
definitions:
  widget:
    x-scheduled-task:
      task_id: widget_timeout
      filter:
        status_in: ["pending"]
      handler: afterTimeout
      interval: "0 * * * *"
      depends_on: [demo_reset]
```

A complete example, mixed with a top-level task and a `depends_on` chain across
both kinds, is `code_generator/tests/fixtures/scheduled_task_bulk_gate/json_schema.yaml`
in this repository. The registry, the dependency graph, `task:run-all`, the
completion records and the admin page treat both kinds the same, so nothing
differs on GCP: the Job runs them in one pass. The two kinds differ only in
what the handler receives (an entity-level handler is called once per matching
row inside its own transaction; a top-level handler is called once). To check
the order the Job will use, read the generated `lib/scheduled-tasks/dependencies.ts`:
its key order is the tie-break order (entity-level entries first, then
top-level entries), and its `TASK_DEPENDENCIES` lists the edges. The end-to-end
test `npm run test:scheduled-task-e2e-gate` runs `task:run-all` over a fixture
schema. Not run for this section: an entity-level task executed against the
local database; the observations above use top-level tasks.

**Run once by hand and check the result.**

```sh
# Start the same Job the Scheduler starts, and wait for it (not verified live)
gcloud run jobs execute task-runner --region=<region> --project=<project> --wait
# Start it through the Scheduler job instead (verified live)
gcloud scheduler jobs run task-runner-nightly --location=<region> --project=<project>
# Recent executions (verified live); one execution's status (not verified live)
gcloud run jobs executions list --job=task-runner --region=<region> --project=<project>
gcloud run jobs executions describe <execution> --region=<region> --project=<project>
# Container output of the Job (verified live)
gcloud logging read 'resource.type=cloud_run_job AND resource.labels.job_name=task-runner' \
  --project=<project> --limit=50
```

"Verified live" means run against a real GCP project: starting the Job
through the Scheduler job, listing its executions and reading its logs
showed four tasks succeed. "Not verified live" means the command is taken from
the gcloud documentation and has not been run against a project.

Each task prints one line, `<task_id>: <outcome>`, followed by a summary line
(see the table above). `task:run-all` exits 1 when any task failed, was
blocked or was already running; the Cloud Run documentation states that an
execution succeeds only if all its tasks run to completion successfully, and
the script creates the Job with `--max-retries=0`, so a failed night is
reported and not retried until the next run. The Google documentation pages
read for this section do not say how a failed execution is labeled or how
`--wait` reports it.

The authoritative result per task is the `scheduled_task_run` table: the
admin page `/scheduled_task_run` (members of the `ScheduledTaskRunner` role),
or `GET /api/scheduled-task-runs?date=YYYY-MM-DD`, shows status, message
and why a task did not run for a date. The table itself was queried directly
for the runs above; the page was not opened in a browser for this section.

To re-run after a failure, fix the cause and start the Job again the same
night: succeeded tasks report `already_succeeded` and are not run twice, the
failed task is retried and its blocked successors then run (verified:
unconfigured storage, then configured). A `running` record left by a crashed
run is taken over only by `task:run <task_id>` (or the admin page's Rerun on a
stuck record), never by `task:run-all`. To re-run a single task, run `npm run task:run -- <task_id>` from a shell that
has the Job's environment (the same `DATABASE_URL` and handler secrets).

### Dry run on a local machine

`task:run-all` reads the date from the process clock, so a different night is
simulated by shifting the clock of that one process. No GCP resource is
involved. Use a throw-away database: handlers really run, and a success
recorded for a future date makes later real nights look already done.

1. Prepare a scratch checkout and its test database (`npm run test:e2e:build`
   or the `setup` steps), then `npm run db:seed-baseline`.
2. Save as `fake-date.cjs`:

   ```js
   // Shifts the process clock to FAKE_NOW (ISO 8601, UTC); the clock keeps running.
   const fake = process.env.FAKE_NOW;
   if (fake) {
     const RealDate = Date;
     const offset = new RealDate(fake).getTime() - RealDate.now();
     class FakeDate extends RealDate {
       constructor(...args) { if (args.length === 0) super(RealDate.now() + offset); else super(...args); }
       static now() { return RealDate.now() + offset; }
     }
     globalThis.Date = FakeDate;
   }
   ```

3. Run a night, with the dates in ascending order:

   ```sh
   NODE_ENV=test FAKE_NOW=2026-11-01T00:30:00Z NODE_OPTIONS="--require $PWD/fake-date.cjs" \
     npm run task:run-all
   ```

4. Inspect the records: `select task_id, business_date, status from scheduled_task_run order by business_date, task_id;`

The shifted clock covers Node code only. Database defaults (`now()`, the
`created_at` of `audit_log` rows) and SQL that calls `now()` keep the real
time. `NODE_ENV=test` loads `.env.test` and `.env.test.local`; a variable
defined there (for example `AUDIT_LOG_STORAGE_DIR`) is not overridden by an
empty value in a later file, so set it explicitly on the command line when a
run depends on it being present or absent.

### Where the three canonical env vars go under GCP

The Vercel path canonically injects three env vars via `scripts/vercel-env.sh`:
`CRON_SECRET`, `NEXT_PUBLIC_APP_TITLE`, `NEXT_PUBLIC_APP_COPYRIGHT` (the
latter two are branding, not scheduled-task-specific — see
`docs/knowledge/noindex-default-and-branding-env-vars.md`). The GCP path has
no equivalent automation for any of the three yet, but they don't all belong
in the same place:

- **`CRON_SECRET`** is a secret and follows the same pattern as `AUTH_SECRET`
  in `scripts/gcp-setup.sh` Step 5 (`upsert_secret` into GCP Secret Manager)
  and `scripts/gcp-deploy.sh`'s `--set-secrets` flag on `gcloud run deploy` —
  a **runtime** value, read by `process.env.CRON_SECRET` when a request
  arrives, so injecting it at deploy time is sufficient. `gcp-setup.sh` now
  stores it as `app-cron-secret` (when set); `gcp-deploy.sh` does not yet
  mount it into the service.
- **`NEXT_PUBLIC_APP_TITLE`/`NEXT_PUBLIC_APP_COPYRIGHT` are a different kind
  of variable and can't follow the same path.** Next.js inlines
  `NEXT_PUBLIC_` vars into the client bundle at **build** time. On Vercel,
  the platform's own build step already has the project's env vars
  available, so injecting them once via `vercel env add` is enough. On GCP,
  the build is a local `docker build` (`scripts/gcp-deploy.sh` Step 1) with
  no `ARG`/`--build-arg` wiring for these two vars in either
  `code_generator/templates/Dockerfile.jinja2` or `gcp-deploy.sh` today —
  confirmed by reading both. Setting them via `gcloud run deploy
  --set-env-vars` would have no effect: that only sets the *running
  container's* environment, which is too late — the client bundle is already
  built by then, with both vars inlined as unset (empty), same as if they'd
  never been configured at all. Making this work on GCP needs
  `ARG NEXT_PUBLIC_APP_TITLE` / `ARG NEXT_PUBLIC_APP_COPYRIGHT` plus matching
  `ENV` lines added to the Dockerfile template ahead of the `npm run build`
  step, and `--build-arg` passed from `gcp-deploy.sh`'s `docker build` calls.
  **Not yet implemented.**

Both paths still agree on what each var *means* and on the fact that
`NEXT_PUBLIC_APP_TITLE`/`NEXT_PUBLIC_APP_COPYRIGHT` are build-time-only on
either platform — only the mechanics of getting them into that build differ
(Vercel: platform env var, picked up automatically; GCP: would need a Docker
build arg, not yet wired).

## Sources

- https://vercel.com/docs/cron-jobs (How cron jobs work — GET, `vercel-cron/1.0`
  user agent, `x-vercel-cron-schedule` header) — page `last_updated`
  2026-06-16, fetched 2026-08-22.
- https://vercel.com/docs/cron-jobs/usage-and-pricing (limits table above) —
  page `last_updated` 2026-07-15, fetched 2026-08-22.
- https://vercel.com/docs/cron-jobs/manage-cron-jobs (`CRON_SECRET`
  mechanism, error handling, idempotency, deployments/rollbacks) — page
  `last_updated` 2026-07-15, fetched 2026-08-22.
- https://vercel.com/docs/schedules (Schedules replacing Cron Jobs for new
  work; `schedules` in `vercel.json`, `@vercel/schedules`) — not fetched for
  this document; the statement above is from Vercel's product notes as of
  2026-12-09. Check the page before relying on details.
- https://docs.cloud.google.com/storage/docs/access-control/iam-roles (which
  predefined roles carry `storage.objects.setRetention`: `objectAdmin` and
  `admin` do, `objectUser` does not) — fetched 2026-12-09.
