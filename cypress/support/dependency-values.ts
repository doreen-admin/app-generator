/**
 * Runtime for the hand-written dependency-value hook of generated test helpers.
 *
 * A generated `cypress/support/<entity>/helper.ts` creates the parent rows
 * (dependencies) its entity needs. Before each create, and before each
 * find-or-create lookup, it passes the values through the entity's
 * `helper_custom.ts` `dependencyValues(key, defaults)` and uses what comes back.
 * This module checks the returned values and fails closed.
 *
 * Rules (the error names the dependency key and the column):
 *   - a column that was supplied may keep its value or be a plain column the
 *     hook changes; a foreign-key or system column may not be changed or removed
 *   - a column that was not supplied must be a plain (non-foreign-key) column of
 *     the dependency's model
 */

export type DependencyColumns = {
  /** Plain columns of the dependency's model (not foreign keys, not system columns). */
  scalars: readonly string[];
  /** Foreign-key columns and system columns: the hook may not reassign these. */
  protectedColumns: readonly string[];
};

export type DependencyHook = (
  key: never,
  defaults: Record<string, unknown>,
) => Record<string, unknown>;

type Values = Record<string, unknown>;

function check(
  key: string,
  model: string,
  columns: DependencyColumns | undefined,
  defaults: Values,
  returned: Values,
): Values {
  if (returned === null || typeof returned !== 'object' || Array.isArray(returned)) {
    throw new Error(
      `dependencyValues(${JSON.stringify(key)}) must return an object of column values (dependency model ${model}).`,
    );
  }
  const scalars = new Set(columns?.scalars ?? []);
  const locked = new Set(columns?.protectedColumns ?? []);
  for (const column of Object.keys(returned)) {
    const supplied = Object.prototype.hasOwnProperty.call(defaults, column);
    if (supplied && returned[column] === defaults[column]) continue;
    if (locked.has(column)) {
      throw new Error(
        `dependencyValues(${JSON.stringify(key)}) changed "${column}" on ${model}: foreign-key and system columns cannot be reassigned.`,
      );
    }
    if (!supplied && !scalars.has(column)) {
      throw new Error(
        `dependencyValues(${JSON.stringify(key)}) returned "${column}", which is not a plain column of ${model}.`,
      );
    }
  }
  for (const column of Object.keys(defaults)) {
    if (!(column in returned) && locked.has(column)) {
      throw new Error(
        `dependencyValues(${JSON.stringify(key)}) dropped "${column}" on ${model}: foreign-key and system columns cannot be removed.`,
      );
    }
  }
  return returned;
}

/** Values for a dependency row about to be created. */
export function dependencyData(
  hook: DependencyHook,
  columnsByModel: Record<string, DependencyColumns>,
  key: string,
  model: string,
  defaults: Values,
): Values {
  const returned = (hook as (k: string, d: Values) => Values)(key, defaults);
  return check(key, model, columnsByModel[model], defaults, returned);
}

/**
 * The `where` of a find-or-create lookup. The hook receives the lookup columns
 * as `defaults`, so a row that only matches the default value is not reused.
 */
export function dependencyLookup(
  hook: DependencyHook,
  columnsByModel: Record<string, DependencyColumns>,
  key: string,
  model: string,
  where: Values,
): Values {
  const returned = (hook as (k: string, d: Values) => Values)(key, where);
  return check(key, model, columnsByModel[model], where, returned);
}

// ---------------------------------------------------------------------------
// afterDependencies(): relations among the dependency rows (Issue #1495)
// ---------------------------------------------------------------------------

/** A row the generated helper created or reused, as it hands it to the specs. */
export type DependencyRow = { id: string } & Record<string, unknown>;

/**
 * When the helper calls the hook:
 *   'dependencies'  at the end of populate<Entity>Dependencies(), with every
 *                   dependency row it returns
 *   'record'        in populate<Entity>Data() / populate<Entity>FullData(),
 *                   before each record is written, with the rows that record
 *                   uses (the shared dependencies and the rows made for it)
 */
export type DependencyRowsScope = 'dependencies' | 'record';

export type AfterDependenciesHook = (
  scope: DependencyRowsScope,
  rows: never,
  db: never,
) => Promise<void> | void;

type ModelDelegate = {
  findUnique(args: { where: { id: string } }): Promise<Record<string, unknown> | null>;
};

type Watched = { name: string; model: string; id: string; columns: string[]; before: Record<string, unknown> };

const sameValue = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/**
 * Runs the hand-written `afterDependencies(scope, rows, db)` hook of a
 * generated helper, if the helper_custom.ts defines one (a file generated
 * before Issue #1495 does not; then nothing happens).
 *
 * The hook may create rows and connect many-to-many relations among the given
 * rows. It may not change their foreign-key or system columns, which the specs
 * rely on as returned: the rows are read before and after the hook, and a
 * changed or deleted row throws, naming the row and the column. `updated_at`
 * is not compared, because connecting a relation through an update moves it.
 */
export async function afterDependencyRows(
  hook: AfterDependenciesHook | undefined,
  db: unknown,
  columnsByModel: Record<string, DependencyColumns>,
  modelsByRow: Record<string, string>,
  scope: DependencyRowsScope,
  rows: Record<string, unknown>,
): Promise<void> {
  if (typeof hook !== 'function') return;
  const given: Record<string, DependencyRow> = {};
  for (const [name, row] of Object.entries(rows)) {
    if (row && typeof row === 'object' && typeof (row as { id?: unknown }).id === 'string') {
      given[name] = row as DependencyRow;
    }
  }
  if (Object.keys(given).length === 0) return;

  const delegates = db as Record<string, ModelDelegate>;
  const watched: Watched[] = [];
  const seen = new Set<string>();
  for (const [name, row] of Object.entries(given)) {
    const model = modelsByRow[name];
    if (!model || !delegates[model] || seen.has(`${model}:${row.id}`)) continue;
    seen.add(`${model}:${row.id}`);
    const columns = (columnsByModel[model]?.protectedColumns ?? []).filter((c) => c !== 'updated_at');
    const before = await delegates[model].findUnique({ where: { id: row.id } });
    if (before) watched.push({ name, model, id: row.id, columns, before });
  }

  await (hook as (s: DependencyRowsScope, r: Record<string, DependencyRow>, d: unknown) => Promise<void> | void)(
    scope,
    given,
    db,
  );

  for (const w of watched) {
    const after = await delegates[w.model].findUnique({ where: { id: w.id } });
    if (!after) {
      throw new Error(
        `afterDependencies(${JSON.stringify(scope)}) deleted the "${w.name}" dependency row (${w.model} ${w.id}).`,
      );
    }
    for (const column of w.columns) {
      if (!(column in w.before)) continue;
      if (!sameValue(w.before[column], after[column])) {
        throw new Error(
          `afterDependencies(${JSON.stringify(scope)}) changed "${column}" on ${w.model} (dependency "${w.name}"): ` +
            'foreign-key and system columns of the rows the helper created cannot be reassigned.',
        );
      }
    }
  }
}
