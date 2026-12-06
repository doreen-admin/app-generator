// Core aggregation logic. The caller authenticates and passes the acting user's id; this module
// enforces the user's read permission on the entity and applies the entity's row-level read scope
// (organization isolation, x-self-only, x-filter-values) to every query. Used by both the
// 'use server' aggregateForWidget wrapper (session auth) and the REST API route (API-key auth).
import prisma from '@/lib/prisma';
import { DASHBOARDABLE_ENTITIES, findDashboardEntity, findDashboardField, DashboardField } from './catalog';
import { requireDashboardReadScope, tryDashboardReadScope, combineWhere } from './access-where';
import {
  duplicateLabelsProblem,
  findWidgetProblems,
  summedField,
  WidgetProblemError,
  type WidgetAggregate,
  type WidgetInput,
} from './widget-problem';
import { ValueSum, sumValueToNumber } from './value-sum';
import { conditionClauses, parseFilterConditions, EMPTY_FILTER_SPEC, type FilterCondition } from './filter-conditions';
import { DEFAULT_TIMEZONE, type Timezone } from '@/lib/_timezone';
import { labelSelect, renderLabel } from '@/lib/_label_parts';
import {
  truncateToBucket,
  formatBucketKey,
  bucketKeyOf,
  resolveBucketZone,
  type BucketGranularity,
} from './time-bucket';

export { truncateToBucket };

// Type definitions live here to avoid circular imports with aggregate.ts.
// `count` is the bar's value: the number of records, or the sum of the widget's value field (Issue #1473). The name
// is kept so the REST response did not change shape.
export type AggregateBucket = { label: string; count: number };
export type { BucketGranularity, FilterCondition, WidgetAggregate };

/** What each record adds to its bar (Issue #1473): 1 (`count`, the default) or the value of `value_field` (`sum`). */
export type WidgetMeasure = { aggregate?: string | null; value_field?: string | null };

// The resolved measure: null counts records, a field name sums that field.
type Summed = string | null;

// The summed field's name as the catalog spells it, not as the request does. findWidgetProblems has already rejected a
// name that is not one of the entity's value fields; taking the catalog's own string keeps a request value out of every
// Prisma argument key (`_sum`, `select`), which CodeQL reports as js/remote-property-injection (PR #1474).
function resolveSummed(entityName: string, measure: WidgetMeasure): Summed {
  const requested = summedField(measure);
  if (!requested) return null;
  const valueField = findDashboardEntity(entityName)?.value_fields.find((f) => f.name === requested);
  if (!valueField) throw new Error(`Value field '${requested}' not found on '${entityName}'`);
  return valueField.name;
}

// groupBy arguments and the value of one groupBy row, for the measure.
function measureArgs(summed: Summed): Record<string, unknown> {
  return summed ? { _sum: { [summed]: true } } : { _count: { id: true } };
}
function measureOfRow(summed: Summed, row: Record<string, unknown>): number {
  if (!summed) return (row._count as { id: number }).id;
  return sumValueToNumber((row._sum as Record<string, unknown> | undefined)?.[summed]);
}

// `timezone` is set only when time buckets were computed in a zone other than UTC, so the caller
// can label the chart with the zone's translated name. `value_field` is set only for a sum (Issue #1473): the values
// are sums of that field, not record counts.
export type AggregateOutput =
  | { kind: 'single'; data: AggregateBucket[]; timezone?: Timezone; value_field?: string }
  | { kind: 'multi'; categories: string[]; series: { label: string; data: number[] }[]; timezone?: Timezone; value_field?: string };

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyPrismaModel = { groupBy: (args: any) => Promise<any[]>; findMany: (args: any) => Promise<any[]> };

function getModelClient(name: string): AnyPrismaModel {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const client = (prisma as any)[name] as AnyPrismaModel | undefined;
  if (!client) throw new Error(`Prisma model '${name}' not found`);
  return client;
}

// A key that is equal for equal raw values. Prisma returns a new Date object per row, so `includes` / `===` on the raw
// value would keep every timestamp apart. A Date is keyed by its ISO string, which keeps the milliseconds, so two
// instants in the same second stay two values. The key is internal: labels use `String(value)` (no milliseconds), so
// such two values share a label and the widget reports `duplicateLabels`.
function rawKey(raw: unknown): string {
  if (raw == null) return '\u0000null';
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
    return new Map(rawValues.map((v) => [rawKey(v), String(v)]));
  }
  const ids = rawValues.filter((v): v is string => typeof v === 'string' && v.length > 0);
  return lookupFkLabels(field, ids, userId);
}

// FK labels come from the target entity, so the target's read permission and row scope apply too.
// A target the viewer cannot read yields no labels (the caller shows '(unknown)'). The entities a dotted labelField
// passes through are not checked again: the label reads as it does in the entity's lists and forms.
// The label is composed from the labelField's parts (one path, or a list of paths, each possibly dotted: Issue #1450,
// #1464) by the rules the list uses (renderLabel), so a category reads as the FK column does in the list. A row whose
// parts are all empty is '(unnamed)'. Two targets with the same composed label are reported by the caller
// (assertUniqueLabels, Issue #1462).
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
    select: { ...labelSelect(field.fk_label_parts), id: true },
  });
  for (const t of targets as Array<Record<string, unknown>>) {
    map.set(String(t.id), renderLabel(t, field.fk_label_parts) ?? '(unnamed)');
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
  return labelMap.get(rawKey(raw)) ?? (field.kind === 'fk' ? '(unknown)' : String(raw));
}

// A bucket's value is added up in TypeScript: a record count, or an exact sum of the value field (value-sum.ts).
class BucketValue {
  private records = 0;
  private readonly sum = new ValueSum();
  add(summed: Summed, row: Record<string, unknown>): void {
    if (summed) this.sum.add(row[summed]);
    else this.records += 1;
  }
  value(summed: Summed): number {
    return summed ? this.sum.toNumber() : this.records;
  }
}

// Fetch all rows and group by timestamp bucket in TypeScript (no raw SQL).
async function aggregateBucketSingle(
  entityName: string,
  field: DashboardField,
  bucket: BucketGranularity,
  where: Record<string, unknown> | undefined,
  zone: Timezone,
  summed: Summed,
): Promise<{ kind: 'single'; data: AggregateBucket[]; timezone?: Timezone }> {
  const rows = await getModelClient(entityName).findMany({
    select: { [field.name]: true, ...(summed ? { [summed]: true } : {}) },
    where,
  }) as Array<Record<string, unknown>>;

  const values = new Map<string, BucketValue>();
  for (const row of rows) {
    const val = row[field.name];
    const key = bucketKeyOf(val, bucket, zone);
    if (!values.has(key)) values.set(key, new BucketValue());
    values.get(key)!.add(summed, row);
  }

  const sorted = [...values.entries()].sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0);
  const data = sorted.map(([key, value]) => ({
    label: key === '(unspecified)' ? key : formatBucketKey(key, bucket),
    count: value.value(summed),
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
  summed: Summed,
): Promise<{ kind: 'multi'; categories: string[]; series: { label: string; data: number[] }[]; timezone?: Timezone }> {
  const rows = await getModelClient(entityName).findMany({
    select: { [catField.name]: true, [serField.name]: true, ...(summed ? { [summed]: true } : {}) },
    where,
  }) as Array<Record<string, unknown>>;

  // Accumulate (bucketKey, seriesKey) → count or sum
  const counts = new Map<string, Map<string, BucketValue>>();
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
    if (!inner.has(serKey)) inner.set(serKey, new BucketValue());
    inner.get(serKey)!.add(summed, row);
  }
  const rawSerVals = distinctRaw(rows.map((r) => r[serField.name]));

  bucketOrder.sort((a, b) => a < b ? -1 : a > b ? 1 : 0);
  const categories = bucketOrder.map((k) => k === '(unspecified)' ? k : formatBucketKey(k, bucket));
  assertUniqueLabels(entityName, 'group_by_field', catField, categories);
  const serLabels = await buildLabelMap(serField, rawSerVals, userId);

  const series = rawSerVals.map((sv) => ({
    label: applyLabel(serLabels, sv, serField),
    data: bucketOrder.map((bk) => counts.get(bk)?.get(rawKey(sv))?.value(summed) ?? 0),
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
  summed: Summed,
): Promise<{ kind: 'multi'; categories: string[]; series: { label: string; data: number[] }[] }> {
  const rows = await getModelClient(entityName).groupBy({
    by: [catField.name, serField.name],
    ...measureArgs(summed),
    where,
  });

  const rawCatSet = distinctRaw(rows.map((r) => r[catField.name]));
  const rawSerSet = distinctRaw(rows.map((r) => r[serField.name]));
  const countOf = new Map<string, number>();
  for (const r of rows) {
    countOf.set(`${rawKey(r[catField.name])}\u0000${rawKey(r[serField.name])}`, measureOfRow(summed, r));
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
  measure?: WidgetMeasure,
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
    aggregate: measure?.aggregate,
    value_field: measure?.value_field,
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
  // The checks above accepted the measure: a sum names a value field of the data source.
  const summed = resolveSummed(entityName, request);
  const output = await aggregateRows(userId, entityName, field, groupByField, seriesField, groupByBucket, where, zone, summed);
  return summed ? { ...output, value_field: summed } : output;
}

async function aggregateRows(
  userId: string,
  entityName: string,
  field: DashboardField,
  groupByField: string,
  seriesField: string | undefined,
  groupByBucket: BucketGranularity | undefined,
  where: Record<string, unknown> | undefined,
  zone: Timezone,
  summed: Summed,
): Promise<AggregateOutput> {
  if (groupByBucket) {
    if (seriesField) {
      const serField = findDashboardField(entityName, seriesField)!;
      return aggregateBucketMultiSeries(entityName, field, serField, groupByBucket, where, zone, userId, summed);
    }
    return aggregateBucketSingle(entityName, field, groupByBucket, where, zone, summed);
  }

  if (seriesField) {
    const serField = findDashboardField(entityName, seriesField)!;
    return aggregateMultiSeries(entityName, field, serField, where, userId, summed);
  }

  const rows = await getModelClient(entityName).groupBy({
    by: [groupByField],
    ...measureArgs(summed),
    where,
  });

  const data = await singleSeriesData(field, rows, groupByField, userId, summed);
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
  summed: Summed,
): Promise<AggregateBucket[]> {
  // A null value is '(unspecified)' as in the multi-series paths (applyLabel); before Issue #1462 a nullable boolean
  // drew null and false as two bars labelled 'No'.
  if (field.kind === 'boolean') {
    return rows.map((r) => ({
      label: r[groupByField] == null ? '(unspecified)' : r[groupByField] ? 'Yes' : 'No',
      count: measureOfRow(summed, r),
    }));
  }

  if (field.kind === 'enum') {
    return rows.map((r) => {
      const idx = r[groupByField] as number | null;
      return { label: idx == null ? '(unspecified)' : field.enum_values[idx] ?? String(idx), count: measureOfRow(summed, r) };
    });
  }

  if (field.kind === 'number' || field.kind === 'datetime') {
    return rows.map((r) => ({
      label: r[groupByField] == null ? '(unspecified)' : String(r[groupByField]),
      count: measureOfRow(summed, r),
    }));
  }

  // FK
  const fkIds = rows
    .map((r) => r[groupByField])
    .filter((id): id is string => typeof id === 'string' && id.length > 0);
  const labelById = await lookupFkLabels(field, fkIds, userId);
  return rows.map((r) => ({
    label: r[groupByField] == null ? '(unspecified)' : labelById.get(String(r[groupByField])) ?? '(unknown)',
    count: measureOfRow(summed, r),
  }));
}
