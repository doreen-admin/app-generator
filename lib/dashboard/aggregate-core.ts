// Core aggregation logic. The caller authenticates and passes the acting user's id; this module
// enforces the user's read permission on the entity and applies the entity's row-level read scope
// (organization isolation, x-self-only, x-filter-values) to every query. Used by both the
// 'use server' aggregateForWidget wrapper (session auth) and the REST API route (API-key auth).
import prisma from '@/lib/prisma';
import { DASHBOARDABLE_ENTITIES, findDashboardEntity, findDashboardField, DashboardField } from './catalog';
import { requireDashboardReadScope, tryDashboardReadScope, combineWhere } from './access-where';
import { duplicateLabelsProblem, findWidgetProblems, WidgetProblemError, type WidgetInput } from './widget-problem';
import { conditionClauses, parseFilterConditions, EMPTY_FILTER_SPEC, type FilterCondition } from './filter-conditions';
import { DEFAULT_TIMEZONE, type Timezone } from '@/lib/_timezone';
import {
  truncateToBucket,
  formatBucketKey,
  bucketKeyOf,
  resolveBucketZone,
  type BucketGranularity,
} from './time-bucket';

export { truncateToBucket };

// Type definitions live here to avoid circular imports with aggregate.ts.
export type AggregateBucket = { label: string; count: number };
export type { BucketGranularity, FilterCondition };

// `timezone` is set only when time buckets were computed in a zone other than UTC, so the caller
// can label the chart with the zone's translated name.
export type AggregateOutput =
  | { kind: 'single'; data: AggregateBucket[]; timezone?: Timezone }
  | { kind: 'multi'; categories: string[]; series: { label: string; data: number[] }[]; timezone?: Timezone };

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyPrismaModel = { groupBy: (args: any) => Promise<any[]>; findMany: (args: any) => Promise<any[]> };

function getModelClient(name: string): AnyPrismaModel {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const client = (prisma as any)[name] as AnyPrismaModel | undefined;
  if (!client) throw new Error(`Prisma model '${name}' not found`);
  return client;
}

// A key that is equal for equal raw values. Prisma returns a new Date object per row, so `includes` / `===` on the raw
// value would keep every timestamp apart, and `String(date)` drops the milliseconds, so two instants in the same second
// would share a key and a label. A Date is keyed (and labelled, see rawLabel) by its ISO string.
function rawKey(raw: unknown): string {
  if (raw == null) return '\u0000null';
  return raw instanceof Date ? raw.toISOString() : String(raw);
}

// The label of a number or date-time value: the value itself, a Date as its ISO string (unique per instant).
function rawLabel(raw: unknown): string {
  return raw instanceof Date ? raw.toISOString() : String(raw);
}

async function buildLabelMap(
  field: DashboardField,
  rawValues: unknown[],
  userId: string,
): Promise<Map<string, string>> {
  if (field.kind === 'boolean') {
    return new Map(rawValues.map((v) => [rawKey(v), v ? 'Yes' : 'No']));
  }
  if (field.kind === 'enum') {
    return new Map(
      rawValues.map((v) => {
        const idx = v as number;
        return [rawKey(v), field.enum_values[idx] ?? String(idx)];
      }),
    );
  }
  if (field.kind === 'number' || field.kind === 'datetime') {
    return new Map(rawValues.map((v) => [rawKey(v), rawLabel(v)]));
  }
  const ids = rawValues.filter((v): v is string => typeof v === 'string' && v.length > 0);
  return lookupFkLabels(field, ids, userId);
}

// A labelField may be a dotted path through relations (`test_plan.name`, Issue #1450). Prisma takes no dotted key in
// `select`, so the path becomes a nested select: 'name' -> { name: true },
// 'test_plan.name' -> { test_plan: { select: { name: true } } }.
export function buildLabelSelect(path: string): Record<string, unknown> {
  const parts = path.split('.');
  let select: Record<string, unknown> = { [parts[parts.length - 1]]: true };
  for (let i = parts.length - 2; i >= 0; i--) select = { [parts[i]]: { select } };
  return select;
}

// Follows the path through the row; a relation that is not set (null) at any step gives undefined.
export function readLabelPath(row: Record<string, unknown>, path: string): unknown {
  return path.split('.').reduce<unknown>(
    (cur, key) => (cur != null && typeof cur === 'object' ? (cur as Record<string, unknown>)[key] : undefined),
    row,
  );
}

// FK labels come from the target entity, so the target's read permission and row scope apply too.
// A target the viewer cannot read yields no labels (the caller shows '(unknown)'). The entities a dotted labelField
// passes through are not checked again: the label reads as it does in the entity's lists and forms.
async function lookupFkLabels(
  field: Extract<DashboardField, { kind: 'fk' }>,
  ids: string[],
  userId: string,
): Promise<Map<string, string>> {
  const map = new Map<string, string>();
  if (ids.length === 0) return map;
  const targetAccess = await tryDashboardReadScope(field.fk_target, userId);
  if (!targetAccess) return map;
  const targets = await getModelClient(field.fk_target).findMany({
    where: combineWhere(targetAccess, { id: { in: ids } }),
    select: { ...buildLabelSelect(field.fk_label_field), id: true },
  });
  for (const t of targets as Array<Record<string, unknown>>) {
    const label = readLabelPath(t, field.fk_label_field);
    map.set(String(t.id), label == null ? '(unnamed)' : String(label));
  }
  return map;
}

// The distinct raw values in order of first occurrence.
function distinctRaw(values: unknown[]): unknown[] {
  const byKey = new Map<string, unknown>();
  for (const v of values) if (!byKey.has(rawKey(v))) byKey.set(rawKey(v), v);
  return [...byKey.values()];
}

// Issue #1462: `labels` has one entry per distinct raw value. If two values share a label the chart would draw them as
// one, with wrong numbers, so the widget reports a problem instead.
function assertUniqueLabels(
  entityName: string,
  setting: 'group_by_field' | 'series_field',
  field: DashboardField,
  labels: string[],
): void {
  const problem = duplicateLabelsProblem(entityName, setting, field.name, labels);
  if (problem) throw new WidgetProblemError(problem);
}

function applyLabel(labelMap: Map<string, string>, raw: unknown, field: DashboardField): string {
  if (raw == null) return '(unspecified)';
  return labelMap.get(rawKey(raw)) ?? (field.kind === 'fk' ? '(unknown)' : rawLabel(raw));
}

// Fetch all rows and group by timestamp bucket in TypeScript (no raw SQL).
async function aggregateBucketSingle(
  entityName: string,
  field: DashboardField,
  bucket: BucketGranularity,
  where: Record<string, unknown> | undefined,
  zone: Timezone,
): Promise<{ kind: 'single'; data: AggregateBucket[]; timezone?: Timezone }> {
  const rows = await getModelClient(entityName).findMany({
    select: { [field.name]: true },
    where,
  }) as Array<Record<string, unknown>>;

  const counts = new Map<string, number>();
  for (const row of rows) {
    const val = row[field.name];
    const key = bucketKeyOf(val, bucket, zone);
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }

  const sorted = [...counts.entries()].sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0);
  const data = sorted.map(([key, count]) => ({
    label: key === '(unspecified)' ? key : formatBucketKey(key, bucket),
    count,
  }));
  assertUniqueLabels(entityName, 'group_by_field', field, data.map((d) => d.label));
  return {
    kind: 'single',
    data,
    ...(zone !== DEFAULT_TIMEZONE ? { timezone: zone } : {}),
  };
}

// Fetch all rows and group by (timestamp bucket × series value) in TypeScript.
async function aggregateBucketMultiSeries(
  entityName: string,
  catField: DashboardField,
  serField: DashboardField,
  bucket: BucketGranularity,
  where: Record<string, unknown> | undefined,
  zone: Timezone,
  userId: string,
): Promise<{ kind: 'multi'; categories: string[]; series: { label: string; data: number[] }[]; timezone?: Timezone }> {
  const rows = await getModelClient(entityName).findMany({
    select: { [catField.name]: true, [serField.name]: true },
    where,
  }) as Array<Record<string, unknown>>;

  // Accumulate (bucketKey, seriesKey) → count
  const counts = new Map<string, Map<string, number>>();
  const bucketOrder: string[] = [];

  for (const row of rows) {
    const tsVal = row[catField.name];
    const bucketKey = bucketKeyOf(tsVal, bucket, zone);
    const serKey = rawKey(row[serField.name]);

    if (!counts.has(bucketKey)) {
      counts.set(bucketKey, new Map());
      bucketOrder.push(bucketKey);
    }
    const inner = counts.get(bucketKey)!;
    inner.set(serKey, (inner.get(serKey) ?? 0) + 1);
  }
  const rawSerVals = distinctRaw(rows.map((r) => r[serField.name]));

  bucketOrder.sort((a, b) => a < b ? -1 : a > b ? 1 : 0);
  const categories = bucketOrder.map((k) => k === '(unspecified)' ? k : formatBucketKey(k, bucket));
  assertUniqueLabels(entityName, 'group_by_field', catField, categories);
  const serLabels = await buildLabelMap(serField, rawSerVals, userId);

  const series = rawSerVals.map((sv) => ({
    label: applyLabel(serLabels, sv, serField),
    data: bucketOrder.map((bk) => counts.get(bk)?.get(rawKey(sv)) ?? 0),
  }));
  assertUniqueLabels(entityName, 'series_field', serField, series.map((s) => s.label));

  return { kind: 'multi', categories, series, ...(zone !== DEFAULT_TIMEZONE ? { timezone: zone } : {}) };
}

async function aggregateMultiSeries(
  entityName: string,
  catField: DashboardField,
  serField: DashboardField,
  where: Record<string, unknown> | undefined,
  userId: string,
): Promise<{ kind: 'multi'; categories: string[]; series: { label: string; data: number[] }[] }> {
  const rows = await getModelClient(entityName).groupBy({
    by: [catField.name, serField.name],
    _count: { id: true },
    where,
  });

  const rawCatSet = distinctRaw(rows.map((r) => r[catField.name]));
  const rawSerSet = distinctRaw(rows.map((r) => r[serField.name]));
  const countOf = new Map<string, number>();
  for (const r of rows) {
    countOf.set(`${rawKey(r[catField.name])}\u0000${rawKey(r[serField.name])}`, r._count.id as number);
  }

  const [catLabels, serLabels] = await Promise.all([
    buildLabelMap(catField, rawCatSet, userId),
    buildLabelMap(serField, rawSerSet, userId),
  ]);

  const categories = rawCatSet.map((v) => applyLabel(catLabels, v, catField));
  assertUniqueLabels(entityName, 'group_by_field', catField, categories);

  const series = rawSerSet.map((sv) => ({
    label: applyLabel(serLabels, sv, serField),
    data: rawCatSet.map((cv) => countOf.get(`${rawKey(cv)}\u0000${rawKey(sv)}`) ?? 0),
  }));
  assertUniqueLabels(entityName, 'series_field', serField, series.map((s) => s.label));

  return { kind: 'multi', categories, series };
}

// Core aggregation — called by both the session-auth Server Action and the API-key-auth REST
// route with the acting user's id. Validates entity, fields and filter conditions via the catalog, then requires the
// user's read permission and scopes every query to the rows the user may read.
export async function aggregateForWidgetCore(
  userId: string,
  entityName: string,
  groupByField: string,
  seriesField?: string,
  filterConditions?: unknown,
  groupByBucket?: BucketGranularity,
  timezone?: string | null,
): Promise<AggregateOutput> {
  // Reject a request the data source cannot answer with a typed problem (not a bare message), so the caller can
  // say which setting is wrong and how to fix it. The chart-level rules (line needs a bucket, stack needs a series)
  // are checked on the stored widget, not here: this request carries no chart type.
  const request: WidgetInput = {
    entity_name: entityName,
    group_by_field: groupByField,
    series_field: seriesField,
    group_by_bucket: groupByBucket,
    timezone,
    filter_conditions: filterConditions,
  };
  const [problem] = findWidgetProblems(DASHBOARDABLE_ENTITIES, request);
  if (problem) throw new WidgetProblemError(problem);
  const field = findDashboardField(entityName, groupByField)!;

  // The conditions passed the checks above; the entity list's buildFilter turns them into Prisma clauses.
  const spec = findDashboardEntity(entityName)?.filter ?? EMPTY_FILTER_SPEC;
  const clauses = conditionClauses(spec, parseFilterConditions(filterConditions) ?? []);

  const zone = resolveBucketZone(timezone, field, groupByField);
  const access = await requireDashboardReadScope(entityName, userId);
  // The row scope first, then one clause per condition, all ANDed.
  const where = combineWhere([...access, ...clauses], undefined);

  if (groupByBucket) {
    if (seriesField) {
      const serField = findDashboardField(entityName, seriesField)!;
      return aggregateBucketMultiSeries(entityName, field, serField, groupByBucket, where, zone, userId);
    }
    return aggregateBucketSingle(entityName, field, groupByBucket, where, zone);
  }

  if (seriesField) {
    const serField = findDashboardField(entityName, seriesField)!;
    return aggregateMultiSeries(entityName, field, serField, where, userId);
  }

  const rows = await getModelClient(entityName).groupBy({
    by: [groupByField],
    _count: { id: true },
    where,
  });

  const data = await singleSeriesData(field, rows, groupByField, userId);
  assertUniqueLabels(entityName, 'group_by_field', field, data.map((d) => d.label));
  return { kind: 'single', data };
}

// One bucket per groupBy row (each row is a distinct value of the field), labelled as the field's kind says.
async function singleSeriesData(
  field: DashboardField,
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  rows: any[],
  groupByField: string,
  userId: string,
): Promise<AggregateBucket[]> {
  // A null value is '(unspecified)' as in the multi-series paths (applyLabel); before Issue #1462 a nullable boolean
  // drew null and false as two bars labelled 'No'.
  if (field.kind === 'boolean') {
    return rows.map((r) => ({
      label: r[groupByField] == null ? '(unspecified)' : r[groupByField] ? 'Yes' : 'No',
      count: r._count.id,
    }));
  }

  if (field.kind === 'enum') {
    return rows.map((r) => {
      const idx = r[groupByField] as number | null;
      return { label: idx == null ? '(unspecified)' : field.enum_values[idx] ?? String(idx), count: r._count.id };
    });
  }

  if (field.kind === 'number' || field.kind === 'datetime') {
    return rows.map((r) => ({
      label: r[groupByField] == null ? '(unspecified)' : rawLabel(r[groupByField]),
      count: r._count.id,
    }));
  }

  // FK
  const fkIds = rows
    .map((r) => r[groupByField])
    .filter((id): id is string => typeof id === 'string' && id.length > 0);
  const labelById = await lookupFkLabels(field, fkIds, userId);
  return rows.map((r) => ({
    label: r[groupByField] == null ? '(unspecified)' : labelById.get(String(r[groupByField])) ?? '(unknown)',
    count: r._count.id,
  }));
}
