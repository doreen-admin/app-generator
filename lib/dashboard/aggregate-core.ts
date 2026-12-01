// Core aggregation logic. The caller authenticates and passes the acting user's id; this module
// enforces the user's read permission on the entity and applies the entity's row-level read scope
// (organization isolation, x-self-only, x-filter-values) to every query. Used by both the
// 'use server' aggregateForWidget wrapper (session auth) and the REST API route (API-key auth).
import prisma from '@/lib/prisma';
import { DASHBOARDABLE_ENTITIES, findDashboardField, DashboardField } from './catalog';
import { requireDashboardReadScope, tryDashboardReadScope, combineWhere } from './access-where';
import { findWidgetProblems, WidgetProblemError, type WidgetInput } from './widget-problem';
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
export type AggregateFilter = { field: string; value: string } | null;
export type { BucketGranularity };

export type FilterCondition = {
  field: string;
  operator:
    | 'equals' | 'in' | 'contains' | 'not'    // string / enum
    | 'eq' | 'neq' | 'gt' | 'gte' | 'lt' | 'lte' | 'between'  // number
    | 'before' | 'after' | 'onOrBefore' | 'onOrAfter'          // datetime
    | 'is';                                                      // boolean
  values: (string | number | boolean)[];
};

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

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function buildConditionWhere(condition: FilterCondition): Record<string, any> {
  const { field, operator, values } = condition;
  const v0 = values[0];
  switch (operator) {
    case 'equals':
    case 'eq':
      return { [field]: { equals: v0 } };
    case 'neq':
      return { [field]: { not: v0 } };
    case 'not':
      return { [field]: { not: v0 } };
    case 'gt':
    case 'after':
      return { [field]: { gt: v0 } };
    case 'gte':
    case 'onOrAfter':
      return { [field]: { gte: v0 } };
    case 'lt':
    case 'before':
      return { [field]: { lt: v0 } };
    case 'lte':
    case 'onOrBefore':
      return { [field]: { lte: v0 } };
    case 'between':
      return { [field]: { gte: values[0], lte: values[1] } };
    case 'in':
      return { [field]: { in: values } };
    case 'contains':
      return { [field]: { contains: v0, mode: 'insensitive' } };
    case 'is':
      return { [field]: { equals: v0 } };
    default:
      return { [field]: { equals: v0 } };
  }
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function buildConditionsWhere(conditions: FilterCondition[]): Record<string, any> | undefined {
  if (!conditions.length) return undefined;
  if (conditions.length === 1) return buildConditionWhere(conditions[0]);
  return { AND: conditions.map(buildConditionWhere) };
}

async function buildLabelMap(
  field: DashboardField,
  rawValues: unknown[],
  userId: string,
): Promise<Map<string, string>> {
  if (field.kind === 'boolean') {
    return new Map(rawValues.map((v) => [String(v), v ? 'Yes' : 'No']));
  }
  if (field.kind === 'enum') {
    return new Map(
      rawValues.map((v) => {
        const idx = v as number;
        return [String(v), field.enum_values[idx] ?? String(idx)];
      }),
    );
  }
  if (field.kind === 'number' || field.kind === 'datetime') {
    return new Map(rawValues.map((v) => [String(v), String(v)]));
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

function applyLabel(labelMap: Map<string, string>, raw: unknown, field: DashboardField): string {
  if (raw == null) return '(unspecified)';
  return labelMap.get(String(raw)) ?? (field.kind === 'fk' ? '(unknown)' : String(raw));
}

// Fetch all rows and group by timestamp bucket in TypeScript (no raw SQL).
async function aggregateBucketSingle(
  entityName: string,
  field: DashboardField,
  bucket: BucketGranularity,
  conditions: FilterCondition[],
  zone: Timezone,
  access: Record<string, unknown>[],
): Promise<{ kind: 'single'; data: AggregateBucket[]; timezone?: Timezone }> {
  const where = combineWhere(access, buildConditionsWhere(conditions));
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
  return {
    kind: 'single',
    data: sorted.map(([key, count]) => ({
      label: key === '(unspecified)' ? key : formatBucketKey(key, bucket),
      count,
    })),
    ...(zone !== DEFAULT_TIMEZONE ? { timezone: zone } : {}),
  };
}

// Fetch all rows and group by (timestamp bucket × series value) in TypeScript.
async function aggregateBucketMultiSeries(
  entityName: string,
  catField: DashboardField,
  serField: DashboardField,
  bucket: BucketGranularity,
  conditions: FilterCondition[],
  zone: Timezone,
  access: Record<string, unknown>[],
  userId: string,
): Promise<{ kind: 'multi'; categories: string[]; series: { label: string; data: number[] }[]; timezone?: Timezone }> {
  const where = combineWhere(access, buildConditionsWhere(conditions));
  const rows = await getModelClient(entityName).findMany({
    select: { [catField.name]: true, [serField.name]: true },
    where,
  }) as Array<Record<string, unknown>>;

  // Accumulate (bucketKey, seriesKey) → count
  const counts = new Map<string, Map<string, number>>();
  const bucketOrder: string[] = [];
  const rawSerVals: unknown[] = [];

  for (const row of rows) {
    const tsVal = row[catField.name];
    const bucketKey = bucketKeyOf(tsVal, bucket, zone);
    const serVal = row[serField.name];
    const serKey = String(serVal ?? '');

    if (!counts.has(bucketKey)) {
      counts.set(bucketKey, new Map());
      bucketOrder.push(bucketKey);
    }
    const inner = counts.get(bucketKey)!;
    inner.set(serKey, (inner.get(serKey) ?? 0) + 1);

    if (!rawSerVals.includes(serVal)) rawSerVals.push(serVal);
  }

  bucketOrder.sort((a, b) => a < b ? -1 : a > b ? 1 : 0);
  const categories = bucketOrder.map((k) => k === '(unspecified)' ? k : formatBucketKey(k, bucket));
  const serLabels = await buildLabelMap(serField, rawSerVals, userId);

  const series = rawSerVals.map((sv) => ({
    label: applyLabel(serLabels, sv, serField),
    data: bucketOrder.map((bk) => counts.get(bk)?.get(String(sv ?? '')) ?? 0),
  }));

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

  const rawCatSet: unknown[] = [];
  const rawSerSet: unknown[] = [];
  for (const r of rows) {
    if (!rawCatSet.includes(r[catField.name])) rawCatSet.push(r[catField.name]);
    if (!rawSerSet.includes(r[serField.name])) rawSerSet.push(r[serField.name]);
  }

  const [catLabels, serLabels] = await Promise.all([
    buildLabelMap(catField, rawCatSet, userId),
    buildLabelMap(serField, rawSerSet, userId),
  ]);

  const categories = rawCatSet.map((v) => applyLabel(catLabels, v, catField));

  const series = rawSerSet.map((sv) => {
    const seriesLabel = applyLabel(serLabels, sv, serField);
    const data = rawCatSet.map((cv) => {
      const row = rows.find(
        (r) => r[catField.name] === cv && r[serField.name] === sv,
      );
      return row ? (row._count.id as number) : 0;
    });
    return { label: seriesLabel, data };
  });

  return { kind: 'multi', categories, series };
}

// Core aggregation — called by both the session-auth Server Action and the API-key-auth REST
// route with the acting user's id. Validates entity/fields via catalog, then requires the user's
// read permission and scopes every query to the rows the user may read.
export async function aggregateForWidgetCore(
  userId: string,
  entityName: string,
  groupByField: string,
  filter: AggregateFilter = null,
  seriesField?: string,
  conditions?: FilterCondition[],
  groupByBucket?: BucketGranularity,
  timezone?: string | null,
): Promise<AggregateOutput> {
  // Reject a request the data source cannot answer with a typed problem (not a bare message), so the caller can
  // say which setting is wrong and how to fix it. The chart-level rules (line needs a bucket, stack needs a series)
  // are checked on the stored widget, not here: this request carries no chart type.
  const legacy = filter && filter.field && filter.value ? filter : null;
  const request: WidgetInput = {
    entity_name: entityName,
    group_by_field: groupByField,
    series_field: seriesField,
    group_by_bucket: groupByBucket,
    timezone,
    filter_field: legacy?.field,
    filter_value: legacy?.value,
  };
  const [problem] = findWidgetProblems(DASHBOARDABLE_ENTITIES, request);
  if (problem) throw new WidgetProblemError(problem);
  const field = findDashboardField(entityName, groupByField)!;

  // Validate all condition fields against the catalog (multi-layer defense).
  const activeConditions: FilterCondition[] =
    (conditions && conditions.length > 0)
      ? conditions
      : legacy
        ? [{ field: legacy.field, operator: 'equals', values: [legacy.value] }]
        : [];

  for (const c of activeConditions) {
    if (!findDashboardField(entityName, c.field)) {
      throw new WidgetProblemError({
        code: 'unknownField', setting: 'filter_field', params: { entity: entityName, field: c.field },
      });
    }
  }

  const zone = resolveBucketZone(timezone, field, groupByField);
  const access = await requireDashboardReadScope(entityName, userId);

  if (groupByBucket) {
    if (seriesField) {
      const serField = findDashboardField(entityName, seriesField)!;
      return aggregateBucketMultiSeries(entityName, field, serField, groupByBucket, activeConditions, zone, access, userId);
    }
    return aggregateBucketSingle(entityName, field, groupByBucket, activeConditions, zone, access);
  }

  const where = combineWhere(access, activeConditions.length > 0 ? buildConditionsWhere(activeConditions) : undefined);

  if (seriesField) {
    const serField = findDashboardField(entityName, seriesField)!;
    return aggregateMultiSeries(entityName, field, serField, where, userId);
  }

  const rows = await getModelClient(entityName).groupBy({
    by: [groupByField],
    _count: { id: true },
    where,
  });

  if (field.kind === 'boolean') {
    return {
      kind: 'single',
      data: rows.map((r) => ({
        label: r[groupByField] ? 'Yes' : 'No',
        count: r._count.id,
      })),
    };
  }

  if (field.kind === 'enum') {
    return {
      kind: 'single',
      data: rows.map((r) => {
        const idx = r[groupByField] as number;
        const label = field.enum_values[idx] ?? String(idx);
        return { label, count: r._count.id };
      }),
    };
  }

  if (field.kind === 'number' || field.kind === 'datetime') {
    return {
      kind: 'single',
      data: rows.map((r) => ({
        label: r[groupByField] == null ? '(unspecified)' : String(r[groupByField]),
        count: r._count.id,
      })),
    };
  }

  // FK
  const fkIds = rows
    .map((r) => r[groupByField])
    .filter((id): id is string => typeof id === 'string' && id.length > 0);
  const labelById = await lookupFkLabels(field, fkIds, userId);
  return {
    kind: 'single',
    data: rows.map((r) => ({
      label: r[groupByField] == null ? '(unspecified)' : labelById.get(String(r[groupByField])) ?? '(unknown)',
      count: r._count.id,
    })),
  };
}
