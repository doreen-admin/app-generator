-- dashboard_widget.filter_field / filter_value (one exact-match filter) ->
-- dashboard_widget.filter_conditions (a list of conditions, the entity list's
-- filter model) template. Issue #907.
--
-- A consumer adds these statements to one of its own Prisma migrations (a
-- hand-edited migration.sql) at deployment time; the generator ships no
-- migrations. See docs/knowledge/dashboard-guide.md ("Upgrading widgets with
-- the former single filter").
--
-- Each widget that had a filter (both columns set and not empty) gets one
-- condition { "field": <filter_field>, "operator": "equals", "value":
-- <filter_value> }: an exact match, as before (case-insensitive for a text
-- field). Every other widget gets an empty list. The value is kept as stored:
-- a foreign key filter keeps the id it held, which the widget editor lists
-- beside its filter panel, where it can be removed and replaced by a filter on
-- the reference's label.
--
-- The DDL is what `prisma migrate diff` produces for prisma/schema.prisma; the
-- UPDATE in between moves the data before the old columns are dropped (Prisma's
-- own diff drops them first). Run it once, as the table owner. It is not
-- idempotent on purpose: a second run fails at the first statement because
-- filter_conditions already exists.

BEGIN;

ALTER TABLE "dashboard_widget" ADD COLUMN "filter_conditions" JSONB NOT NULL DEFAULT '[]';

UPDATE "dashboard_widget"
SET "filter_conditions" = jsonb_build_array(
  jsonb_build_object('field', "filter_field", 'operator', 'equals', 'value', "filter_value")
)
WHERE "filter_field" IS NOT NULL AND "filter_field" <> ''
  AND "filter_value" IS NOT NULL AND "filter_value" <> '';

ALTER TABLE "dashboard_widget" DROP COLUMN "filter_field",
DROP COLUMN "filter_value";

COMMIT;
