// Hand-written validation for the ac_run fixture entity. Copied by
// scripts/compose_child_datagrid_e2e_fixture.py to lib/ac_run/service_validation_custom.ts in the
// disposable app copy, before generate-code, so the write-once stub is not written.
//
// The save refuses what the narrowed pickers would not offer (Issue #1493): a version of another
// plan (field ac_version_id) and a parameter set not linked to the version (field ac_param_id).
// The generator does not add this check; an x-autocomplete-context filter narrows the picker only.
import { AppError } from '@/lib/_errors';

type Db = {
  ac_version: { findUnique(args: object): Promise<{ ac_plan_id: string } | null> };
  ac_param: { count(args: object): Promise<number> };
};

export async function validateCustomRules(
  tx: unknown,
  data: Record<string, unknown>,
  _currentId: string | null,
  prevRow: Record<string, unknown> | null,
  _actorId: string,
): Promise<void> {
  const db = tx as Db;
  const value = (key: string) => (key in data ? data[key] : prevRow?.[key]);
  const planId = value('ac_plan_id');
  const versionId = value('ac_version_id');
  const paramId = value('ac_param_id');
  if (typeof versionId === 'string' && versionId !== '') {
    const version = await db.ac_version.findUnique({ where: { id: versionId }, select: { ac_plan_id: true } });
    if (!version || version.ac_plan_id !== planId) {
      throw new AppError('VALIDATION', 'internal: version of another plan', 'ac_version_id');
    }
  }
  if (typeof paramId === 'string' && paramId !== '') {
    const linked = typeof versionId === 'string'
      ? await db.ac_param.count({ where: { id: paramId, ac_versions: { some: { id: versionId } } } })
      : 0;
    if (linked === 0) {
      throw new AppError('VALIDATION', 'internal: parameter set not linked to the version', 'ac_param_id');
    }
  }
}
