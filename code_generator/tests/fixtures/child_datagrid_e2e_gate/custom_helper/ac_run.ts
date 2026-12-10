// Hand-written test-helper hooks for the ac_run fixture entity. Copied by
// scripts/compose_child_datagrid_e2e_fixture.py to cypress/support/ac_run/helper_custom.ts in the
// disposable app copy, before generate-code, so the write-once stub is not written.
//
// The generated helper creates a plan, a version of that plan and a parameter set, but not the
// many-to-many link between the parameter set and the version (a relation, which
// dependencyValues() cannot add). Without it the parameter-set picker offers nothing and the save
// rule (custom_validation/ac_run.ts) refuses the record. afterDependencies() adds the link
// (Issue #1495).
import type { prisma } from '../db-helpers';
import type { DependencyKey, DependencyRows } from './helper';

export function dependencyValues(
  _key: DependencyKey,
  defaults: Record<string, unknown>,
): Record<string, unknown> {
  return defaults;
}

export async function afterDependencies(
  _scope: 'dependencies' | 'record',
  rows: DependencyRows,
  db: typeof prisma,
): Promise<void> {
  if (!rows.acParam || !rows.acVersion) return;
  // connect is idempotent, so a second call for the same rows changes nothing.
  await db.ac_param.update({
    where: { id: rows.acParam.id },
    data: { ac_versions: { connect: [{ id: rows.acVersion.id }] } },
  });
}
