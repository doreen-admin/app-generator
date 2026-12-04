import 'dotenv/config'
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { Client } from 'pg';

export type LegacyWidgetRow = { id: string; filter_field: string | null; filter_value: string | null };
export type MigratedWidgetRow = { id: string; filter_conditions: unknown };

/**
 * Runs prisma/sql/dashboard_widget_filter_conditions_migration.sql against a `dashboard_widget` table of the former
 * shape (filter_field / filter_value), created in a scratch schema of the test database so the app's own table is not
 * touched. Returns the migrated rows and the columns the table has afterwards; the scratch schema is dropped.
 */
export async function runDashboardFilterMigration(rows: LegacyWidgetRow[]): Promise<{ rows: MigratedWidgetRow[]; columns: string[] }> {
  const sql = await readFile(path.resolve(process.cwd(), 'prisma/sql/dashboard_widget_filter_conditions_migration.sql'), 'utf8');
  const client = new Client({ connectionString: process.env.DATABASE_URL });
  const schemaName = `dw_filter_migration_${process.pid}_${Date.now()}`;
  await client.connect();
  const schema = client.escapeIdentifier(schemaName);
  try {
    await client.query(`CREATE SCHEMA ${schema}`);
    await client.query(`SET search_path TO ${schema}`);
    await client.query('CREATE TABLE "dashboard_widget" ("id" TEXT PRIMARY KEY, "filter_field" TEXT, "filter_value" TEXT)');
    for (const row of rows) {
      await client.query('INSERT INTO "dashboard_widget" ("id", "filter_field", "filter_value") VALUES ($1, $2, $3)', [
        row.id, row.filter_field, row.filter_value,
      ]);
    }
    // The template unqualified: it reaches the scratch table through the search path, as it reaches the app's own
    // table in a consumer's migration.
    await client.query(sql);
    const migrated = await client.query<MigratedWidgetRow>('SELECT "id", "filter_conditions" FROM "dashboard_widget" ORDER BY "id"');
    const columns = await client.query<{ column_name: string }>(
      'SELECT column_name FROM information_schema.columns WHERE table_schema = $1 AND table_name = $2 ORDER BY column_name',
      [schemaName, 'dashboard_widget'],
    );
    return { rows: migrated.rows, columns: columns.rows.map((c) => c.column_name) };
  } finally {
    await client.query(`DROP SCHEMA IF EXISTS ${schema} CASCADE`).catch(() => undefined);
    await client.end();
  }
}
