-- user.api_key_hash (one key per user) -> api_key (several keys per user, each
-- optionally limited to roles) template. Issue #1124.
--
-- A consumer adds these statements to one of its own Prisma migrations (a
-- hand-edited migration.sql) at deployment time; the generator ships no
-- migrations. See docs/knowledge/api-key-scope.md ("Consumer migration").
--
-- Existing keys keep working with the same permissions: each user's key moves
-- to an api_key row with the same hash and expiry, named 'Default', not
-- restricted (every permission of its user, as before). No key is rotated. The
-- start of a stored key is unknown (only its hash exists), so its hint is
-- '(migrated)'.
--
-- The DDL is what `prisma migrate diff` produces for prisma/schema.prisma; the
-- UPDATE/INSERT in between moves the data before the old columns are dropped.
-- Run it once, as the table owner. It is not idempotent on purpose: a second
-- run fails at the first statement because api_key already exists.

BEGIN;

CREATE TABLE "api_key" (
    "id" TEXT NOT NULL,
    "user_id" TEXT NOT NULL,
    "name" TEXT NOT NULL,
    "key_hash" TEXT NOT NULL,
    "key_hint" TEXT NOT NULL,
    "restricted" BOOLEAN NOT NULL DEFAULT false,
    "issued_at" TIMESTAMPTZ(0) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    "expires_at" TIMESTAMPTZ(0),

    CONSTRAINT "api_key_pkey" PRIMARY KEY ("id")
);

CREATE TABLE "_ApiKeyRoles" (
    "A" TEXT NOT NULL,
    "B" TEXT NOT NULL,

    CONSTRAINT "_ApiKeyRoles_AB_pkey" PRIMARY KEY ("A","B")
);

CREATE UNIQUE INDEX "api_key_key_hash_key" ON "api_key"("key_hash");
CREATE INDEX "api_key_user_id_idx" ON "api_key"("user_id");
CREATE INDEX "_ApiKeyRoles_B_index" ON "_ApiKeyRoles"("B");

ALTER TABLE "api_key" ADD CONSTRAINT "api_key_user_id_fkey" FOREIGN KEY ("user_id") REFERENCES "user"("id") ON DELETE CASCADE ON UPDATE CASCADE;
ALTER TABLE "_ApiKeyRoles" ADD CONSTRAINT "_ApiKeyRoles_A_fkey" FOREIGN KEY ("A") REFERENCES "api_key"("id") ON DELETE CASCADE ON UPDATE CASCADE;
ALTER TABLE "_ApiKeyRoles" ADD CONSTRAINT "_ApiKeyRoles_B_fkey" FOREIGN KEY ("B") REFERENCES "role"("id") ON DELETE CASCADE ON UPDATE CASCADE;

-- One key per user that has one. A key of an erased user is not carried over
-- (anonymizeUser() cleared it; a non-empty value there would be stale).
INSERT INTO "api_key" ("id", "user_id", "name", "key_hash", "key_hint", "restricted", "issued_at", "expires_at")
SELECT 'migrated_' || "id", "id", 'Default', "api_key_hash", '(migrated)', false,
       COALESCE("api_key_issued_at", CURRENT_TIMESTAMP), "api_key_expires_at"
FROM "user"
WHERE "api_key_hash" IS NOT NULL AND "api_key_hash" <> '' AND "anonymized_at" IS NULL;

DROP INDEX IF EXISTS "user_api_key_hash_idx";
ALTER TABLE "user" DROP COLUMN "api_key_expires_at",
DROP COLUMN "api_key_hash",
DROP COLUMN "api_key_issued_at";

-- The API key a request authenticated with, on each audit row written from now on.
ALTER TABLE "audit_log" ADD COLUMN "api_key_id" TEXT;

COMMIT;
