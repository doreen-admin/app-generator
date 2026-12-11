import { describe, expect, it, vi } from 'vitest';
import {
  afterDependencyRows,
  type AfterDependenciesHook,
  type DependencyColumns,
} from '../../cypress/support/dependency-values';

// afterDependencyRows() runs the hand-written afterDependencies() hook of a generated Cypress
// test helper (Issue #1495) and refuses a hook that changed a foreign-key or system column of a
// row the helper created.
type Row = Record<string, unknown> & { id: string };

function fakeDb(rows: Row[]) {
  const store = new Map(rows.map((r) => [r.id, { ...r }]));
  const delegate = {
    findUnique: vi.fn(async ({ where }: { where: { id: string } }) => {
      const row = store.get(where.id);
      return row ? { ...row } : null;
    }),
  };
  return { db: { version: delegate, plan: delegate }, store, delegate };
}

const COLUMNS: Record<string, DependencyColumns> = {
  version: { scalars: ['name'], protectedColumns: ['id', 'plan_id', 'created_at', 'updated_at', 'creator_id'] },
  plan: { scalars: ['name'], protectedColumns: ['id', 'created_at', 'updated_at', 'creator_id'] },
};
const MODELS = { version: 'version', version2: 'version', plan: 'plan' };

const version = { id: 'v1', name: 'V', plan_id: 'p1', created_at: '2025-01-01', updated_at: '2025-01-01', creator_id: 'u1' };
const plan = { id: 'p1', name: 'P', created_at: '2025-01-01', updated_at: '2025-01-01', creator_id: 'u1' };

const hook = (fn: (scope: string, rows: Record<string, Row>) => void | Promise<void>) =>
  fn as unknown as AfterDependenciesHook;

describe('afterDependencyRows', () => {
  it('does nothing when helper_custom.ts has no afterDependencies()', async () => {
    const { db, delegate } = fakeDb([version]);
    await afterDependencyRows(undefined, db, COLUMNS, MODELS, 'dependencies', { version });
    expect(delegate.findUnique).not.toHaveBeenCalled();
  });

  it('passes the scope and the rows that have an id, and the database client', async () => {
    const { db } = fakeDb([version, plan]);
    const seen: unknown[] = [];
    await afterDependencyRows(
      ((scope: string, rows: unknown, client: unknown) => {
        seen.push(scope, Object.keys(rows as object), client);
      }) as unknown as AfterDependenciesHook,
      db,
      COLUMNS,
      MODELS,
      'record',
      { version, plan, count: 3, missing: null },
    );
    expect(seen).toEqual(['record', ['version', 'plan'], db]);
  });

  it('accepts a hook that only touches updated_at (a many-to-many connect through an update)', async () => {
    const { db, store } = fakeDb([version]);
    await expect(
      afterDependencyRows(
        hook(() => {
          store.get('v1')!.updated_at = '2025-02-02';
          store.get('v1')!.name = 'renamed';
        }),
        db,
        COLUMNS,
        MODELS,
        'dependencies',
        { version },
      ),
    ).resolves.toBeUndefined();
  });

  it('refuses a hook that reassigns a foreign key, naming the row and the column', async () => {
    const { db, store } = fakeDb([version]);
    await expect(
      afterDependencyRows(
        hook(() => {
          store.get('v1')!.plan_id = 'p2';
        }),
        db,
        COLUMNS,
        MODELS,
        'dependencies',
        { version },
      ),
    ).rejects.toThrow('changed "plan_id" on version (dependency "version")');
  });

  it('refuses a hook that deletes a row it was given', async () => {
    const { db, store } = fakeDb([plan]);
    await expect(
      afterDependencyRows(hook(() => void store.delete('p1')), db, COLUMNS, MODELS, 'record', { plan }),
    ).rejects.toThrow('deleted the "plan" dependency row (plan p1)');
  });

  it('reads a row given under two names once, and skips a row of an unknown model', async () => {
    const { db, delegate } = fakeDb([version]);
    await afterDependencyRows(hook(() => undefined), db, COLUMNS, MODELS, 'dependencies', {
      version,
      version2: version,
      other: { id: 'x1' },
    });
    // once before and once after the hook
    expect(delegate.findUnique).toHaveBeenCalledTimes(2);
  });
});
