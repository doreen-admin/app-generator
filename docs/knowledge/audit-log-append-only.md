# `audit_log` is append-only

A row in `audit_log` cannot be changed or deleted through any ordinary path, and a change made with elevated database
privileges is detectable afterwards. The rule that makes this possible: **`audit_log.metadata` never contains personal
data.** No code path then needs to update a row, so the table has no exception.

This protects what was recorded. It does not guarantee that every event is recorded: `recordAuditEvent` is best-effort for
callers outside a transaction (auth events) and swallows a write failure. Do not describe the log as complete.

## Layers

| Layer | Mechanism | Where |
|---|---|---|
| Application | Prisma Client extension rejecting `update*`, `upsert`, `delete*` on `audit_log` and `audit_log_digest` | `lib/audit-log-integrity/guard.ts`, applied in `lib/prisma.ts` |
| Database, rows | `BEFORE UPDATE OR DELETE` row trigger that always raises | `prisma/sql/audit_log_append_only.sql` |
| Database, privileges | The application role has `SELECT` and `INSERT` only: not the owner, no `UPDATE`, `DELETE` or `TRUNCATE` | `prisma/sql/audit_log_app_role.sql` (template) |
| Detection | Chained SHA-256 digest per closed period, kept in `audit_log_digest` and in storage outside the database | `lib/audit-log-integrity/digest.ts` |

No database role can both run the system and be unable to disable a trigger: the table owner can `DISABLE TRIGGER`,
drop it, or `TRUNCATE`. On Neon, other `neon_superuser` members may have the same reach; that has not been verified, so treat
them as privileged too. The first three layers stop every ordinary path; the
digest chain makes a privileged change visible.

## What the generator ships

- **Partitioning.** `audit_log` is range-partitioned on `created_at` (monthly). A partitioned table's primary key must include the
  partition key, so the Prisma model has `@@id([id, created_at])`. Prisma cannot declare partitioning; the SQL template converts
  the table (idempotent) and adds a default partition. `prisma db push` and `prisma migrate dev` leave a partitioned parent
  table alone (checked: no drift reported, nothing recreated). `audit_log_create_month_partition(timestamptz)` creates a
  monthly partition (`SECURITY DEFINER` with a pinned `search_path`, `EXECUTE` revoked from `PUBLIC` and granted to the application
  role by `audit_log_app_role.sql`, so the restricted role can create next month's partition without owning the table); create next month's ahead of time (`npm run audit-log:digest -- ensure-partitions`, run as the owner),
  because it cannot be created once the default partition holds rows for that month (recovery: "Recovering when the
  default partition already holds a month's rows" below).
- **Test databases.** `prisma db push` does not run SQL, so `npm run db:apply-audit-log-sql` runs after it (in `setup` and every
  `test:e2e*` script). `resetTestDatabase()` empties `audit_log` and `audit_log_digest` with `TRUNCATE` as the owner, because the
  trigger rejects `DELETE` (`TRUNCATE` is not seen by row triggers).
- **Digest job and verification.** `npm run audit-log:digest -- close` closes every ended UTC day (with a one-hour margin so rows from
  transactions in flight at the boundary are included): a SHA-256 over the period header, the previous digest and each row in
  `created_at`, byte-wise `id` order, with metadata keys sorted. `-- verify` recomputes every period from the rows (or from
  archive files for archived periods) and compares with the table and the storage copy; it exits 1 on any mismatch. Schedule `close`
  and `verify` with your scheduler. Storage is the `AuditLogStorage` interface (`lib/audit-log-integrity/storage.ts`); the
  bundled `LocalDirectoryStorage` (`AUDIT_LOG_STORAGE_DIR`) is for tests and local runs.
- **Partition export.** `npm run audit-log:digest -- export-month YYYY-MM` writes the month as JSON Lines plus its SHA-256 to
  storage. Rows written after the last digest and before the next are protected by the first three layers only until the next run.

## Write-once storage adapters

`lib/audit-log-integrity/` holds two write-once adapters next to `LocalDirectoryStorage`: `storage-gcs.ts` (Google Cloud
Storage, per-object retention) and `storage-s3.ts` (S3 Object Lock, compliance mode). Both keep the `AuditLogStorage`
contract: a new key is written once, writing the same body again is a no-op, writing a different body is refused, and
`get` of a missing key returns `null`.

### Opting in

The factory that picks the adapter from the environment and the library behind the four digest scheduled tasks are generated
only when the schema asks for them:

```yaml
x-generator:
  audit-log-storage:
    enabled: true
```

- Read by `generate.py` (`validate.audit_log_storage_enabled`). Absent or `false` generates nothing under `lib/audit-log-ops/`;
  no generated file then refers to either adapter or either storage SDK. `validate_generator_config` rejects a non-boolean
  `enabled`, a non-mapping block and any other sub-key.
- With `enabled: true`, `lib/audit-log-ops/storage-factory.ts` (`createAuditLogStorageFromEnv`) and
  `lib/audit-log-ops/jobs.ts` (`closeDigestPeriods`, `verifyDigests`, `ensurePartitions`, `exportPreviousMonth`) are written on every
  run. The scheduled-task handlers stay yours: declare the tasks under `x-scheduled-tasks` and call these functions.
- The storage SDKs are loaded by `await import('<literal module name>')` inside `createGcsObjectRetentionStorageFromEnv` and
  `createS3ObjectLockStorageFromEnv`, so a bundler or file tracer sees them, and they are loaded only when that storage is selected.
  `@google-cloud/storage` and `@aws-sdk/client-s3` are ordinary `dependencies` of this repository (the generator has no
  per-schema dependency list), so installing them costs disk space and `npm audit` surface in every app; they are neither
  imported nor traced by an app that leaves the flag off.
- This repository's own schema turns the flag on so the build type-checks the generated files.

### Choosing the storage

| Variable | Meaning |
|---|---|
| `AUDIT_LOG_GCS_BUCKET` | Select GCS. Required with it: `AUDIT_LOG_GCS_RETENTION_DAYS` (whole days). |
| `AUDIT_LOG_GCS_RETENTION_MODE` | `unlocked` (default) or `locked`. Always set it explicitly; it is never inferred from `NODE_ENV`. |
| `AUDIT_LOG_GCS_AUTH` | `adc` (default; Application Default Credentials) or `vercel-oidc` (Vercel OIDC with Workload Identity Federation, needs `GCP_PROJECT_ID`, `GCP_PROJECT_NUMBER`, `GCP_SERVICE_ACCOUNT_EMAIL`, `GCP_WORKLOAD_IDENTITY_POOL_ID`, `GCP_WORKLOAD_IDENTITY_POOL_PROVIDER_ID`). |
| `AUDIT_LOG_GCS_ENDPOINT` | Optional API endpoint override, for a local emulator. |
| `AUDIT_LOG_S3_BUCKET` | Select S3. Required with it: `AUDIT_LOG_S3_REGION`, `AUDIT_LOG_S3_RETENTION_DAYS` (whole days, 1 to 3650). The objects use Object Lock COMPLIANCE mode, which nobody, including the account root, can shorten or remove, so a larger value is rejected at start-up instead of being accepted silently. |
| `AUDIT_LOG_S3_EXPECTED_BUCKET_OWNER` | Optional 12-digit AWS account id. When set it is sent as `ExpectedBucketOwner` on every S3 put and get, so a request cannot land in a same-named bucket owned by another account. Recommended whenever the account is known. |
| `AUDIT_LOG_STORAGE_DIR` | A local directory, for tests and local runs only. |

The factory checks them in that order. When none is set it throws `Audit log storage is not configured: ...`; a digest job
declared without storage fails with that message and is recorded as a failed run, never skipped.

### GCS: retention and permissions

- **Per-object retention.** Each object is created with its own retain-until time (`now + AUDIT_LOG_GCS_RETENTION_DAYS`). `unlocked`
  retention can still be shortened or removed by a principal with the right permission; use it for trials. `locked` retention can
  only be extended, never shortened or removed. Bucket Lock, one retention period for every object with an irreversible policy
  lock, is not used: it has no per-write retain-until time, and locking a trial bucket cannot be undone.
- **Create-if-absent.** A new object is written with `ifGenerationMatch: 0`, so a live object is never replaced. If another writer
  creates the object first (HTTP 412), the stored body is read back and compared as for any re-put.
- **Not found versus no permission.** Only a 404 on read is read as "not found". Any other error, a 403 included, is re-thrown, so a
  missing read grant surfaces as itself instead of turning every create into a failure.
- **Permissions the runtime principal needs** (read from the Cloud Storage IAM reference): `storage.objects.get`,
  `storage.objects.create`, `storage.objects.setRetention` and `storage.objects.update`. Enabling Object Retention on the bucket needs
  `storage.buckets.enableObjectRetention`, a one-time step by whoever creates the bucket; it cannot be disabled afterwards.
  Every object is written with a retention setting, so a role without `setRetention` fails on the first write:
  `roles/storage.objectUser` is **not** enough (observed, Issue #1490: `... does not have storage.objects.setRetention access`).
  Per the Cloud Storage IAM roles reference, `roles/storage.objectAdmin` and `roles/storage.admin` carry `setRetention`;
  `objectAdmin` is the smaller of the two, but it also grants `delete`, `list` and `storage.objects.overrideUnlockedRetention`
  (which can shorten or remove an `unlocked` retention). Prefer a custom role with the four permissions above and check it
  once against a real bucket. `scripts/gcp-task-runner.sh`'s `TASK_RUNNER_BUCKET_ROLES` accepts only predefined `roles/...`
  names, so grant a custom role with `gcloud storage buckets add-iam-policy-binding ... --role=projects/<project>/roles/<id>`
  (commands in `scheduled-task-operations.md`, "Create the bucket before Step 4b").
- **Credentials.** The client uses Application Default Credentials. On Cloud Run that is the service account attached to the
  service or Job, with no key file. On Vercel set `AUDIT_LOG_GCS_AUTH=vercel-oidc`: the Vercel OIDC token is exchanged for short-lived Google credentials (the
  setup follows Vercel's guide "Connect to Google Cloud Platform (GCP)"; the five `GCP_*` values are identifiers, not secrets), so
  no service account key is stored. When creating the provider binding, grant `roles/iam.workloadIdentityUser` to a principal scoped to the specific
  identity (a `principal://` member with the Vercel subject), not to the whole pool (`principalSet://`), per Google's Workload Identity Federation guidance. `@vercel/oidc` and `google-auth-library` are loaded only in that mode.
- **The local emulator** (`AUDIT_LOG_GCS_ENDPOINT`) tracks retention settings but does not enforce them, so a green emulator run is
  not evidence that overwrite and delete are blocked; check that once against a real bucket.

## What digest verification detects

`verify` (`npm run audit-log:digest -- verify`, or a scheduled task wrapping `verifyAuditLogDigests`) reads **every** row of
`audit_log_digest` on every run, recomputes each closed period from the live rows (from the archive file when the period's
rows were archived and the partition dropped) and compares the result with the table and with the storage copy. It does not
look only at the latest day. Observed on a local database, after the corresponding change was made by the table owner with the
row trigger disabled:

| Change | Reported by the next `verify` |
|---|---|
| A row of a closed period is edited | `digest_mismatch`, and `storage_mismatch` |
| A row is inserted into, or deleted from, a closed period | `row_count_mismatch`, `digest_mismatch`, and `storage_mismatch` |
| The same edit, plus the `audit_log_digest` rows rewritten and re-chained to match the edited rows | `storage_mismatch` for every period from the edit onward (the table and the chain are consistent, the storage copy is not) |
| The same, plus the storage copies rewritten (local-directory storage) | Nothing: `verify` passes |
| A digest row in the middle of the table is deleted | `chain_break` at the next period |
| The newest digest row is deleted, together with a change to that period's rows | Nothing from `verify`: it only visits periods present in the table. The next `close` recomputes the period, finds a different body at the existing storage key and refuses to overwrite it, so the `close` run fails |
| A row of the current day (not yet closed) is edited | Nothing: the content at close time is what the digest records |

What this means:

- A change to a closed period is caught on the next `verify`, however old the period, because every period is recomputed each
  time.
- The storage copy is the trust anchor. Rewriting the digest table and re-chaining it defeats the table but not a copy the
  attacker cannot rewrite. That holds only with write-once storage (S3 Object Lock in compliance mode, GCS Bucket Lock). With
  `LocalDirectoryStorage`, whoever can write the database can usually write the directory too, so this guarantee does not
  exist (fourth row of the table). Object Lock protects a copy only until its retention date; choose a retention period at
  least as long as the history that must stay verifiable.
- Changes before a period is closed are not detectable: closing is what fixes a period's content. The window is the current UTC
  day plus the close margin, until `close` has run.
- `verify` does not enumerate storage, so a digest that exists only in storage is not reported. Compare the key listing of the
  digests prefix with the table occasionally, and treat a failed `close` with `Refusing to overwrite` as an alarm.
- When all rows of a period are gone and an archive file exists for its month, `verify` recomputes the period from the file, so
  an export is treated as a retirement, not as a deletion. The archive file's own SHA-256 is checked on read.

## Request id

Every row carries `request_id` (Issue #1306, ASVS V16.2.1): the id of the request that wrote it, so the rows of one request
can be found together (`GET /api/audit_log?filter=...` accepts `request_id`).

- `lib/request-id.ts` generates a random UUID on the server the first time a request asks for it and memoizes it against the
  request's `headers()` object, so every row of one request shares it. This covers Route Handlers (including `/api/*`, which
  `proxy.ts` does not run for), Server Actions, Server Components and the Auth.js callbacks.
- A client-sent `X-Request-Id` or other correlation header is ignored: a caller must not choose the id of its own rows.
- Rows written outside a request (scripts, seeds, scheduled jobs) have `request_id` null.
- No source address or user agent is stored (option A of #1306): the table is append-only, so a stored address could never be
  redacted. Writing the id into the application log lines is part of the structured-logging work (#1323).
- The digest serializes `request_id` only when it is set, so periods closed before the column existed keep verifying, and a
  value added to an old row afterwards is reported like any other edit. Archive files written before the column existed have no
  `request_id` key and are read as null.

## API key id

Every row also carries `api_key_id` (Issue #1124): the API key the request that wrote it authenticated with, null for a
session, a mobile access token and rows written outside a request ([api-key-scope.md](api-key-scope.md)). It is a plain
id without a foreign key, so the row keeps it after the key is revoked. `GET /api/audit_log?filter=...` accepts it.

- The digest serializes it only when it is set, so periods closed before the column existed keep verifying. When it is
  set, `request_id` is written before it even when null, so neither can be read as the other. Archive files written
  before the column existed have no `api_key_id` key and are read as null.

## What a consumer sets up

0. **Upgrading an existing database** (the major version that adds `request_id`): add the column in a migration,
   `ALTER TABLE audit_log ADD COLUMN request_id TEXT;`. On a partitioned `audit_log` the statement runs on the parent and
   reaches every partition; it needs no `UPDATE`, so the append-only trigger does not object. Run it as the owner.

1. Add `prisma/sql/audit_log_append_only.sql` to one of your own Prisma migrations (a hand-edited `migration.sql`; the
   generator ships no migrations). Clean up any existing `audit_log.metadata` that holds personal data first.
2. Create the application role with SQL `CREATE ROLE` (roles made in the Neon console or API are `neon_superuser` members),
   apply `audit_log_app_role.sql` for it, and switch the application's connection string to it. Migrations and the retention
   procedure keep using the owner role. The role-and-connection steps (password, connection strings, per-branch roles,
   verification) are listed under "Switching the application to the restricted role" below.
   That template covers `audit_log` and `audit_log_digest` only. Give the role its rights on every other table yourself
   (for example `GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public`, plus `USAGE` on sequences) and set
   `ALTER DEFAULT PRIVILEGES` as the owner so tables created by later migrations are covered too.
   Re-run `audit_log_append_only.sql` on an existing database to pick up the `SECURITY DEFINER` function.
3. Provide write-once storage (see "Write-once storage adapters" below) and schedule the digest job against it.
4. Define the retention procedure: when a partition passes the online retention period, export it, copy the file to the write-once
   bucket, then as the owner `ALTER TABLE audit_log DETACH PARTITION audit_log_YYYY_MM; DROP TABLE audit_log_YYYY_MM;` and log the
   run. No row-level `DELETE` is involved.
5. Limit who holds owner-role and database console access and keep a record of its use.

## Switching the application to the restricted role

A consumer's own runbook is the place for its exact commands; a consumer generated from this repository that follows the
steps below ends with a working restricted role. The reference runbook of the app-template consumer is
`docs/knowledge/audit-log-operations.md` in that repository.

These steps change a deployed database. A person with access to it performs them; an automated agent does not, and no
password or connection string is ever passed on a command line or recorded in a repository.

1. **`CREATE ROLE ... LOGIN` sets no password.** Until one is set, a connection as the role fails with
   `password authentication failed`.
2. **Set the password with a plaintext `ALTER ROLE`, fed through standard input.** Neon does not accept a hashed password,
   which is what psql's `\password` sends, and a role created with SQL needs a high-entropy password (generate a long random
   one). Feed `ALTER ROLE app_runtime PASSWORD '...'` to `psql` on standard input, so the password appears neither in the
   process arguments nor in the psql history.
3. **Assemble the connection strings by hand.** The Neon console's Connect dialog lists only roles that Neon manages, so a
   role created with SQL is not offered. `DATABASE_URL` is the restricted role with the pooled host; `DIRECT_URL` is the
   owner with the unpooled host (read only by the Prisma CLI for `migrate deploy`).
4. **Create the role on every Neon branch.** Neon roles belong to a branch: staging and production each need their own
   `app_runtime`, with its own password.
5. **Verify as the restricted role, with its own credentials.** When switching `PGUSER` in a shell, switch `PGPASSWORD` as
   well; a leftover owner password makes a wrong-password failure indistinguishable from a missing grant. `SELECT
   current_user` returns `app_runtime`, and `TRUNCATE audit_log` fails with `permission denied`.
6. **Record the restricted role's URL so a re-run keeps it.** `scripts/vercel-setup.sh` and
   `scripts/vercel-env.sh inject` inject the owner's pooled URL as `DATABASE_URL`, which would overwrite a
   `DATABASE_URL` set to the restricted role. Put the role's pooled connection string in `.env.production.local` as
   `DATABASE_URL_APP_PROD` (Production) and `DATABASE_URL_APP_STAGING` (Preview). When one is set, the script injects it
   as `DATABASE_URL` for that target and says so; `DIRECT_URL` stays the owner's unpooled URL, because migrations need
   the owner. When it is not set, every run prints a warning that `DATABASE_URL` is being set to the owner's URL. The
   script never creates the role or handles its password beyond reading that file. Re-running it on branches that also
   have `app_runtime` is supported: Step A always asks `neonctl` for the owner role's URLs by name (`NEON_OWNER_ROLE`,
   default `neondb_owner`; set it in `.env.production.local` if the owner role has another name), so the second role does
   not make it fail with `Multiple roles found for the branch`.
7. **Create the search indexes as the owner.** The generated `ensureSearchIndexes()` (`lib/db-init.ts`, run from
   `instrumentation.ts` on every cold start) reads `pg_indexes` and runs `CREATE INDEX CONCURRENTLY` only for indexes that
   are missing. A role that does not own the tables cannot create them (`42501`, `must be owner of table`), so it logs one
   warning naming the missing indexes and skips them. After the switch, and after any deploy that adds a searchable field
   or an `x-trigram-filter` column, run `scripts/create-gin-indexes.sql` as the owner (`DIRECT_URL`). With every index
   present the function does nothing and logs nothing.

The scheduled task `audit_log_ensure_partitions` writes a completion record to `scheduled_task_run`. If that table is
missing from the database, the run fails with `The table public.scheduled_task_run does not exist in the current
database`; see "Consumer migration" in `docs/knowledge/scheduled-task-operations.md`.

## Recovering when the default partition already holds a month's rows

If `audit_log_ensure_partitions` (or `ensure-partitions`) did not run before a month began — for example because nothing
called the scheduled tasks at all — that month's rows land in `audit_log_default`, and creating the month's partition then
fails:

```
updated partition constraint for default partition "audit_log_default" would be violated by some row
```

(Prisma reports it as `Raw query failed. Code: 23514`.) The rows cannot be moved with `DELETE`: the append-only trigger
rejects it for the owner too (`audit_log_default is append-only: DELETE is not allowed`). The procedure below moves them
without changing any row. Checked on PostgreSQL 18 against a database set up with this repository's
`audit_log_append_only.sql` and `audit_log_app_role.sql`: 900 rows of two months in the default partition, the partition
creation failing as above, then the procedure; the rows afterwards were identical (same MD5 over every row in
`created_at`, `id` order), so `verify` has nothing to report for them, and the restricted role could still `INSERT`
and still could not `DELETE`. `verify` itself was not run in that check: run it before step 3.

Run it as the owner, during a quiet period, after a backup. These steps change a deployed database; a person with
access to it performs them (see "Switching the application to the restricted role" for the same rule).

1. In one transaction, swap the default partition out and move its rows through the parent:

   ```sql
   BEGIN;
   ALTER TABLE audit_log DETACH PARTITION audit_log_default;
   ALTER TABLE audit_log_default RENAME TO audit_log_default_old;
   CREATE TABLE audit_log_default PARTITION OF audit_log DEFAULT;
   -- one monthly partition for every month that has rows in the old default
   SELECT DISTINCT audit_log_create_month_partition(
            date_trunc('month', created_at AT TIME ZONE 'UTC') AT TIME ZONE 'UTC')
     FROM audit_log_default_old;
   INSERT INTO audit_log SELECT * FROM audit_log_default_old;
   -- expect equal counts, and 0 rows left in the new default
   SELECT (SELECT count(*) FROM audit_log_default_old) AS moved_from,
          (SELECT count(*) FROM audit_log_default)     AS in_new_default;
   COMMIT;
   ```

   A partition created with `PARTITION OF` gets the parent's indexes and the append-only row trigger automatically.
   `audit_log_app_role.sql` grants the application role on the parent only, which is where the application reads and
   writes, so the new tables need no grant of their own; if your own runbook granted anything on `audit_log_default`,
   repeat it for the new one. `INSERT ... SELECT *` works because the old default has the parent's column order.
2. Run `audit_log_ensure_partitions` (or `npm run audit-log:digest -- ensure-partitions`) and `verify`
   (`audit_log_digest_verify`). Both must pass.
3. `DROP TABLE audit_log_default_old;` Do not leave it lying around: **a detached partition loses the cloned
   append-only trigger** (checked on PostgreSQL 18), so until it is dropped its rows can be changed by the owner,
   and nothing reads them any more. The application role has no grant on it.

Prevent a repeat by making sure something calls the scheduled tasks (`scheduled-task-operations.md`, "Nothing calls this
unless something outside the repo calls it").

## If personal data ends up in `metadata` anyway

Removing it needs the owner to disable the trigger in a recorded maintenance step. That shows up as a digest mismatch for the
period; resolve it by recording a new digest with a written reason while the original storage copy stays.
