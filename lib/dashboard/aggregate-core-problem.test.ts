import { describe, it, expect, vi } from 'vitest';

const catalog = vi.hoisted(() => [
  {
    name: 'task',
    label: 'Task',
    groupable_fields: [
      { name: 'status', label: 'Status', kind: 'enum', enum_values: ['open', 'closed'] },
      { name: 'points', label: 'Points', kind: 'number' },
      { name: 'created_at', label: 'Created at', kind: 'datetime', datetime_format: 'date-time' },
    ],
    filter: {
      fields: [],
      allowed: ['status', 'points', 'created_at'],
      kinds: { status: 'enum', points: 'number', created_at: 'date' },
      relations: {},
      enum_members: { status: ['open', 'closed'] },
      decimal_scales: {},
    },
  },
]);

// The generated catalog is absent on a clean checkout; the rules under test only need its shape.
vi.mock('./catalog', () => ({
  DASHBOARDABLE_ENTITIES: catalog,
  findDashboardEntity: (name: string) => catalog.find((e) => e.name === name),
  findDashboardField: (entity: string, field: string) =>
    catalog.find((e) => e.name === entity)?.groupable_fields.find((f) => f.name === field),
}));
const groupBy = vi.fn().mockResolvedValue([]);
vi.mock('@/lib/prisma', () => ({ default: { task: { groupBy: (...a: unknown[]) => groupBy(...a), findMany: vi.fn().mockResolvedValue([]) } } }));

vi.mock('@/lib/api-auth', () => ({
  ApiError: class ApiError extends Error {
    constructor(public status: number, message: string) {
      super(message);
    }
  },
}));
// Permission and row scope are covered by aggregate.test.ts; here the request is allowed.
vi.mock('./access-where', () => ({
  requireDashboardReadScope: vi.fn().mockResolvedValue([]),
  tryDashboardReadScope: vi.fn().mockResolvedValue([]),
  combineWhere: (_access: unknown, where: unknown) => where,
}));

import { aggregateForWidgetCore } from './aggregate-core';
import { WidgetProblemError } from './widget-problem';

async function problemOf(...args: Parameters<typeof aggregateForWidgetCore> extends [string, ...infer R] ? [...R] : never) {
  const error = await aggregateForWidgetCore('u1', ...args).then(() => null, (e: unknown) => e);
  expect(error).toBeInstanceOf(WidgetProblemError);
  return (error as WidgetProblemError).problem;
}

describe('aggregateForWidgetCore problems', () => {
  it('a data source that is not in the catalog', async () => {
    expect(await problemOf('gone', 'status')).toMatchObject({ code: 'dataSourceUnavailable', params: { entity: 'gone' } });
  });

  it('an unknown group-by field', async () => {
    expect(await problemOf('task', 'removed')).toMatchObject({ code: 'unknownField', setting: 'group_by_field', params: { field: 'removed' } });
  });

  it('an unknown series field', async () => {
    expect(await problemOf('task', 'status', 'removed')).toMatchObject({ code: 'unknownField', setting: 'series_field' });
  });

  it('an unknown filter field', async () => {
    expect(await problemOf('task', 'status', undefined, [{ field: 'removed', operator: 'equals', value: 'x' }]))
      .toMatchObject({ code: 'unknownField', setting: 'filter_conditions', params: { field: 'removed' } });
  });

  it('a filter that is not a list of conditions', async () => {
    expect(await problemOf('task', 'status', undefined, { field: 'status', value: 'open' }))
      .toMatchObject({ code: 'malformedFilter', setting: 'filter_conditions' });
  });

  it('an operator that does not apply to the field', async () => {
    expect(await problemOf('task', 'status', undefined, [{ field: 'status', operator: '>', value: 'open' }]))
      .toMatchObject({ code: 'invalidFilterOperator', params: { field: 'status', operator: '>' } });
  });

  it('a time bucket on a field that is not a date or time', async () => {
    expect(await problemOf('task', 'status', undefined, undefined, 'month')).toMatchObject({ code: 'bucketNeedsDatetime', params: { field: 'status', kind: 'enum' } });
  });

  it('a time zone on a field that is not a date-time', async () => {
    expect(await problemOf('task', 'status', undefined, undefined, undefined, 'asia_tokyo')).toMatchObject({ code: 'timezoneNeedsDatetime' });
  });

  it('a filter value that does not fit the filtered field', async () => {
    expect(await problemOf('task', 'status', undefined, [{ field: 'points', value: 'many' }]))
      .toMatchObject({ code: 'invalidFilterValue', params: { field: 'points', kind: 'number' } });
    expect(await problemOf('task', 'status', undefined, [{ field: 'created_at', operator: 'before', value: 'soon' }]))
      .toMatchObject({ code: 'invalidFilterValue', params: { field: 'created_at', kind: 'datetime' } });
  });

  it('no matching data is not a problem', async () => {
    await expect(aggregateForWidgetCore('u1', 'task', 'status')).resolves.toEqual({ kind: 'single', data: [] });
  });
});
