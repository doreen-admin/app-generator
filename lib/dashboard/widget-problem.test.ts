import { describe, it, expect } from 'vitest';
import {
  describeProblem,
  duplicateLabelsProblem,
  findChartProblems,
  findDuplicateLabels,
  findOutputProblems,
  findWidgetProblems,
  summedField,
  type CatalogEntity,
  type WidgetInput,
} from './widget-problem';

const catalog: CatalogEntity[] = [
  {
    name: 'task',
    groupable_fields: [
      { name: 'status', kind: 'enum', enum_values: ['open', 'closed'] },
      { name: 'done', kind: 'boolean' },
      { name: 'points', kind: 'number' },
      { name: 'owner_id', kind: 'fk' },
      { name: 'due_date', kind: 'datetime', datetime_format: 'date' },
      { name: 'created_at', kind: 'datetime', datetime_format: 'date-time' },
    ],
    value_fields: [
      { name: 'points', kind: 'number' },
      { name: 'amount', kind: 'decimal' },
    ],
    filter: {
      fields: [],
      allowed: ['title', 'status', 'done', 'points', 'owner_id', 'due_date', 'created_at'],
      kinds: { title: 'string', status: 'enum', done: 'boolean', points: 'number', owner_id: 'string', due_date: 'date', created_at: 'date' },
      relations: { owner: { field: 'name' } },
      enum_members: { status: ['open', 'closed'] },
      decimal_scales: {},
    },
  },
];

const ok: WidgetInput = { entity_name: 'task', group_by_field: 'status', chart_type: 'pie' };
const codes = (w: WidgetInput) => findWidgetProblems(catalog, w).map((p) => p.code);

describe('findWidgetProblems', () => {
  it('accepts a consistent widget', () => {
    expect(codes(ok)).toEqual([]);
    expect(codes({ ...ok, chart_type: 'line', group_by_field: 'created_at', group_by_bucket: 'month', timezone: 'asia_tokyo' })).toEqual([]);
  });

  it('says there is no data source when the schema opts no entity in', () => {
    expect(findWidgetProblems([], ok)).toEqual([{ code: 'noDataSources', setting: null, params: {} }]);
  });

  it('names a data source that is not (or no longer) available', () => {
    expect(findWidgetProblems(catalog, { ...ok, entity_name: 'gone' })).toEqual([
      { code: 'dataSourceUnavailable', setting: 'entity_name', params: { entity: 'gone' } },
    ]);
    expect(codes({ ...ok, entity_name: '' })).toEqual(['dataSourceUnavailable']);
  });

  it('names an unknown or removed field, for each setting that takes a field', () => {
    expect(findWidgetProblems(catalog, { ...ok, group_by_field: 'removed' })).toEqual([
      { code: 'unknownField', setting: 'group_by_field', params: { entity: 'task', field: 'removed' } },
    ]);
    expect(findWidgetProblems(catalog, { ...ok, group_by_field: '' })[0].setting).toBe('group_by_field');
    expect(findWidgetProblems(catalog, { ...ok, series_field: 'removed' })[0]).toMatchObject({ code: 'unknownField', setting: 'series_field' });
    expect(findWidgetProblems(catalog, { ...ok, filter_conditions: [{ field: 'removed', value: 'x' }] })[0])
      .toMatchObject({ code: 'unknownField', setting: 'filter_conditions', params: { entity: 'task', field: 'removed' } });
  });

  it('rejects a time bucket on a field that is not a date or time', () => {
    expect(findWidgetProblems(catalog, { ...ok, group_by_bucket: 'month' })).toEqual([
      { code: 'bucketNeedsDatetime', setting: 'group_by_bucket', params: { field: 'status', kind: 'enum' } },
    ]);
  });

  it('rejects a time zone unless the group-by field is a date-time', () => {
    expect(codes({ ...ok, timezone: 'asia_tokyo' })).toEqual(['timezoneNeedsDatetime']);
    expect(codes({ ...ok, group_by_field: 'due_date', timezone: 'asia_tokyo' })).toEqual(['timezoneNeedsDatetime']);
    expect(codes({ ...ok, timezone: 'utc' })).toEqual([]);
  });

  it('rejects a series that repeats the group-by field', () => {
    expect(codes({ ...ok, series_field: 'status' })).toEqual(['seriesSameAsGroup']);
  });

  it('accepts a condition on any field the entity list can filter, by each kind', () => {
    const accepted = (c: object) => codes({ ...ok, filter_conditions: [c] });
    expect(accepted({ field: 'title', value: 'free text' })).toEqual([]);
    expect(accepted({ field: 'status', value: 'open' })).toEqual([]);
    expect(accepted({ field: 'owner', value: 'Ali' })).toEqual([]);
    expect(accepted({ field: 'points', operator: '>', value: '12' })).toEqual([]);
    expect(accepted({ field: 'due_date', operator: 'onOrBefore', value: '2026-01-31' })).toEqual([]);
    expect(accepted({ field: 'done', value: 'true' })).toEqual([]);
    // A migrated single-value filter (operator equals) on a foreign-key id.
    expect(accepted({ field: 'owner_id', operator: 'equals', value: 'c123' })).toEqual([]);
    expect(codes({ ...ok, filter_conditions: [] })).toEqual([]);
    expect(codes({ ...ok, filter_conditions: null })).toEqual([]);
  });

  it('rejects a condition value that does not fit its field, with the list kind word', () => {
    const problemOf = (c: object) => findWidgetProblems(catalog, { ...ok, filter_conditions: [c] });
    expect(problemOf({ field: 'points', value: 'many' })).toEqual([
      { code: 'invalidFilterValue', setting: 'filter_conditions', params: { field: 'points', kind: 'number', value: 'many' } },
    ]);
    expect(problemOf({ field: 'points', value: '1e3' })[0]).toMatchObject({ code: 'invalidFilterValue' });
    expect(problemOf({ field: 'done', value: 'yes' })[0]).toMatchObject({ code: 'invalidFilterValue', params: { kind: 'boolean' } });
    expect(problemOf({ field: 'due_date', value: 'tomorrow' })[0]).toMatchObject({ code: 'invalidFilterValue', params: { kind: 'datetime' } });
    expect(problemOf({ field: 'status', value: 'archived' })[0]).toMatchObject({ code: 'invalidFilterValue', params: { kind: 'enum' } });
    expect(problemOf({ field: 'status', operator: 'isAnyOf', value: ['open', 'archived'] })[0]).toMatchObject({ code: 'invalidFilterValue' });
    expect(problemOf({ field: 'title', value: '  ' })[0]).toMatchObject({ code: 'invalidFilterValue', params: { kind: 'text' } });
    expect(problemOf({ field: 'title', value: ['a', 'b'] })[0]).toMatchObject({ code: 'invalidFilterValue' });
  });

  it('rejects an operator that does not apply to the field', () => {
    expect(findWidgetProblems(catalog, { ...ok, filter_conditions: [{ field: 'done', operator: '>', value: 'true' }] })).toEqual([
      { code: 'invalidFilterOperator', setting: 'filter_conditions', params: { field: 'done', kind: 'boolean', operator: '>' } },
    ]);
    expect(codes({ ...ok, filter_conditions: [{ field: 'owner', operator: 'equals', value: 'x' }] })).toEqual(['invalidFilterOperator']);
  });

  it('rejects filter_conditions that is not a list of conditions', () => {
    for (const bad of ['status=open', { field: 'status' }, [{ value: 'x' }], [{ field: 'status', value: { a: 1 } }], [null],
      Array.from({ length: 21 }, () => ({ field: 'title', value: 'x' }))]) {
      expect(findWidgetProblems(catalog, { ...ok, filter_conditions: bad })).toEqual([
        { code: 'malformedFilter', setting: 'filter_conditions', params: {} },
      ]);
    }
  });

  it('accepts no condition on a data source without a filter spec', () => {
    const bare: CatalogEntity[] = [{ name: 'task', groupable_fields: catalog[0].groupable_fields }];
    expect(findWidgetProblems(bare, { ...ok, filter_conditions: [{ field: 'title', value: 'x' }] }).map((p) => p.code)).toEqual(['unknownField']);
  });

  it('reports every problem of a widget, not only the first', () => {
    expect(codes({ ...ok, chart_type: 'line', group_by_bucket: 'month', stack_mode: 'stacked' })).toEqual([
      'bucketNeedsDatetime', 'stackNeedsSeries',
    ]);
  });
});

// Issue #1473: a widget counts records or sums a numeric field.
describe('findWidgetProblems: aggregate and value field', () => {
  it('accepts a count without a value field, with or without the aggregate set', () => {
    expect(codes({ ...ok, aggregate: 'count' })).toEqual([]);
    expect(codes({ ...ok, aggregate: null, value_field: null })).toEqual([]);
    expect(codes({ ...ok, aggregate: 'count', value_field: '' })).toEqual([]);
  });

  it('accepts a sum of an integer or a Decimal value field', () => {
    expect(codes({ ...ok, aggregate: 'sum', value_field: 'points' })).toEqual([]);
    expect(codes({ ...ok, aggregate: 'sum', value_field: 'amount' })).toEqual([]);
  });

  it('rejects an unknown aggregate, naming the allowed ones', () => {
    const [p] = findWidgetProblems(catalog, { ...ok, aggregate: 'avg', value_field: 'points' });
    expect(p).toEqual({ code: 'unknownAggregate', setting: 'aggregate', params: { value: 'avg', allowed: 'count, sum' } });
    expect(codes({ ...ok, aggregate: 1 as unknown as string })).toEqual(['unknownAggregate']);
  });

  it('needs a value field for a sum', () => {
    expect(findWidgetProblems(catalog, { ...ok, aggregate: 'sum' })).toEqual([
      { code: 'valueFieldRequired', setting: 'value_field', params: {} },
    ]);
    expect(codes({ ...ok, aggregate: 'sum', value_field: '' })).toEqual(['valueFieldRequired']);
  });

  it('rejects a value field the data source cannot sum', () => {
    // Text, an enum, a foreign key and an unknown name are not value fields.
    for (const field of ['title', 'status', 'owner_id', 'nope']) {
      expect(findWidgetProblems(catalog, { ...ok, aggregate: 'sum', value_field: field })).toEqual([
        { code: 'unknownField', setting: 'value_field', params: { entity: 'task', field } },
      ]);
    }
  });

  it('rejects a value field with a count', () => {
    expect(findWidgetProblems(catalog, { ...ok, aggregate: 'count', value_field: 'points' })).toEqual([
      { code: 'valueFieldNeedsSum', setting: 'value_field', params: { field: 'points' } },
    ]);
    expect(codes({ ...ok, value_field: 'points' })).toEqual(['valueFieldNeedsSum']);
  });

  it('names the summed field only for a sum', () => {
    expect(summedField({ aggregate: 'sum', value_field: 'amount' })).toBe('amount');
    expect(summedField({ aggregate: 'count', value_field: 'amount' })).toBeNull();
    expect(summedField({ aggregate: 'sum', value_field: null })).toBeNull();
    expect(summedField({})).toBeNull();
  });
});

describe('findOutputProblems', () => {
  const single = (...values: number[]) => ({ kind: 'single' as const, data: values.map((count) => ({ count })) });
  const multi = (...values: number[]) => ({ kind: 'multi' as const, series: [{ data: values }] });

  it('rejects a negative value in a pie chart', () => {
    expect(findOutputProblems({ chart_type: 'pie' }, single(3, -1.5))).toEqual([
      { code: 'negativeValues', setting: 'chart_type', params: { chart: 'pie', value: '-1.5' } },
    ]);
  });

  it('rejects a negative value in a normalized bar or column stack', () => {
    for (const chart_type of ['bar', 'column']) {
      expect(findOutputProblems({ chart_type, stack_mode: 'standardized' }, multi(2, -4))).toEqual([
        { code: 'negativeValues', setting: 'stack_mode', params: { chart: 'standardized', value: '-4' } },
      ]);
    }
  });

  it('accepts negative values in every other chart, and non-negative values everywhere', () => {
    expect(findOutputProblems({ chart_type: 'column' }, single(-3))).toEqual([]);
    expect(findOutputProblems({ chart_type: 'bar', stack_mode: 'stacked' }, multi(-3, 2))).toEqual([]);
    expect(findOutputProblems({ chart_type: 'line', stack_mode: null }, multi(-3))).toEqual([]);
    expect(findOutputProblems({ chart_type: 'pie' }, single(0, 4))).toEqual([]);
    expect(findOutputProblems({ chart_type: 'column', stack_mode: 'standardized' }, multi(0, 1))).toEqual([]);
  });

  it('has an English sentence per chart naming the fix', () => {
    expect(describeProblem({ code: 'negativeValues', setting: 'chart_type', params: { chart: 'pie', value: '-2' } }))
      .toContain('pie chart cannot show a negative value (-2)');
    expect(describeProblem({ code: 'negativeValues', setting: 'stack_mode', params: { chart: 'standardized', value: '-2' } }))
      .toContain('normalized stack cannot show a negative value (-2)');
  });
});

describe('findChartProblems', () => {
  it('needs a time bucket for a line chart', () => {
    expect(findChartProblems({ chart_type: 'line' }).map((p) => p.code)).toEqual(['lineNeedsBucket']);
    expect(findChartProblems({ chart_type: 'line', group_by_bucket: 'day' })).toEqual([]);
  });

  it('needs a series field for a stack mode', () => {
    expect(findChartProblems({ chart_type: 'column', stack_mode: 'stacked' })[0]).toMatchObject({ code: 'stackNeedsSeries', params: { mode: 'stacked' } });
    expect(findChartProblems({ chart_type: 'column', stack_mode: 'stacked', series_field: 'status' })).toEqual([]);
  });
});

describe('describeProblem', () => {
  it('has a distinct English sentence per code that names the setting and the fix', () => {
    const codes = ['noDataSources', 'dataSourceUnavailable', 'noPermission', 'unknownField', 'bucketNeedsDatetime',
      'lineNeedsBucket', 'stackNeedsSeries', 'timezoneNeedsDatetime', 'invalidFilterValue', 'invalidFilterOperator',
      'malformedFilter', 'seriesSameAsGroup', 'duplicateLabels', 'unknownAggregate', 'valueFieldRequired',
      'valueFieldNeedsSum', 'negativeValues'] as const;
    const texts = codes.map((code) => describeProblem({ code, setting: null, params: { entity: 'task', field: 'status', kind: 'enum', value: 'x', mode: 'stacked', operator: '>' } }));
    expect(new Set(texts).size).toBe(codes.length);
    expect(describeProblem({ code: 'bucketNeedsDatetime', setting: 'group_by_bucket', params: { field: 'status', kind: 'enum' } }))
      .toBe("Field 'status' (enum) cannot be bucketed by time because it is not a date or time field. Choose a date or time field, or clear the time bucket.");
  });
});

// Issue #1462: distinct values that share a label.
describe('findDuplicateLabels', () => {
  it('returns each repeated label once, in order of first occurrence', () => {
    expect(findDuplicateLabels(['B', 'A', 'B', 'C', 'A', 'B'])).toEqual(['B', 'A']);
  });

  it('is empty when every label is unique', () => {
    expect(findDuplicateLabels(['Release 1.0 Regression', 'Release 1.0 Smoke', '(unspecified)'])).toEqual([]);
  });

  it('counts placeholders like any label', () => {
    expect(findDuplicateLabels(['(unknown)', 'Alice', '(unknown)'])).toEqual(['(unknown)']);
  });
});

describe('duplicateLabelsProblem', () => {
  it('names the setting, the field and the repeated labels (at most three)', () => {
    expect(duplicateLabelsProblem('task', 'series_field', 'owner_id', ['A', 'A', 'B', 'B', 'C', 'C', 'D', 'D'])).toEqual({
      code: 'duplicateLabels',
      setting: 'series_field',
      params: { entity: 'task', field: 'owner_id', labels: 'A, B, C' },
    });
  });

  it('is null for unique labels', () => {
    expect(duplicateLabelsProblem('task', 'group_by_field', 'owner_id', ['A', 'B'])).toBeNull();
  });

  it('has an English sentence naming the field and the labels', () => {
    const p = duplicateLabelsProblem('task', 'group_by_field', 'owner_id', ['Release 1.0 Regression', 'Release 1.0 Regression'])!;
    expect(describeProblem(p)).toBe(
      "Several values of 'owner_id' have the same label (Release 1.0 Regression), so the chart cannot tell them apart. "
      + "Choose another field, or make the labels of 'owner_id' unique.",
    );
  });
});

